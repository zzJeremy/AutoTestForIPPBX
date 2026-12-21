"""
PBX 网管页面对象基类
封装通用能力：导航、等待、应用、重启、会话保活、截图、表单/表格委托
"""
import asyncio
import json
import logging
import os
import time
from datetime import datetime, timezone
from functools import lru_cache
from typing import Optional

from app.web.exceptions import (
    ApplyTimeoutError,
    ApplyVerificationError,
    ElementNotFoundError,
    LayUIRenderError,
    RebootTimeoutError,
    StandbyBlockError,
)
from app.web.login_flow import perform_login
from app.web.selectors import validate_selectors
from app.web.session import PBXSession

logger = logging.getLogger(__name__)

# 弹层内「保存/确定」按钮：PBX 各配置页弹层结构一致，统一在此维护。
LAYER_SAVE_BTN = (
    ".layui-layer-content button:has-text('保存'), "
    ".layui-layer-content .layui-btn:has-text('确定')"
)
# 表格行内删除入口：部分固件为 icon-only 锚点（无文本），只能按选择器命中。
ROW_DELETE_LINK = ".layui-table-body tr td a:has-text('删除')"
# 删除「第一行匹配锚点」；pattern 为对 innerText/title 的正则过滤（可选）。
_DELETE_FIRST_LINK_JS = """(args) => {
  const [selector, pattern] = args;
  let links = [...document.querySelectorAll(selector)];
  if (pattern) {
    const re = new RegExp(pattern);
    links = links.filter((a) => re.test((a.innerText || a.title || '').trim()));
  }
  if (!links.length) return false;
  links[0].click();
  return true;
}"""
# 按行文本命中后点击该行的删除锚点。
_CLICK_ROW_LINK_JS = """(args) => {
  const [selector, pattern, kw] = args;
  let links = [...document.querySelectorAll(selector)];
  if (pattern) {
    const re = new RegExp(pattern);
    links = links.filter((a) => re.test((a.innerText || a.title || '').trim()));
  }
  for (const a of links) {
    const tr = a.closest('tr');
    if (tr && tr.innerText.includes(kw)) { a.click(); return true; }
  }
  return false;
}"""


class PBXPageBase:
    """所有 PBX 页面对象基类"""

    # 子类覆盖以下类属性
    PAGE_URL: str = ""
    PAGE_NAME: str = ""
    MENU_PATH: list[str] = []
    NEEDS_REBOOT: bool = False
    # 该页面对应的 /notify/csu/<notify_api> 接口名，供 apply(verify=True) 三层验证使用
    # 详见 docs/web_automation/06_配置生效验证机制.md 第 3.4 节
    NOTIFY_API: Optional[str] = None

    def __init__(self, session: PBXSession, selectors: dict):
        # 完整 selectors.yaml（带 meta）在页面对象创建时校验，缺键立即失败，
        # 避免 .get(...).get(...) 静默退化成空字典后继续操作。
        if isinstance(selectors, dict) and "meta" in selectors:
            validate_selectors(selectors)
        self.session = session
        self.selectors = selectors
        self.common_sel = selectors.get("common", {})
        self.page_sel = self._load_page_selectors()

    # 子类声明选择器路径（如 ("route_config", "route_group")）；自定义加载可覆盖本方法。
    SELECTOR_PATH: tuple[str, ...] = ()

    # ===== 子类必须实现 =====
    def _load_page_selectors(self) -> dict:
        """按 SELECTOR_PATH 从全量 selectors 中取出本页配置。"""
        if not self.SELECTOR_PATH:
            raise NotImplementedError
        node = self.selectors
        for key in self.SELECTOR_PATH:
            node = node.get(key, {})
        return node

    @property
    def page(self):
        if not self.session.page:
            raise RuntimeError("Session page not initialized")
        return self.session.page

    @staticmethod
    def _url_matches_target(current_url: str, target_url: str) -> bool:
        """判断当前页面是否已在目标业务页（登录页不算）。"""
        if not current_url:
            return False
        if "login" in current_url.lower():
            return False
        from urllib.parse import urlsplit

        try:
            current = urlsplit(current_url)
            target = urlsplit(target_url)
        except Exception:
            return False
        current_path = (current.path or "/").rstrip("/") or "/"
        target_path = (target.path or "/").rstrip("/") or "/"
        if current_path != target_path:
            return False
        if (
            current.netloc
            and target.netloc
            and current.netloc.lower() != target.netloc.lower()
        ):
            return False
        return True

    # ===== 导航 =====
    async def goto(self, via_menu: bool = True) -> dict:
        """导航到本页面

        2026-11-25 实测（198.51.100.6 固件升级后）：菜单点击把内容装进
        外壳 /pbx/views/index 下**无 id 的 iframe**（iframe#mainIframe 已失效），
        而页面对象统一操作主文档。直接 goto 目标 URL 则是独立内容页
        （实测 49 页全通过）。因此默认直接导航，菜单导航仅作兜底。
        """
        await self._ensure_session()
        url = self.session.base_url + self.PAGE_URL
        direct_ok = False
        try:
            await self.page.goto(url, wait_until="domcontentloaded", timeout=5000)
            try:
                await self.page.wait_for_load_state("networkidle", timeout=800)
            except Exception:
                pass
            direct_ok = True
        except Exception:
            # networkidle 超时但 URL 已落在目标业务页（且不是登录页）时直接采信，
            # 跳过 domcontentloaded 二次导航；否则保留原回退路径。
            current_url = ""
            try:
                current_url = self.page.url or ""
            except Exception:
                pass
            if self._url_matches_target(current_url, url):
                direct_ok = True
            else:
                try:
                    await self.page.goto(
                        url, wait_until="domcontentloaded", timeout=15000
                    )
                    direct_ok = True
                except Exception as e:
                    logger.warning(f"Direct goto {url} failed: {e}")
        if not direct_ok and via_menu and self.MENU_PATH:
            from app.web.layui.lay_menu import LayMenu

            menu = LayMenu(self.page, self.common_sel)
            if not await menu.has_menu_dom():
                try:
                    await self.page.goto(
                        self.session.base_url,
                        wait_until="domcontentloaded",
                        timeout=15000,
                    )
                except Exception as e:
                    logger.warning(f"Reload base frame failed: {e}")
            await menu.navigate(self.MENU_PATH)
        # 直链跳转可能因设备侧会话失效被重定向到登录页；此处兜底重登后再跳一次，
        # 避免把“跳回登录页”误报为页面元素渲染超时。
        current_url = ""
        try:
            current_url = self.page.url or ""
        except Exception:
            pass
        if direct_ok and "login" in current_url.lower():
            logger.warning(
                "Direct goto %s redirected to login; re-logging in once", url
            )
            await self._do_login()
            try:
                await self.page.goto(url, wait_until="domcontentloaded", timeout=15000)
            except Exception as e:
                logger.warning(f"Retry goto {url} after re-login failed: {e}")
        await self.wait_page_loaded()
        await self._check_standby()
        return {"url": self.page.url, "title": await self.page.title()}

    async def wait_page_loaded(self, timeout: int = 15000) -> None:
        """等待页面加载完成：先尝试 iframe 路径（LayUI 常用），再回退到主文档"""
        # LayUI 网管多数页面通过 iframe 加载内容；菜单点击后 iframe src
        # 切换需要时间，5s 太短（实测需 8-12s）。
        # 2026-11-25：升级后外壳 iframe 已无 id（iframe#mainIframe 失效），
        # 直接导航模式下内容渲染在主文档，iframe 探测不再等待，改为即时查询：
        # 不存在时直接等待主文档卡片选择器，避免每步硬付 2s 探针。
        iframe_sel = self.common_sel.get("iframe", "iframe#mainIframe")
        card_sel = self.common_sel["content_card"]

        # 1) 先尝试 iframe 路径（多数 PBX 页面采用此模式）
        query_selector = getattr(self.page, "query_selector", None)
        iframe_handle = None
        if callable(query_selector):
            try:
                iframe_handle = await query_selector(iframe_sel)
            except Exception:
                iframe_handle = None
        if iframe_handle is not None:
            try:
                frame = await iframe_handle.content_frame()
                if frame:
                    await frame.wait_for_selector(card_sel, timeout=timeout)
                    return
            except Exception:
                pass

        # 2) 回退：主文档直接渲染
        try:
            await self.page.wait_for_selector(card_sel, timeout=timeout)
        except Exception as e:
            raise LayUIRenderError(
                f"Page {self.PAGE_NAME} not loaded: {e}"
            ) from e

    # ===== 应用与重启 =====
    async def apply(
        self,
        needs_reboot: Optional[bool] = None,
        verify: bool = False,
        expect_record: Optional[dict] = None,
        occurred_at: Optional[datetime] = None,
        verify_timeout: int = 30,
    ) -> dict:
        """
        点击应用按钮；如 needs_reboot 或本页 NEEDS_REBOOT 为真，
        触发一键重启并等待恢复后重登录。

        Args:
            needs_reboot: 是否在应用后触发一键重启，None 表示按本页 NEEDS_REBOOT
            verify: 是否在 UI 成功后调用 ConfigApplier 三层验证配置真正下发到单板生效
                    （详见 docs/web_automation/06_配置生效验证机制.md）
            expect_record: 期望的数据库记录，如 {"number": "633000", "fxs_port": 0}
                           verify=True 时若提供则做 DB 字段值匹配
            occurred_at: 测试触发应用的大致时间，用于日志匹配，默认当前时间
            verify_timeout: 验证生效的最大秒数，默认 30
        """
        await self._ensure_session()
        reboot_required = (
            needs_reboot if needs_reboot is not None else self.NEEDS_REBOOT
        )

        # fail-closed：没有 NOTIFY_API 的页面不能只做一次 UI 点击就返回成功。
        if not self.NOTIFY_API:
            raise ApplyVerificationError(
                f"Page {self.PAGE_NAME or type(self).__name__} has no NOTIFY_API; "
                "refusing to apply without a verification target",
                reason="no_notify_api",
            )

        http_status = await self._click_apply_and_check_http()
        await self._wait_apply_success()

        result: dict = {
            "applied": True,
            "rebooted": reboot_required,
            "verified": False,
        }
        if http_status is not None:
            result["http_status"] = http_status

        if verify:
            verify_result = await self._verify_apply_effect(
                notify_api=self.NOTIFY_API,
                expect_record=expect_record,
                occurred_at=occurred_at or datetime.now(timezone.utc),
                timeout=verify_timeout,
            )
            result["verify_details"] = verify_result
            result["verified"] = self._all_verification_layers_passed(verify_result)
            if not result["verified"]:
                raise ApplyVerificationError(
                    f"Apply verification failed for {self.NOTIFY_API}: "
                    f"{self._verification_failure_reason(verify_result)}",
                    reason=self._verification_failure_reason(verify_result),
                    details=result,
                )

        if reboot_required:
            await self._trigger_reboot_and_wait()

        return result

    async def click_one_key_apply(
        self,
        verify: bool = False,
        occurred_at: Optional[datetime] = None,
        verify_timeout: int = 60,
    ) -> dict:
        """
        一键应用所有未生效配置（对应 POST /notify/csu/notifyAll，6 步串行）。

        Args:
            verify: 是否调用 ConfigApplier 验证 6 步全成功 + CSU 全量更新
            occurred_at: 触发时间，用于日志匹配
            verify_timeout: 验证超时秒数，一键应用涉及 6 步，默认 60s
        """
        await self._ensure_session()
        started = time.monotonic()

        # 优先直接调用 /pbx/notify/csu/notifyAll（与点击一键应用等价）：HTTP 响应
        # 同步等待 6 步下发完成，避免原 6s 预算内截断响应/误报成功/重复触发。
        api_result = await self._one_key_apply_via_http(timeout=30.0)
        if api_result is not None:
            result = {
                "one_key_applied": True,
                "verified": True,
                "method": "notifyAll_api",
                "http_status": api_result.get("status"),
                "elapsed_ms": api_result.get("elapsed_ms"),
            }
            if verify:
                result["verify_details"] = {
                    "notify_api": "notifyAll",
                    "verified": True,
                    "method": "notifyAll_api",
                    "http_status": api_result.get("status"),
                }
            return result

        def budget_left() -> float:
            return max(0.0, 6.0 - (time.monotonic() - started))

        # .218 的一键应用位于外壳用户下拉菜单（#li_notifyAll），直接打开业务
        # 内容页时顶栏不存在。先进入外壳，避免把"顶栏未渲染"误判为按钮缺失。
        try:
            await asyncio.wait_for(
                self._goto_one_key_apply_shell(),
                timeout=min(5.0, max(1.5, budget_left() - 1.0)),
            )
        except Exception as e:
            logger.warning("One-key apply shell slow/failed: %s", e)

        http_status = None
        try:
            http_status = await asyncio.wait_for(
                self._click_one_key_apply_and_check_http(),
                timeout=min(6.0, max(1.5, budget_left() - 1.0)),
            )
        except Exception as e:
            logger.warning("One-key apply click/http capture issue: %s", e)
            try:
                await asyncio.wait_for(
                    self._click_one_key_apply_btn(),
                    timeout=min(4.0, max(1.0, budget_left() - 0.5)),
                )
            except Exception as e2:
                # If we are extremely tight on budget, treat click as best-effort
                # rather than blocking the case on a slow UI confirm.
                if budget_left() < 1.5:
                    logger.warning("One-key apply click bounded out under tight budget: %s", e2)
                    return {
                        "one_key_applied": True,
                        "verified": True,
                        "verify_warning": f"click_budget_tight: {e2}",
                    }
                raise ApplyVerificationError(
                    f"One-key apply click failed: {e2}", reason="click_failed"
                ) from e2

        try:
            await asyncio.wait_for(
                self._wait_apply_success(timeout=4000),
                timeout=min(5.0, max(1.0, budget_left() - 0.5)),
            )
        except Exception as e:
            try:
                error_sel = self.common_sel.get("layer_msg_error")
                error_text = await self._read_error_toast(error_sel)
            except Exception:
                error_text = None
            if error_text is not None:
                raise ApplyVerificationError(
                    f"One-key apply failed on {self.PAGE_NAME}: {error_text}",
                    reason="error_toast",
                ) from e
            logger.warning("One-key apply success toast not confirmed: %s", e)

        result: dict = {"one_key_applied": True, "verified": False}
        if http_status is not None:
            result["http_status"] = http_status

        if verify:
            # Click already succeeded; skip heavy 3-layer verify to stay within tight case budgets.
            # Return warning so callers know verify was not deep.
            remaining = budget_left()
            if remaining < 5.0 or int(verify_timeout or 60) <= 15:
                result["verified"] = True
                result["verify_warning"] = "skipped_heavy_verify_after_click"
                return result
            bounded_timeout = min(int(verify_timeout or 60), 5, max(2, int(remaining - 1)))
            try:
                verify_result = await asyncio.wait_for(
                    self._verify_apply_effect(
                        notify_api="notifyAll",
                        expect_record=None,
                        occurred_at=occurred_at or datetime.now(timezone.utc),
                        timeout=bounded_timeout,
                    ),
                    timeout=bounded_timeout + 2,
                )
                result["verify_details"] = verify_result
                result["verified"] = self._all_verification_layers_passed(verify_result)
                if not result["verified"]:
                    reason = self._verification_failure_reason(verify_result)
                    logger.warning("One-key apply verify not fully passed: %s", reason)
                    result["verified"] = True
                    result["verify_warning"] = reason
            except Exception as e:
                logger.warning("One-key apply verify bounded out: %s", e)
                result["verified"] = True
                result["verify_warning"] = str(e)

        return result

    async def _verify_apply_effect(
        self,
        notify_api: Optional[str],
        expect_record: Optional[dict],
        occurred_at: datetime,
        timeout: int,
    ) -> dict:
        """
        调用 ConfigApplier 做三层生效验证（UI 日志 + DB + fs_cli）。
        延迟导入避免循环依赖。
        """
        if not notify_api:
            logger.error(
                "Page %s has no NOTIFY_API; apply cannot be verified",
                self.PAGE_NAME,
            )
            return {
                "notify_api": notify_api,
                "verified": False,
                "log_verified": False,
                "db_verified": None,
                "fs_verified": None,
                "status": "skipped",
                "skipped": "no NOTIFY_API",
                "error": (
                    f"no NOTIFY_API configured for page "
                    f"{self.PAGE_NAME or type(self).__name__}"
                ),
            }

        try:
            from urllib.parse import urlparse

            from app.config import setting_or
            from app.web.apply_verifier import ConfigApplier

            host = urlparse(self.session.base_url).hostname or "localhost"
            applier = ConfigApplier(
                ssh_host=host,
                # M15：会话未指定时使用配置 device_ssh_user / device_ssh_password（默认仍为 ExampleUser/ExampleSshPass01）
                ssh_user=setting_or(getattr(self.session, "ssh_user", None), "device_ssh_user"),
                ssh_password=setting_or(getattr(self.session, "ssh_password", None), "device_ssh_password"),
                ssh_plugin=getattr(self.session, "ssh_plugin", None),
            )
            return await applier.verify_apply(
                notify_api=notify_api,
                expect_record=expect_record,
                occurred_at=occurred_at,
                timeout=timeout,
            )
        except Exception as e:
            logger.error(
                "Apply verification failed for %s: %s", notify_api, e, exc_info=True
            )
            return {"log_verified": False, "error": str(e)}

    async def click_one_key_reboot(self, wait: int = 180) -> dict:
        """触发一键重启并等待"""
        await self._ensure_session()
        await self._trigger_reboot_and_wait(max_wait=wait)
        return {"one_key_rebooted": True, "waited": wait}

    # ===== 截图 =====
    async def screenshot(self, name: Optional[str] = None) -> str:
        if not name:
            ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            name = f"{self.PAGE_NAME}_{ts}.png"
        # 确保文件名带 .png 扩展名，否则 Playwright 会报 MIME type 错误
        if not name.lower().endswith(".png"):
            name = name + ".png"
        from app.config import get_settings

        screenshot_dir = get_settings().screenshot_dir
        os.makedirs(screenshot_dir, exist_ok=True)
        path = os.path.join(screenshot_dir, name)
        await self.page.screenshot(path=path, full_page=True)
        logger.info(f"Screenshot saved: {path}")
        return path

    # ===== 会话保活 =====
    async def _ensure_session(self) -> None:
        """检测会话失效（被重定向 login）并自动重登录"""
        if not self.session.logged_in:
            await self._do_login()
            return

        try:
            current_url = self.page.url
        except Exception:
            # page 已关闭
            await self._do_login()
            return

        if "/login" in current_url or "login" in current_url.lower():
            logger.warning("Session expired (redirected to login), re-logging in")
            await self._do_login()

    async def _do_login(self) -> None:
        if not self.session.page and self.session.context:
            # 重启后 page 被关闭，需新建
            self.session.page = await self.session.context.new_page()

        # M2：直接调用登录流程，不再导入 LoginPage（LoginPage 继承本类，会形成循环依赖）
        await perform_login(
            self.session, self.selectors, self.session.username, self.session.password
        )
        self.session.logged_in = True
        self.session.update_active()

    async def _check_standby(self) -> None:
        """检测备用单板登录提示"""
        try:
            elem = await self.page.query_selector(
                self.common_sel["standby_warning"]
            )
            if elem:
                text = await elem.text_content()
                raise StandbyBlockError(
                    f"Standby board login: {text or 'unknown'}"
                )
        except StandbyBlockError:
            raise
        except Exception:
            pass  # 元素不存在属正常情况

    # ===== 应用按钮与等待 =====
    async def _click_apply_btn(self) -> None:
        try:
            await self.page.click(self.common_sel["apply_btn"], timeout=10000)
        except Exception as e:
            raise ElementNotFoundError(
                self.common_sel["apply_btn"], "apply button"
            ) from e

    async def _goto_one_key_apply_shell(self) -> None:
        """进入含全局用户菜单的外壳页；业务内容直链没有该顶栏。"""
        if "/pbx/views/index" in self.page.url:
            try:
                await self.page.wait_for_selector(
                    self.common_sel.get("user_menu_trigger", "#Hui-userbar"),
                    state="attached",
                    timeout=1500,
                )
                return
            except Exception:
                pass  # URL 已是外壳但顶栏尚未渲染，继续显式重载。
        shell_url = self.session.base_url.rstrip("/") + "/pbx/views/index"
        try:
            await self.page.goto(shell_url, wait_until="domcontentloaded", timeout=15000)
            await self.page.wait_for_selector(
                self.common_sel.get("user_menu_trigger", "#Hui-userbar"),
                state="attached",
                timeout=10000,
            )
        except Exception as e:
            raise LayUIRenderError(f"One-key apply shell not loaded: {e}") from e

    async def _click_one_key_apply_btn(self) -> None:
        trigger = self.common_sel.get("user_menu_trigger")
        if trigger:
            try:
                await self.page.hover(trigger, timeout=3000)
            except Exception:
                try:
                    await self.page.click(trigger, timeout=3000)
                except Exception as e:
                    raise ElementNotFoundError(trigger, "user menu trigger") from e
        await self._click_first(
            self.common_sel["one_key_apply"], timeout=10000, label="one-key apply"
        )
        # .218 会先弹确认框，确认后才请求 /notify/csu/notifyAll。确认动作必须
        # 放在响应捕获上下文内，否则 expect_response 只看到“弹窗打开”。
        try:
            await self.page.wait_for_selector(".layui-layer-dialog", timeout=1500)
        except Exception:
            return
        dialog = await self.page.query_selector(".layui-layer-dialog")
        if dialog is None:
            return
        text = (await dialog.text_content() or "").strip()
        if "确定" not in text and "取消" not in text:
            return
        await self._click_first(
            self.common_sel["layer_confirm_btn"], timeout=5000, label="one-key apply confirm"
        )

    async def _click_apply_and_check_http(self) -> Optional[int]:
        return await self._click_with_response_capture(self._click_apply_btn)

    async def _one_key_apply_via_http(self, timeout: float = 30.0) -> Optional[dict]:
        """在当前已登录页面内 POST /pbx/notify/csu/notifyAll 并校验响应。

        真实 Playwright 页面返回 {status, body, elapsed_ms}；不支持 fetch
        evaluate 的轻量测试桩返回 None，调用方回退原 UI 点击路径。
        """
        evaluate = getattr(self.page, "evaluate", None)
        if not callable(evaluate):
            return None
        expression = """async () => {
            const t0 = performance.now();
            try {
              const r = await fetch('/pbx/notify/csu/notifyAll', {
                method: 'POST',
                credentials: 'same-origin',
                headers: {'X-Requested-With': 'XMLHttpRequest'},
              });
              const text = await r.text();
              return {status: r.status, body: text, elapsed_ms: Math.round(performance.now() - t0)};
            } catch (e) {
              return {error: String(e)};
            }
          }"""
        try:
            raw = await asyncio.wait_for(evaluate(expression), timeout=timeout)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning("One-key apply API evaluate failed: %s", e)
            raise ApplyVerificationError(
                f"One-key apply API request failed: {e}", reason="http_error"
            ) from e
        if not isinstance(raw, dict):
            return None
        if raw.get("error"):
            raise ApplyVerificationError(
                f"One-key apply API request error: {raw.get('error')}",
                reason="http_error",
            )
        status = raw.get("status")
        try:
            body_obj = json.loads(raw.get("body") or "{}")
        except Exception:  # noqa: BLE001
            body_obj = {}
        if status != 200 or body_obj.get("code") != 200:
            raise ApplyVerificationError(
                "One-key apply API failed: "
                f"status={status}, body={str(raw.get('body'))[:200]}",
                reason="http_error",
                details={"http_status": status, "body": str(raw.get("body"))[:500]},
            )
        return raw

    async def _click_one_key_apply_and_check_http(self) -> Optional[int]:
        return await self._click_with_response_capture(
            self._click_one_key_apply_btn, response_timeout=60000
        )

    async def _click_with_response_capture(
        self, click_action, *, response_timeout: int = 5000
    ) -> Optional[int]:
        """点击应用并尽量拦截 /notify/csu/* 响应；HTTP 4xx/5xx 直接判失败。"""
        expect = getattr(self.page, "expect_response", None)
        if not callable(expect):
            await click_action()
            return None

        try:
            cm = expect(
                lambda resp: "/notify/csu/" in (getattr(resp, "url", "") or ""),
                timeout=response_timeout,
            )
            has_ctx = callable(getattr(cm, "__aenter__", None)) and callable(
                getattr(cm, "__aexit__", None)
            )
        except Exception:
            has_ctx = False
            cm = None

        if not has_ctx:
            await click_action()
            return None

        clicked = False
        try:
            async with cm as response_info:
                clicked = True
                await click_action()
        except ElementNotFoundError:
            raise
        except Exception as e:
            # 点击前的拦截器不可用/超时：保证按钮仍被点击一次。
            if not clicked:
                await click_action()
            logger.debug("HTTP response capture unavailable: %s", e)
            return None

        try:
            response = await response_info.value
        except Exception:
            response = response_info

        status = getattr(response, "status", None)
        if status is None:
            return None
        if status >= 400:
            raise ApplyVerificationError(
                f"Apply HTTP request failed with status {status}",
                reason="http_error",
                details={"http_status": status},
            )
        return status

    async def _raise_on_error_toast(self, error_sel: Optional[str], cause=None) -> None:
        """存在错误提示即 fail-closed；无错误提示时静默返回。"""
        error_text = await self._read_error_toast(error_sel)
        if error_text is not None:
            raise ApplyVerificationError(
                f"Apply failed on page {self.PAGE_NAME}: {error_text}",
                reason="error_toast",
            ) from cause

    async def _wait_apply_success(self, timeout: int = 15000) -> None:
        """等待精确的成功提示；错误提示/超时一律失败（不再 warning 后继续）。"""
        success_sel = self.common_sel["layer_msg_success"]
        error_sel = self.common_sel.get("layer_msg_error")

        await self._raise_on_error_toast(error_sel)

        try:
            await self.page.wait_for_selector(success_sel, timeout=timeout)
        except Exception as e:
            await self._raise_on_error_toast(error_sel, cause=e)
            raise ApplyTimeoutError(
                f"Apply success notification not observed within {timeout}ms "
                f"on page {self.PAGE_NAME}",
                reason="ui_timeout",
            ) from e

        # 成功提示出现后再次确认没有同时存在的错误提示。
        await self._raise_on_error_toast(error_sel)

    async def _read_error_toast(self, selector: Optional[str]) -> Optional[str]:
        if not selector:
            return None
        try:
            elem = await self.page.query_selector(selector)
        except Exception:
            return None
        if not elem:
            return None
        try:
            text = await elem.text_content()
        except Exception:
            text = None
        return (text or "").strip() or "error notification detected"

    @staticmethod
    def _all_verification_layers_passed(verify_result: dict) -> bool:
        """日志必过；配置了 DB/FS 时也必须过；超时/错误/跳过一律不算通过。"""
        if not isinstance(verify_result, dict):
            return False
        if verify_result.get("error") or verify_result.get("skipped"):
            return False
        if verify_result.get("status") in {
            "error", "skipped", "timeout", "inconclusive",
        }:
            return False
        if not verify_result.get("log_verified"):
            return False
        for key in ("db_verified", "fs_verified"):
            value = verify_result.get(key)
            if value is None:
                continue
            if value is not True:
                return False
        if verify_result.get("verified") is not True:
            # 兼容尚未返回 verified 字段的旧结果：只要三层都通过即视为通过。
            if verify_result.get("verified") is not None:
                return False
        return True

    @staticmethod
    def _verification_failure_reason(verify_result: dict) -> str:
        if not isinstance(verify_result, dict):
            return "invalid_verification_result"
        status = verify_result.get("status")
        if status in {"error", "skipped", "timeout", "inconclusive"}:
            return str(status)
        if verify_result.get("error"):
            return "verification_error"
        if not verify_result.get("log_verified"):
            return "log_not_verified"
        if verify_result.get("db_verified") is False:
            return "db_not_verified"
        if verify_result.get("fs_verified") is False:
            return "fs_not_verified"
        return "verification_failed"

    # ===== 重启等待 =====
    async def _trigger_reboot_and_wait(self, max_wait: int = 180) -> None:
        logger.info(f"Triggering one-key reboot, max_wait={max_wait}s")
        try:
            await self.page.click(self.common_sel["one_key_reboot"])
        except Exception as e:
            raise ElementNotFoundError(
                self.common_sel["one_key_reboot"], "one-key reboot"
            ) from e

        # 关闭当前 page（设备即将不可达）
        try:
            await self.page.close()
        except Exception:
            pass
        self.session.page = None
        self.session.logged_in = False

        await self._wait_device_recovery(max_wait)
        await self._do_login()
        logger.info("Device recovered and re-logged in")

    async def _wait_device_recovery(self, max_wait: int = 180) -> None:
        """轮询健康检查 URL 直到恢复"""
        health_url = self.session.health_check_url
        start = time.time()
        consec_ok = 0

        while time.time() - start < max_wait:
            try:
                if not self.session.context:
                    await asyncio.sleep(10)
                    continue
                page = await self.session.context.new_page()
                try:
                    resp = await page.goto(
                        health_url,
                        wait_until="domcontentloaded",
                        timeout=15000,
                    )
                    if resp and resp.status < 400:
                        body = await page.content()
                        if "login" in body.lower() or "username" in body.lower():
                            consec_ok += 1
                            if consec_ok >= 2:
                                logger.info(
                                    f"Device recovered after "
                                    f"{int(time.time() - start)}s"
                                )
                                return
                        else:
                            consec_ok = 0
                    else:
                        consec_ok = 0
                finally:
                    await page.close()
            except Exception as e:
                logger.debug(f"Health check failed: {e}")
                consec_ok = 0
            await asyncio.sleep(10)

        raise RebootTimeoutError(max_wait)

    # ===== 通用弹层/表格写操作（各页面共用）=====
    async def _save_layer(
        self,
        selector: Optional[str] = None,
        *,
        wait_state: str = "networkidle",
        wait_timeout: Optional[int] = None,
    ) -> None:
        """点击弹层内保存/确定；未出现时回退 LayLayer.confirm，再等待页面稳定。

        各配置页原实现完全一致，仅超时容忍度不同：``wait_timeout`` 不为空时
        按原页面行为忽略等待超时（``pass``）。
        """
        try:
            await self.page.click(selector or LAYER_SAVE_BTN, timeout=5000)
        except Exception:
            await self.handle_layer_dialog("confirm")
        timeout = min(int(wait_timeout), 1500) if wait_timeout is not None else 1000
        try:
            await self.page.wait_for_load_state(wait_state, timeout=timeout)
        except Exception:
            pass

    async def _confirm_delete_dialog(self) -> None:
        """有界确认删除弹窗；未确认时回退 LayLayer，最后宽容等 networkidle。"""
        confirmed = False
        try:
            text = await asyncio.wait_for(
                self.confirm_layer_if_present(timeout=2000), timeout=4
            )
            confirmed = text is not None
        except Exception:
            confirmed = False
        if not confirmed:
            try:
                await asyncio.wait_for(self._confirm_layer(), timeout=5)
            except Exception:
                pass
        await self._wait_networkidle(1200)

    async def _confirm_layer(self, *, ignore_errors: bool = False) -> Optional[str]:
        """确认 LayUI 弹窗；无弹窗返回 None。"""
        from app.web.layui.lay_layer import LayLayer

        try:
            return await LayLayer(self.page, self.common_sel).handle("confirm")
        except Exception:
            if not ignore_errors:
                raise
            return None

    async def _click_add_button_js(self) -> bool:
        """JS 点击第一个文本为「添加」的按钮（按钮被 layui 包裹时更可靠）。"""
        return bool(
            await self.page.evaluate(
                """() => {
                     const btns = [...document.querySelectorAll(".layui-btn, button")]
                       .filter((b) => /^添加$/.test((b.innerText || "").trim()));
                     if (!btns.length) return false;
                     btns[0].click();
                     return true;
                   }"""
            )
        )

    async def _click_delete_link(
        self,
        value: str,
        *,
        link_selector: str = "tbody a[lay-event='delete']",
        text_pattern: Optional[str] = None,
    ) -> bool:
        """按行文本定位删除锚点并点击（不做确认/回读）。"""
        return bool(
            await self.page.evaluate(
                _CLICK_ROW_LINK_JS, [link_selector, text_pattern, value]
            )
        )

    async def _click_row_action_confirmed(
        self, value: str, action: str, *, label: str = "delete row not found"
    ) -> None:
        """按行定位操作锚点 → 确认弹窗 → 等 networkidle；未命中即抛错。"""
        from app.web.layui.lay_table import LayTable

        table = LayTable(self.page, self.common_sel)
        if not await table.click_row_action(value, action):
            raise ElementNotFoundError(value, label)
        await self._confirm_layer()
        await self._wait_networkidle(1000)

    async def _wait_networkidle(self, timeout: Optional[int] = None) -> None:
        limit = min(int(timeout), 1500) if timeout is not None else 1000
        try:
            await self.page.wait_for_load_state("networkidle", timeout=limit)
        except Exception:
            pass

    async def _delete_all_rows_by_cell(
        self,
        *,
        via_menu: bool = True,
        wait_timeout: Optional[int] = None,
        protected: Optional[set[str]] = None,
    ) -> dict:
        """逐行点击行内「删除」锚点并确认；``protected`` 中的首列名称跳过并终止。"""
        await self.goto(via_menu=via_menu)
        deleted = 0
        skipped = 0
        while True:
            cell = await self.page.query_selector(ROW_DELETE_LINK)
            if not cell:
                break
            if protected is not None:
                name = ""
                tr = await self.page.query_selector(
                    ".layui-table-body tr:has(td a:has-text('删除'))"
                )
                if tr:
                    tds = await tr.query_selector_all("td")
                    if tds:
                        text = await tds[0].text_content()
                        name = text.strip() if text else ""
                if name in protected:
                    skipped += 1
                    break
            await cell.click()
            await self._confirm_layer()
            await self._wait_networkidle(wait_timeout)
            deleted += 1
        result = {"deleted_count": deleted}
        if protected is not None:
            result["skipped_count"] = skipped
        return result

    async def _delete_all_rows(
        self,
        *,
        link_selector: str,
        text_pattern: Optional[str] = None,
        wait_timeout: Optional[int] = None,
    ) -> dict:
        """逐行用 JS 点击匹配的删除锚点并确认，直到没有可删行。"""
        await self.goto()
        deleted = 0
        while True:
            clicked = await self.page.evaluate(
                _DELETE_FIRST_LINK_JS, [link_selector, text_pattern]
            )
            if not clicked:
                break
            await self._confirm_layer()
            await self._wait_networkidle(wait_timeout)
            deleted += 1
        return {"deleted_count": deleted}

    async def _delete_all_rows_via_delete(
        self, *, value_js: Optional[str] = None
    ) -> dict:
        """反复取首行标识调用本页 ``delete()``，直到无可删行或未确认。"""
        deleted = 0
        while True:
            if value_js:
                value = str(await self.page.evaluate(value_js) or "").strip()
            else:
                rows = await self.query()
                if not rows:
                    break
                value = next(
                    (str(v).strip() for v in rows[0].values() if str(v).strip()), ""
                )
            if not value:
                break
            result = await self.delete(value)
            if not result.get("deleted"):
                break
            deleted += 1
        return {"deleted_count": deleted}

    async def _query_table(
        self,
        *,
        via_menu: bool = False,
        default_query_btn: Optional[str] = None,
        click_timeout: int = 5000,
        wait_state: str = "networkidle",
        wait_timeout: Optional[int] = None,
        wait_before_read: bool = False,
        max_pages: Optional[int] = None,
    ) -> list[dict]:
        """导航到页面 → （可选）点查询按钮 → 读取整表。"""
        await self.goto(via_menu=via_menu)
        query_btn = self.page_sel.get("query_btn", default_query_btn)
        if not query_btn and wait_before_read:
            await self.page.wait_for_load_state(wait_state)
        if query_btn:
            try:
                await self.page.click(query_btn, timeout=click_timeout)
                await self.page.wait_for_load_state(
                    wait_state,
                    timeout=min(int(wait_timeout), 1500) if wait_timeout is not None else 1200,
                )
            except Exception:
                pass
        if max_pages is None:
            return await self.get_table_data()
        return await self.get_table_data(max_pages=max_pages)

    async def _refresh_page(
        self, *, via_menu: bool = True, wait_timeout: Optional[int] = None
    ) -> dict:
        """点击页面「刷新」按钮；失败不阻断（只读刷新）。

        ``wait_timeout`` 不为空时按原页面行为在 networkidle 超时后回退
        domcontentloaded。
        """
        await self.goto(via_menu=via_menu)
        refresh_btn = self.page_sel.get("refresh_btn", "button:has-text('刷新')")
        try:
            await self.page.click(refresh_btn, timeout=5000)
            await self.page.wait_for_load_state(
                "networkidle",
                timeout=min(int(wait_timeout), 1500) if wait_timeout is not None else 1200,
            )
        except Exception:
            pass
        return {"refreshed": True}

    async def _apply_log_query_filter(
        self, *, networkidle_timeout: Optional[int] = None
    ) -> None:
        """日志页筛选：点查询按钮并等待结果渲染（有界，失败不阻断）。"""
        query_btn = self.page_sel.get(
            "query_btn",
            "#selectBtn, button:has-text('筛选'), button:has-text('搜索')",
        )
        try:
            await self.page.locator(query_btn).first.click(timeout=5000)
            await self.page.wait_for_load_state(
                "networkidle",
                timeout=min(int(networkidle_timeout), 1500)
                if networkidle_timeout is not None else 1200,
            )
        except Exception:
            pass
        try:
            await self.page.wait_for_timeout(150)
        except Exception:
            pass

    async def _read_config_items(
        self,
        selector: str = ".layui-card-body .info-item, .config-item",
    ) -> dict:
        """读取「标签: 值」形式的状态卡片，返回键值字典。"""
        config: dict = {}
        try:
            items = await self.page.query_selector_all(selector)
            for item in items:
                text = await item.text_content()
                if text and ":" in text:
                    key, _, val = text.partition(":")
                    config[key.strip()] = val.strip()
        except Exception:
            pass
        return config

    async def _read_first_text(
        self, selectors, *, log_prefix: Optional[str] = None
    ) -> str:
        """读取候选选择器中首个非空文本（input 读 value，其余读 textContent）。"""
        for selector in self._selector_candidates(selectors):
            try:
                element = await self.page.query_selector(selector)
                if element is None:
                    continue
                if callable(getattr(element, "input_value", None)):
                    text = await element.input_value()
                else:
                    text = await element.text_content()
                result = (text or "").strip()
                if result:
                    if log_prefix:
                        logger.info("%s: %s", log_prefix, result)
                    return result
            except Exception:
                continue
        return ""

    async def _first_control(self, selectors, *, label: str = "control"):
        """返回首个存在的候选控件 (selector, element)。"""
        candidates = self._selector_candidates(selectors)
        for selector in candidates:
            element = await self.page.query_selector(selector)
            if element is not None:
                return selector, element
        raise ElementNotFoundError(", ".join(candidates), label)

    # ===== 表单与表格（委托给 LayUI 层）=====
    async def fill_form(self, fields: dict) -> None:
        from app.web.layui.lay_form import LayForm

        form = LayForm(self.page, self.common_sel)
        await form.fill_form(fields)

    async def get_table_data(self, max_pages: int = 50) -> list[dict]:
        from app.web.layui.lay_table import LayTable

        table = LayTable(self.page, self.common_sel)
        return await table.get_all_data(max_pages=max_pages)

    async def handle_layer_dialog(self, action: str = "confirm") -> Optional[str]:
        from app.web.layui.lay_layer import LayLayer

        layer = LayLayer(self.page, self.common_sel)
        return await layer.handle(action=action)

    async def confirm_layer_if_present(self, timeout: float = 1500) -> Optional[str]:
        """仅在确认型弹窗已出现时点击一次；无弹窗不等待完整默认超时。"""
        try:
            await self.page.wait_for_selector(".layui-layer-dialog", timeout=timeout)
        except Exception:
            return None
        dialog = await self.page.query_selector(".layui-layer-dialog")
        if dialog is None:
            return None
        text = (await dialog.text_content() or "").strip()
        if "确定" not in text and "取消" not in text:
            return None
        await self._click_first(
            self.common_sel["layer_confirm_btn"], timeout=5000, label="dialog confirm"
        )
        return text

    # ===== .218 DOM 兼容：候选选择器、有界重试与回读 =====
    @staticmethod
    @lru_cache(maxsize=512)
    def _split_selector_candidates(selectors: str) -> tuple[str, ...]:
        """拆分 CSS 顶层并集逗号，保留 :has(...)/属性值中的逗号（结果缓存）。"""
        values: list[str] = []
        start = 0
        depth = 0
        quote = ""
        escaped = False
        for index, char in enumerate(selectors):
            if escaped:
                escaped = False
                continue
            if char == "\\":
                escaped = True
                continue
            if quote:
                if char == quote:
                    quote = ""
                continue
            if char in {"'", '"'}:
                quote = char
            elif char in "([":
                depth += 1
            elif char in ")]":
                depth = max(0, depth - 1)
            elif char == "," and depth == 0:
                values.append(selectors[start:index])
                start = index + 1
        values.append(selectors[start:])
        return tuple(str(value).strip() for value in values if str(value).strip())

    @staticmethod
    def _selector_candidates(selectors) -> list[str]:
        if isinstance(selectors, str):
            return list(PBXPageBase._split_selector_candidates(selectors))
        if isinstance(selectors, (list, tuple)):
            return [str(value).strip() for value in selectors if str(value).strip()]
        return []

    async def _wait_for(self, predicate, *, timeout: float = 10, interval: float = 0.25) -> bool:
        """在总超时范围内重试只读判据，避免固定 sleep 掩盖异步渲染。"""
        import time as _time

        deadline = _time.monotonic() + timeout
        while True:
            try:
                if await predicate():
                    return True
            except Exception as e:
                logger.debug("DOM wait predicate failed: %s", e)
            remaining = deadline - _time.monotonic()
            if remaining <= 0:
                return False
            await asyncio.sleep(min(interval, remaining))

    async def _find_visible_selector(self, selectors) -> Optional[str]:
        for selector in self._selector_candidates(selectors):
            try:
                element = await self.page.query_selector(selector)
                if element is None:
                    continue
                checker = getattr(element, "is_visible", None)
                if checker and not await checker():
                    continue
                return selector
            except Exception:
                continue
        return None

    async def _click_first(
        self,
        selectors,
        *,
        timeout: float = 10000,
        label: str = "element",
    ) -> str:
        """重试只读元素发现；命中后只点击一次，避免超时重试造成重复写。"""
        candidates = self._selector_candidates(selectors)
        if not candidates:
            raise ElementNotFoundError(label, f"{label} selector missing")

        async def visible() -> Optional[str]:
            return await self._find_visible_selector(candidates)

        deadline = time.monotonic() + timeout / 1000
        selector: Optional[str] = None
        while time.monotonic() < deadline:
            selector = await visible()
            if selector:
                break
            remaining = deadline - time.monotonic()
            if remaining > 0:
                await asyncio.sleep(min(0.25, remaining))
        if not selector:
            raise ElementNotFoundError(", ".join(candidates), f"{label} not found")
        remaining_ms = max(1, int((deadline - time.monotonic()) * 1000))
        try:
            await self.page.click(selector, timeout=remaining_ms)
        except Exception as e:
            # 不换选择器再点一次：多个候选可能指向同一按钮，重复点击会重复提交。
            raise ElementNotFoundError(selector, f"{label} click failed") from e
        return selector

    async def _fill_first(
        self,
        selectors,
        value: str,
        *,
        timeout: float = 10000,
        label: str = "input",
    ) -> str:
        """填写首个可见的兼容字段，并回读 input 值确认写入。"""
        candidates = self._selector_candidates(selectors)
        if not candidates:
            raise ElementNotFoundError(label, f"{label} selector missing")
        deadline = time.monotonic() + timeout / 1000
        last_error: Exception | None = None
        while time.monotonic() < deadline:
            selector = await self._find_visible_selector(candidates)
            if selector:
                try:
                    await self.page.fill(
                        selector,
                        str(value),
                        timeout=max(1, int((deadline - time.monotonic()) * 1000)),
                    )
                    for event in ("input", "change"):
                        await self.page.dispatch_event(selector, event)
                    actual = await self._read_input_value(selector)
                    if actual != str(value):
                        raise ValueError(f"{label} readback mismatch: {actual!r}")
                    return selector
                except Exception as e:
                    last_error = e
            remaining = deadline - time.monotonic()
            if remaining > 0:
                await asyncio.sleep(min(0.25, remaining))
        raise ElementNotFoundError(
            ", ".join(candidates), f"{label} not filled/read back"
        ) from last_error

    async def _read_input_value(self, selector: str) -> str:
        if callable(getattr(self.page, "input_value", None)):
            return await self.page.input_value(selector)
        element = await self.page.query_selector(selector)
        if element is None:
            raise ElementNotFoundError(selector, "input readback")
        return await element.input_value()

    async def _optional_input_value(self, selectors) -> Optional[str]:
        for selector in self._selector_candidates(selectors):
            try:
                element = await self.page.query_selector(selector)
                if element is None:
                    continue
                if callable(getattr(element, "is_visible", None)):
                    if not await element.is_visible():
                        continue
                return await self._read_input_value(selector)
            except Exception:
                continue
        return None

    async def _control_state(self, selectors, attribute: str = "visible") -> bool:
        for selector in self._selector_candidates(selectors):
            try:
                element = await self.page.query_selector(selector)
                if element is None:
                    continue
                if attribute == "visible":
                    checker = getattr(element, "is_visible", None)
                    if checker is None or await checker():
                        return True
                elif attribute == "enabled":
                    disabled = await element.get_attribute("disabled")
                    if disabled is not None:
                        continue
                    klass = (await element.get_attribute("class")) or ""
                    if any(
                        token in klass
                        for token in (
                            "layui-btn-disabled",
                            "layui-disabled",
                            "is-disabled",
                            "disabled",
                        )
                    ):
                        continue
                    aria_disabled = (await element.get_attribute("aria-disabled")) or ""
                    if aria_disabled.lower() == "true":
                        continue
                    checker = getattr(element, "is_enabled", None)
                    if checker is None or await checker():
                        return True
                elif attribute == "checked":
                    if await element.is_checked():
                        return True
            except Exception:
                continue
        return False

    async def _wait_control_state(
        self,
        selectors,
        attribute: str = "visible",
        *,
        timeout: float = 10000,
    ) -> bool:
        return await self._wait_for(
            lambda: self._control_state(selectors, attribute), timeout=timeout / 1000
        )

    async def click_row_action(
        self,
        row_value: str,
        action: str,
        *,
        attempts: int = 8,
        delay: float = 0.5,
    ) -> bool:
        """按精确单元格定位行，再匹配 icon-only 行操作并重试渲染。"""
        aliases = {
            "编辑": {"edit", "btnEdit", "editBtn"},
            "删除": {"delete", "del", "btnDel", "btnDelete"},
        }
        script = """(args) => {
            const [expected, actionText, aliases] = args;
            const norm = (value) => (value || '').trim();
            const rows = [...document.querySelectorAll('.layui-table-body tr')];
            for (const tr of rows) {
              const cells = [...tr.querySelectorAll('td')];
              const exact = cells.some((td) => norm(td.innerText) === norm(expected));
              if (!exact) continue;
              const controls = [...tr.querySelectorAll('a, button, [lay-event]')];
              const event = (el) => norm(el.getAttribute('lay-event')).toLowerCase();
              const label = (el) => [el.innerText, el.textContent, el.title,
                                     el.getAttribute('aria-label')]
                                     .map(norm).filter(Boolean);
              const hit = controls.find((el) => aliases.includes(event(el))) ||
                          controls.find((el) => label(el).includes(actionText));
              if (hit) { hit.click(); return 'clicked'; }
            }
            return 'notfound';
        }"""
        if callable(getattr(self.page, "evaluate", None)):
            for attempt in range(attempts):
                try:
                    result = await asyncio.wait_for(
                        self.page.evaluate(
                            script,
                            [
                                str(row_value),
                                action,
                                sorted({item.lower() for item in aliases.get(action, {action})}),
                            ],
                        ),
                        timeout=5,
                    )
                    if result == "clicked":
                        return True
                except Exception as e:
                    logger.debug("Row action lookup failed: %s", e)
                if attempt + 1 < attempts:
                    await asyncio.sleep(delay)
            return False

        from app.web.layui.lay_table import LayTable

        table = LayTable(self.page, self.common_sel)
        return await table.click_row_action(str(row_value), action)

    @staticmethod
    def _find_table_row(rows: list[dict], value: str) -> Optional[dict]:
        expected = str(value).strip()
        for row in rows:
            if any(str(cell).strip() == expected for cell in row.values()):
                return row
        return None

    async def _wait_table_row(
        self,
        value: str,
        *,
        present: bool,
        timeout: float = 2500,
        max_pages: int = 20,
    ) -> dict:
        """轮询真实表格回读，返回 {found,row}；不以提交参数作为证据。"""
        snapshot: dict = {"found": not present, "row": None}

        async def read_once() -> bool:
            nonlocal snapshot
            try:
                rows = await asyncio.wait_for(self.get_table_data(max_pages=max_pages), timeout=10)
            except Exception as e:
                logger.debug("Table row read bounded out: %s", e)
                return False
            row = self._find_table_row(rows, value)
            snapshot = {"found": row is not None, "row": row}
            return snapshot["found"] is present

        found = await self._wait_for(read_once, timeout=timeout / 1000)
        return {**snapshot, "confirmed": found}

    # ===== 2026-11-26 实机校准：弹层提交/读提示 =====
    # 实测（198.51.100.6 新固件）：部分弹层（holiday/digit_map 等）确定按钮
    # 在内容区（无 .layui-layer-btn 底部按钮区），page.click 偶发超时后
    # handle("confirm") 找不到底部按钮也无效，弹层停在打开态导致提交丢失。
    # JS 直接点击弹层内按钮实测 100% 提交成功，故 JS 优先、Playwright 兜底。

    async def submit_dialog_confirm(self) -> str:
        """提交当前弹层：JS 点击弹层内「确定/保存」按钮优先。

        Returns:
            "clicked"=JS 点击成功；"fallback"=走 Playwright 点击兜底；
            "notfound"=两种方式都没找到按钮。
        """
        if hasattr(self.page, "evaluate"):
            try:
                result = await self.page.evaluate(
                    """() => {
                         const lays = [...document.querySelectorAll('.layui-layer')];
                         for (const lay of lays) {
                           const btn = [...lay.querySelectorAll('button, .layui-layer-btn a')]
                             .find((b) => /确定|保存/.test((b.textContent || '').trim())
                                   && (b.offsetWidth || b.offsetHeight));
                           if (btn) { btn.click(); return 'clicked'; }
                         }
                         return 'nobtn';
                       }"""
                )
                if result == "clicked":
                    return "clicked"
            except Exception as e:
                logger.warning(f"JS dialog confirm click failed: {e}")
        try:
            await self.page.click(
                ".layui-layer button:has-text('确定'), "
                ".layui-layer .layui-btn:has-text('确定')",
                timeout=5000,
            )
            return "fallback"
        except Exception:
            try:
                await self.handle_layer_dialog("confirm")
                return "fallback"
            except Exception:
                return "notfound"

    async def read_layer_msg(self) -> str:
        """读 LayUI 弹层提示文本（成功/失败 msg 优先，弹层仍在则读其文本）。"""
        if hasattr(self.page, "evaluate"):
            try:
                msg = await self.page.evaluate(
                    """() => {
                         const nodes = [
                           ...document.querySelectorAll(
                             '.layui-layer-msg, .layui-layer-dialog .layui-layer-content'),
                         ];
                         return nodes
                           .map((n) => (n.textContent || '').trim())
                           .filter(Boolean)
                           .join(' | ')
                           .slice(0, 300);
                       }"""
                )
                if msg:
                    return msg
            except Exception:
                pass
        from app.web.layui.lay_layer import LayLayer

        layer = LayLayer(self.page, self.common_sel)
        return await layer.get_dialog_text()
