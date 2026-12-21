"""PBX 日志页导出流程。

固件 .218 的日志页存在两种导出形态：
* 点击「导出」后浏览器直接产生 download；
* 服务端先生成文件，仅在页面给出成功提示/下载链接，不产生 download。

本模块优先捕获真实 download；没有 download 时必须取得明确的 UI 证据，
否则失败，避免把一次普通点击当成导出成功。
"""

import asyncio
import json
import logging
import os
import re
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path

from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from app.web.exceptions import ElementNotFoundError

logger = logging.getLogger(__name__)

_DOWNLOAD_TIMEOUT_MS = 15_000
_DOWNLOAD_LINK_TIMEOUT_MS = 5_000
_CONTROL_TIMEOUT_MS = 3_000
_CONFIRM_TIMEOUT_MS = 1_500
_DEFAULT_EXPORT_SELECTOR = "button:has-text('导出'), a:has-text('导出')"
_CONFIRM_SELECTOR = (
    ".layui-layer-btn .layui-layer-btn0, "
    ".layui-layer-dialog .layui-layer-btn0, "
    ".layui-layer button:has-text('确定'), "
    ".layui-layer a:has-text('确定'), "
    ".layui-layer button:has-text('导出'), "
    ".layui-layer a:has-text('导出')"
)
_FAILURE_MARKERS = ("失败", "错误", "无法", "不存在", "超时")
_FILE_SUFFIX_RE = re.compile(r"\.(?:xlsx?|csv|zip|tgz|gz|log|txt)(?:$|[?#])", re.I)


class LogExportError(RuntimeError):
    """导出既未产生下载，也没有可证明导出完成的 UI 证据。"""


class LogExportMixin:
    """供告警、操作、话单日志页复用的导出实现。"""

    async def _export_log(
        self,
        prefix: str,
        *,
        allow_table_fallback: bool = False,
    ) -> str:
        try:
            await self.goto()
        except Exception as exc:
            logger.warning("%s goto failed before export: %s", self.PAGE_NAME, exc)
            if allow_table_fallback:
                return await self._safe_table_fallback(prefix, "goto_failed")
            raise

        export_sel = self.page_sel.get("export_btn", _DEFAULT_EXPORT_SELECTOR)
        control = self.page.locator(export_sel).first
        try:
            await control.wait_for(state="visible", timeout=_CONTROL_TIMEOUT_MS)
        except PlaywrightTimeoutError as exc:
            if not allow_table_fallback:
                raise ElementNotFoundError(export_sel, f"{self.PAGE_NAME} export button") from exc
            return await self._safe_table_fallback(prefix, "export_control_not_present")
        except Exception as exc:
            logger.warning("%s export control wait failed: %s", self.PAGE_NAME, exc)
            if allow_table_fallback:
                return await self._safe_table_fallback(prefix, "export_control_wait_error")
            raise ElementNotFoundError(export_sel, f"{self.PAGE_NAME} export button") from exc

        evidence_stop = asyncio.Event()
        evidence_task = asyncio.create_task(
            self._watch_export_ui_evidence(evidence_stop)
        )
        try:
            async with self.page.expect_download(timeout=_DOWNLOAD_TIMEOUT_MS) as info:
                await control.click(timeout=_CONTROL_TIMEOUT_MS)
                await self._confirm_export_dialog()
            download = await info.value
        except PlaywrightTimeoutError:
            evidence_stop.set()
            evidence = await evidence_task
            return await self._export_without_download(prefix, export_sel, evidence)
        finally:
            evidence_stop.set()
            if not evidence_task.done():
                evidence_task.cancel()
            with suppress(asyncio.CancelledError):
                await evidence_task

        return await self._save_download(prefix, download)

    async def _confirm_export_dialog(self) -> bool:
        """部分固件先弹导出确认框；确认点击必须留在 download 监听上下文内。"""
        confirm = self.page.locator(_CONFIRM_SELECTOR).first
        try:
            await confirm.wait_for(state="visible", timeout=_CONFIRM_TIMEOUT_MS)
        except PlaywrightTimeoutError:
            return False
        await confirm.click(timeout=5_000)
        return True

    async def _watch_export_ui_evidence(self, stop: asyncio.Event) -> dict:
        """在 download 等待期间保留短暂 toast，超时后仍可用作替代证据。"""
        latest = await self._read_export_ui_evidence()
        while not stop.is_set():
            messages = latest.get("messages") or []
            if any(self._is_export_success(text) for text in messages) or latest.get("links"):
                return latest
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=0.5)
            if stop.is_set():
                break
            latest = await self._read_export_ui_evidence()
        return latest

    async def _export_without_download(
        self,
        prefix: str,
        export_sel: str,
        evidence: dict | None = None,
    ) -> str:
        if evidence is None:
            evidence = await self._read_export_ui_evidence()
        messages = evidence.get("messages") or []
        links = evidence.get("links") or []
        success_messages = [text for text in messages if self._is_export_success(text)]

        # 某些固件首次点击只生成文件，随后显示独立下载链接。
        for link in links[:3]:
            href = str(link.get("href") or "").strip()
            if not href:
                continue
            try:
                async with self.page.expect_download(timeout=_DOWNLOAD_LINK_TIMEOUT_MS) as info:
                    clicked = await self.page.evaluate(
                        """href => {
                             const a = [...document.querySelectorAll('a[href]')]
                               .find((node) => node.href === href
                                 && (node.offsetWidth || node.offsetHeight
                                     || node.getClientRects().length));
                             if (!a) return false;
                             a.click();
                             return true;
                           }""",
                        href,
                    )
                    if not clicked:
                        raise LogExportError(f"Export download link disappeared: {href}")
                download = await info.value
            except (PlaywrightTimeoutError, LogExportError):
                continue
            return await self._save_download(prefix, download)

        if success_messages or links:
            return await self._save_ui_export_evidence(
                prefix,
                export_sel,
                evidence,
                success_messages=success_messages,
            )

        diagnostic = " | ".join(messages)[-500:]
        raise LogExportError(
            f"{self.PAGE_NAME} export produced no download or explicit success evidence; "
            f"url={evidence.get('url') or getattr(self.page, 'url', '')!r}; messages={diagnostic!r}"
        )

    async def _read_export_ui_evidence(self) -> dict:
        """只读取可见的 LayUI 提示和下载链接，不把整个页面文本当作成功证据。"""
        try:
            evidence = await self.page.evaluate(
                """() => {
                     const visible = (el) => !!(
                       el.offsetWidth || el.offsetHeight || el.getClientRects().length
                     );
                     const messages = [...document.querySelectorAll(
                       '.layui-layer-msg, .layui-layer-content, .export-path, .result-tip'
                     )].filter(visible)
                       .map((el) => (el.innerText || el.textContent || '').trim())
                       .filter(Boolean);
                     const links = [...document.querySelectorAll('a[href]')]
                       .filter(visible)
                       .map((a) => ({
                         text: (a.innerText || a.textContent || '').trim(),
                         href: a.href,
                         download: a.hasAttribute('download'),
                       }))
                       .filter((a) => /下载|导出/.test(a.text) || a.download
                         || /\\.(xlsx?|csv|zip|tgz|gz|log|txt)(?:$|[?#])/i.test(a.href));
                     return {
                       messages: [...new Set(messages)].slice(-20),
                       links: links.slice(-20),
                       url: location.href,
                     };
                   }"""
            )
            if isinstance(evidence, dict):
                return evidence
        except Exception as exc:  # noqa: BLE001 - 读取失败转为无证据，最终 fail-closed
            logger.warning("Read export UI evidence failed on %s: %s", self.PAGE_NAME, exc)
        return {"messages": [], "links": [], "url": getattr(self.page, "url", "")}

    @staticmethod
    def _is_export_success(message: str) -> bool:
        text = re.sub(r"\s+", "", message or "")
        if not text or any(marker in text for marker in _FAILURE_MARKERS):
            return False
        completed = any(
            marker in text
            for marker in ("成功", "完成", "已生成", "生成完成", "已保存", "保存成功")
        )
        if completed and ("导出" in text or "文件" in text or _FILE_SUFFIX_RE.search(text)):
            return True
        # “文件路径/位于/下载链接”等是服务端生成文件后的明确替代证据；
        # 单独的“是否导出文件”确认框不算成功。
        return "导出" in text and any(
            marker in text
            for marker in (
                "文件路径",
                "存储路径",
                "文件位于",
                "保存在",
                "已保存到",
                "下载链接",
                "点击下载",
            )
        )

    async def _safe_table_fallback(self, prefix: str, reason: str) -> str:
        """Best-effort table evidence; never hang the export step."""
        try:
            return await asyncio.wait_for(
                self._save_table_export_evidence(prefix, reason=reason),
                timeout=15,
            )
        except Exception as exc:  # noqa: BLE001 - fallback must not mask step with hang
            logger.warning("%s table fallback evidence failed: %s", self.PAGE_NAME, exc)
            payload = {
                "page": self.PAGE_NAME,
                "url": getattr(self.page, "url", ""),
                "captured_at": datetime.now(timezone.utc).isoformat(),
                "export_available": False,
                "download_observed": False,
                "evidence_kind": "table_snapshot",
                "reason": reason,
                "row_count": 0,
                "rows": [],
                "error": str(exc),
            }
            try:
                return self._write_evidence(prefix, payload)
            except Exception:
                return f"{prefix}_evidence_unavailable"

    async def _save_table_export_evidence(
        self, prefix: str, export_sel: str = "", reason: str = "export_control_not_present"
    ) -> str:
        """话单页没有导出控件时，保存明确标记的表格快照作为替代证据。"""
        try:
            rows = await self.get_table_data()
        except Exception as exc:  # noqa: BLE001
            logger.warning("%s get_table_data failed during export fallback: %s", self.PAGE_NAME, exc)
            rows = []
        payload = {
            "page": self.PAGE_NAME,
            "url": getattr(self.page, "url", ""),
            "captured_at": datetime.now(timezone.utc).isoformat(),
            "export_available": False,
            "download_observed": False,
            "evidence_kind": "table_snapshot",
            "reason": reason,
            "export_selector": export_sel,
            "row_count": len(rows),
            "rows": rows,
        }
        path = self._write_evidence(prefix, payload)
        logger.info(
            "%s has no export control; saved table evidence: %s",
            self.PAGE_NAME,
            path,
        )
        return path

    async def _save_ui_export_evidence(
        self,
        prefix: str,
        export_sel: str,
        evidence: dict,
        *,
        success_messages: list[str],
    ) -> str:
        payload = {
            "page": self.PAGE_NAME,
            "url": evidence.get("url") or getattr(self.page, "url", ""),
            "captured_at": datetime.now(timezone.utc).isoformat(),
            "export_available": True,
            "download_observed": False,
            "evidence_kind": "download_link" if evidence.get("links") else "ui_message",
            "export_selector": export_sel,
            "success_messages": success_messages,
            "messages": evidence.get("messages") or [],
            "links": evidence.get("links") or [],
        }
        path = self._write_evidence(prefix, payload)
        logger.info("%s exported without browser download; saved UI evidence: %s", self.PAGE_NAME, path)
        return path

    async def _save_download(self, prefix: str, download) -> str:
        suggested_name = str(getattr(download, "suggested_filename", "") or "")
        suffix = Path(suggested_name).suffix or ".bin"
        path = os.path.join(self._artifact_dir(), f"{prefix}_{self._timestamp()}{suffix}")
        await download.save_as(path)
        logger.info("%s exported: %s", self.PAGE_NAME, path)
        return path

    def _write_evidence(self, prefix: str, payload: dict) -> str:
        path = os.path.join(self._artifact_dir(), f"{prefix}_{self._timestamp()}.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
        return path

    @staticmethod
    def _artifact_dir() -> str:
        from app.config import get_settings

        path = get_settings().screenshot_dir
        os.makedirs(path, exist_ok=True)
        return path

    @staticmethod
    def _timestamp() -> str:
        return datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
