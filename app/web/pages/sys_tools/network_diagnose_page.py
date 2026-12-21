"""网络诊断页面对象"""
import asyncio
import logging

from app.web.exceptions import ElementNotFoundError
from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)


class NetworkDiagnosePage(PBXPageBase):
    """网络诊断页（系统工具 → 网络诊断）"""

    PAGE_URL = "/pbx/views/sysTools/networkDiagnose"
    PAGE_NAME = "网络诊断"
    MENU_PATH = ["系统工具", "网络诊断"]

    SELECTOR_PATH = ("sys_tools", "network_diagnose")

    async def ping(self, target_ip: str) -> dict:
        """执行 PING 诊断

        Args:
            target_ip: 目标IP地址
        Returns:
            包含目标IP与初始状态的结果字典；完整结果需通过 get_result() 读取
        """
        return await self._run_diagnosis("ping_btn", target_ip, "Ping")

    async def _run_diagnosis(self, button_key: str, target_ip: str, label: str) -> dict:
        try:
            current = self.page.url or ""
        except Exception:
            current = ""
        if self.PAGE_URL not in current:
            try:
                await asyncio.wait_for(self.goto(), timeout=15)
            except Exception as e:
                logger.warning("%s goto slow/failed, continuing: %s", label, e)
                try:
                    await self._ensure_session()
                except Exception:
                    pass
        else:
            await self._ensure_session()
        # 目标IP字段：一次性传入候选，避免逐个超时。
        target_selectors = [
            self.page_sel.get("target_ip", ""),
            "input[name='targetIp']",
            "input[name='targetIP']",
            "input[name='ipAddress']",
            "input[name='ipAddr']",
            "input[name='ip']",
            "#targetIp",
            "#ipAddress",
            "#ip",
            "input[name='target']",
            ".layui-form-item input[name='targetIp']",
        ]
        target_filled = False
        target_selector = None
        try:
            target_selector = await self._fill_first(
                target_selectors, target_ip, timeout=5000, label=f"{label} target IP"
            )
            target_filled = bool(target_selector)
        except Exception:
            target_filled = False
        if not target_filled:
            # JS fallback: fill first visible IP/target-like input
            try:
                target_selector = await self.page.evaluate(
                    """(val) => {
                         const inputs = [...document.querySelectorAll('input[type="text"],input:not([type])')];
                         const visible = (el) => {
                           const r = el.getBoundingClientRect();
                           const style = window.getComputedStyle(el);
                           return r.width > 0 && r.height > 0 && style.visibility !== 'hidden' && style.display !== 'none';
                         };
                         const pick = (pred) => inputs.find(el => visible(el) && pred(el));
                         let el = pick(el => /ip|target|addr|目标|地址/.test((el.name+el.id+el.placeholder).toLowerCase()));
                         if (!el) el = pick(() => true);
                         if (!el) return '';
                         el.focus(); el.value = val;
                         el.dispatchEvent(new Event('input',{bubbles:true}));
                         el.dispatchEvent(new Event('change',{bubbles:true}));
                         if (el.id) return '#' + el.id;
                         if (el.name) return `input[name="${el.name}"]`;
                         el.setAttribute('data-atip-target', '1');
                         return 'input[data-atip-target="1"]';
                       }""",
                    target_ip,
                )
            except Exception:
                target_selector = ""
            if target_selector:
                target_filled = True
        if not target_filled:
            raise ElementNotFoundError(
                ", ".join([s for s in target_selectors if str(s).strip()]),
                f"{label} target IP",
            )
        target_readback = target_ip
        try:
            target_readback = await self._read_input_value(target_selector)
        except Exception:
            pass
        clicked = False
        try:
            await self._click_first(self.page_sel[button_key], label=f"{label} button")
            clicked = True
        except Exception as e:
            logger.warning("%s button click via selectors failed: %s", label, e)
        if not clicked:
            # Bounded JS fallback: pick a visible button that looks like ping/diagnose/start.
            js_clicked = await self.page.evaluate(
                """(label) => {
                     const hints = {
                       Ping: ['ping','PING','开始','诊断','测试','发送','start','diagnose','test','send'],
                       Traceroute: ['traceroute','TRACEROUTE','路由','trace','开始','诊断','测试','发送'],
                     };
                     const want = (hints[label] || hints.Ping).map(s => s.toLowerCase());
                     const bad = ['清空','重置','取消','返回','关闭','clear','reset','cancel','close','stop','停止'];
                     const visible = (el) => {
                       const r = el.getBoundingClientRect();
                       const s = window.getComputedStyle(el);
                       return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
                     };
                     const els = [...document.querySelectorAll('button,input[type=button],input[type=submit],a.layui-btn,.layui-btn')];
                     const scored = [];
                     for (const el of els) {
                       if (!visible(el)) continue;
                       const text = ((el.innerText || el.value || el.title || '') + '').trim();
                       const low = text.toLowerCase();
                       if (!text) continue;
                       if (bad.some(b => low.includes(b.toLowerCase()))) continue;
                       let score = 0;
                       for (const w of want) { if (low.includes(w)) score += 10; }
                       if (el.id && want.some(w => el.id.toLowerCase().includes(w))) score += 8;
                       if (el.classList.contains('layui-btn')) score += 1;
                       if (score > 0) scored.push({el, score, text});
                     }
                     scored.sort((a,b) => b.score - a.score);
                     if (scored.length) { scored[0].el.click(); return scored[0].text; }
                     // Last resort: first visible submit/button in a form.
                     for (const el of els) {
                       if (!visible(el)) continue;
                       const text = ((el.innerText || el.value || '') + '').trim().toLowerCase();
                       if (bad.some(b => text.includes(b.toLowerCase()))) continue;
                       el.click(); return (el.innerText||el.value||'').trim();
                     }
                     return '';
                   }""",
                label,
            )
            if js_clicked:
                logger.info("%s button clicked via JS fallback: %s", label, js_clicked)
                clicked = True
        if not clicked:
            raise ElementNotFoundError(
                str(self.page_sel.get(button_key, "")),
                f"{label} button",
            )
        try:
            await self.page.wait_for_load_state("networkidle", timeout=3000)
        except Exception:
            try:
                await self.page.wait_for_load_state("domcontentloaded", timeout=2000)
            except Exception:
                pass
        logger.info(f"{label} started: {target_ip}")
        return {
            "target_ip": target_ip,
            "target_readback": target_readback,
            "target_selector": target_selector,
            "started": target_readback == target_ip,
        }

    async def get_result(self) -> str:
        """轮询 .218/旧固件结果区域，返回实际诊断文本。"""
        if not self.page_sel.get("result_area"):
            raise ElementNotFoundError("result_area", "selector missing")

        async def has_result() -> bool:
            return bool(await self._read_first_text(self.page_sel.get("result_area")))

        await self._wait_for(has_result, timeout=15)
        result = await self._read_first_text(self.page_sel.get("result_area"))
        logger.info(f"Diagnose result: {result[:200]}")
        return result

    async def traceroute(self, target_ip: str) -> dict:
        """执行 Traceroute 诊断

        Args:
            target_ip: 目标IP地址
        """
        return await self._run_diagnosis(
            "traceroute_btn", target_ip, "Traceroute"
        )
