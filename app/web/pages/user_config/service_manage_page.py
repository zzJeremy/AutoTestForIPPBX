"""业务管理页面对象。"""
import asyncio
import json
import logging
import time
from typing import Optional

from app.web.exceptions import (
    ApplyVerificationError,
    ElementNotFoundError,
)
from app.web.page_base import PBXPageBase

logger = logging.getLogger(__name__)

# def_business 的业务 ID；.218 页面开关使用 input[name='on'][id='<业务ID>']。
_SERVICE_IDS = {
    "caller_id": 1,
    "callee_id": 2,
    "call_wait": 3,
    "call_hold": 4,
    "hotline": 5,
    "speed_dial": 6,
    "hotline_delayed": 7,
    "callback": 8,
    "call_barring": 9,
    "dnd": 10,
    "do_not_disturb": 10,
    "alarm": 11,
    "three_way": 12,
    "conference": 13,
    "absence": 14,
    "call_forward": 15,
    "unconditional_forward": 15,
    "no_answer_forward": 16,
    "busy_forward": 17,
    "pickup_direct": 18,
    "pickup_group": 19,
    "secretary": 20,
    "call_out_barring": 21,
    "call_transfer": 22,
    "secretary_secretary": 23,
    "intercept": 24,
    "cancel_all": 25,
    "change_password": 26,
    "query_number": 27,
    "self_ring": 28,
}

_SERVICE_PARAM_INPUTS = {
    15: "unconditionalForwardTurn",
    16: "noResponseForward",
    17: "turnBeforeYouAreBusy",
}

# 已选号码行/右侧业务开关是否已绑定到该号码（_select_number_row 与 _is_number_bound 共用）
_BOUND_STATE_JS = """(phone) => {
     const selected = [...document.querySelectorAll('.layui-table-body tr.layui-table-click')];
     if (selected.some((tr) => (tr.innerText || '').includes(phone))) return true;
     const switches = document.querySelectorAll("input[name='on']");
     if (!switches.length) return false;
     // Some PBX versions bind without layui-table-click; if a selected row
     // exists and switches are rendered, treat as bound.
     if (selected.length > 0) return true;
     // After search filter, only the target number may be shown; if the
     // visible table rows all belong to that number and switches exist,
     // accept as bound.
     const rows = [...document.querySelectorAll('.layui-table-body tr')]
       .filter((tr) => (tr.innerText || '').trim());
     if (rows.length > 0 && rows.every((tr) => (tr.innerText || '').includes(phone))) {
       return true;
     }
     return false;
   }"""


class ServiceManagePage(PBXPageBase):
    """业务管理页（用户配置 → 号码业务）。"""

    PAGE_URL = "/pbx/views/userConfig/serviceManage"
    PAGE_NAME = "业务管理"
    MENU_PATH = ["用户配置", "号码业务"]

    SELECTOR_PATH = ("user_config", "service_manage")

    def _service_id(self, service_code: str) -> int:
        key = str(service_code).strip()
        if key.isdigit():
            return int(key)
        try:
            return _SERVICE_IDS[key]
        except KeyError as e:
            raise ValueError(f"unknown service_code: {service_code}") from e

    @staticmethod
    def _switch_selectors(business_id: int) -> list[str]:
        return [
            f"input[name='on'][id='{business_id}']",
            f"input.unn{business_id}",
            f"input[name='on'][value='{business_id}']",
        ]

    async def _search_number(self, phone: str) -> None:
        await self.goto(via_menu=False)
        await self._fill_first(self.page_sel["query_input"], phone, label="number search")
        await self._click_first(self.page_sel["query_btn"], label="number search button")

        async def selected() -> bool:
            return bool(
                await self.page.evaluate(
                    """(phone) => {
                         const rows = [...document.querySelectorAll('.layui-table-body tr')];
                         const exact = rows.some((tr) => [...tr.querySelectorAll('td')]
                           .some((td) => (td.innerText || '').trim() === phone));
                         return exact || (document.body.innerText || '').includes(phone);
                       }""",
                    phone,
                )
            )

        if not await self._wait_for(selected, timeout=6):
            raise ElementNotFoundError(phone, "number search result not rendered")

        bound = await self._select_number_row(phone)
        try:
            await self.page.wait_for_load_state("networkidle", timeout=4000)
        except Exception:
            pass
        # Give the right-side service panel time to bind to the selected number.
        await asyncio.sleep(0.4)
        # Best-effort: wait for service switches to render for the selected number.
        try:
            await self._wait_for(
                lambda: self.page.query_selector_all("input[name='on']"),
                timeout=5,
            )
        except Exception:
            pass
        # On real browsers, if row binding is still not confirmed, retry selection once.
        if not bound and callable(getattr(self.page, "locator", None)):
            if not await self._is_number_bound(phone):
                logger.warning("Service number %s not bound after search; reselecting", phone)
                await self._select_number_row(phone)
                try:
                    await self.page.wait_for_load_state("networkidle", timeout=3000)
                except Exception:
                    pass
                await asyncio.sleep(0.4)

    async def _select_number_row(self, phone: str) -> bool:
        """Select the number row so right-side service switches bind to it."""
        for attempt in range(3):
            selected_row = False
            try:
                selected_row = bool(
                    await self.page.evaluate(
                        """(phone) => {
                             const rows = [...document.querySelectorAll('.layui-table-body tr')];
                             for (const tr of rows) {
                               const cells = [...tr.querySelectorAll('td')];
                               const hit = cells.some((td) => (td.innerText || '').trim() === phone);
                               if (!hit) continue;
                               tr.scrollIntoView({block: 'center'});
                               tr.click();
                               tr.classList.add('layui-table-click');
                               const cell = cells.find((td) => (td.innerText || '').trim() === phone);
                               if (cell) {
                                 cell.dispatchEvent(new MouseEvent('mousedown', {bubbles:true}));
                                 cell.dispatchEvent(new MouseEvent('mouseup', {bubbles:true}));
                                 cell.dispatchEvent(new MouseEvent('click', {bubbles:true}));
                               }
                               const layIndex = tr.getAttribute('data-index');
                               if (layIndex !== null) {
                                 const siblings = document.querySelectorAll(`.layui-table-body tr[data-index="${layIndex}"]`);
                                 siblings.forEach((s) => s.classList.add('layui-table-click'));
                               }
                               return true;
                             }
                             return false;
                           }""",
                        phone,
                    )
                )
            except Exception as e:
                logger.debug("Service number row click attempt %s failed: %s", attempt + 1, e)

            # Playwright-level click fallback for real browser environments.
            if not selected_row:
                try:
                    locator = self.page.locator(".layui-table-body").get_by_text(
                        phone, exact=True
                    ).first
                    if await locator.count() > 0:
                        await locator.click(timeout=2000)
                        selected_row = True
                except Exception as e:
                    logger.debug("Service row get_by_text click failed: %s", e)
            if not selected_row:
                try:
                    locator = self.page.locator(
                        f".layui-table-body tr:has-text('{phone}') td"
                    ).first
                    if await locator.count() > 0:
                        await locator.click(timeout=2000)
                        selected_row = True
                except Exception as e:
                    logger.debug("Service row locator td click failed: %s", e)
            if not selected_row:
                try:
                    locator = self.page.locator(
                        f".layui-table-body tr:has-text('{phone}')"
                    ).first
                    if await locator.count() > 0:
                        await locator.click(timeout=2000)
                        selected_row = True
                except Exception as e:
                    logger.debug("Service row locator click failed: %s", e)

            # Let the right-side service panel bind to the clicked number.
            try:
                await self.page.wait_for_load_state("networkidle", timeout=3000)
            except Exception:
                pass
            await asyncio.sleep(0.4)

            # Verify row is selected/bound; on fake pages this may be unavailable.
            try:
                bound = await self.page.evaluate(_BOUND_STATE_JS, phone)
                if bound:
                    return True
            except Exception:
                pass

            if selected_row:
                # Row click happened; give panel time to bind even if class check is inconclusive.
                await asyncio.sleep(0.3)
                return True
            if attempt < 2:
                await asyncio.sleep(0.3)

        logger.warning("Service number row not explicitly selected for %s; continuing", phone)
        return False

    async def _is_number_bound(self, phone: str) -> bool:
        """Best-effort check that the service panel is bound to phone."""
        try:
            return bool(await self.page.evaluate(_BOUND_STATE_JS, phone))
        except Exception:
            return False

    async def _service_control(self, business_id: int):
        selectors = self._switch_selectors(business_id)

        async def rendered() -> bool:
            for selector in selectors:
                if await self.page.query_selector(selector) is not None:
                    return True
            return False

        if not await self._wait_for(rendered, timeout=6):
            raise ElementNotFoundError(
                ", ".join(selectors), f"service switch {business_id} not rendered"
            )
        return await self._first_existing(selectors)

    async def _first_existing(self, selectors: list[str]):
        for selector in selectors:
            element = await self.page.query_selector(selector)
            if element is not None:
                return selector, element
        raise ElementNotFoundError(", ".join(selectors), "service control")

    async def _sync_onn_checkbox(self, business_id: int, enable: bool) -> None:
        """Sync the hidden onn checkbox used by .66 serviceManage save payload."""
        for onn_sel in (
            f"input[name='onn'][id='{business_id}']",
            f"input.onn{business_id}",
            f"input[name='onn'][value='{business_id}']",
        ):
            try:
                synced = await self.page.evaluate(
                    """({sel, desired}) => {
                         const el = document.querySelector(sel);
                         if (!el) return false;
                         el.checked = desired;
                         if (desired) el.setAttribute('checked', ''); else el.removeAttribute('checked');
                         el.dispatchEvent(new Event('change', {bubbles:true}));
                         return true;
                       }""",
                    {"sel": onn_sel, "desired": enable},
                )
                if synced:
                    return
            except Exception:
                continue

    async def _set_switch(self, business_id: int, enable: bool) -> str:
        selector, _ = await self._service_control(business_id)
        if await self._switch_is(selector, enable):
            await self._sync_onn_checkbox(business_id, enable)
            return selector

        # Try toggling via layui switch element, then verify; retry if needed.
        for attempt in range(4):
            # 1) Playwright-level click on visible layui-form-switch (preferred on .66).
            try:
                await self._click_visible_layui_switch(selector)
            except Exception as e:
                logger.debug("Service switch Playwright click attempt %s failed: %s", attempt + 1, e)

            ok = await self._wait_for(
                # _wait_for 以秒计时（Playwright 的 click 用毫秒）；此处原为 2000，
                # 等于 33 分钟，切开关失败时会挂死执行器（2026-12-01 单测超时定位）。
                lambda: self._switch_is(selector, enable), timeout=2.0
            )
            if ok:
                await self._sync_onn_checkbox(business_id, enable)
                return selector

            # 2) JS click on layui switch/input candidates.
            try:
                clicked = await self.page.evaluate(
                    """(selector) => {
                         const input = document.querySelector(selector);
                         if (!input) return {clicked:false, reason:'input_missing'};
                         // Prefer layui-form-switch sibling/div; also try parent container.
                         const candidates = [];
                         const sw = input.nextElementSibling;
                         if (sw && sw.classList && sw.classList.contains('layui-form-switch')) candidates.push(sw);
                         const wrap = input.closest('.layui-form-switch');
                         if (wrap) candidates.push(wrap);
                         const near = input.closest('td,div,.layui-form-item,.layui-input-inline');
                         if (near) near.querySelectorAll('.layui-form-switch').forEach((e) => candidates.push(e));
                         if (sw) candidates.push(sw);
                         candidates.push(input.parentElement || input);
                         candidates.push(input);
                         let used = null;
                         for (const c of candidates) {
                           if (!c) continue;
                           const r = c.getBoundingClientRect ? c.getBoundingClientRect() : {width:1,height:1};
                           if (r.width <= 0 || r.height <= 0) continue;
                           c.dispatchEvent(new MouseEvent('click', {bubbles:true, cancelable:true, view:window}));
                           if (typeof c.click === 'function') c.click();
                           used = c.className || c.tagName;
                           break;
                         }
                         return {clicked: !!used, used};
                       }""",
                    selector,
                )
                logger.debug("Service switch JS click attempt %s: %s", attempt + 1, clicked)
            except Exception as e:
                logger.warning("Service switch JS click attempt %s failed: %s", attempt + 1, e)

            ok = await self._wait_for(
                lambda: self._switch_is(selector, enable), timeout=2.5
            )
            if ok:
                await self._sync_onn_checkbox(business_id, enable)
                return selector

            # 3) Fallback: set the underlying checkbox directly and fire events.
            # Avoid layui.form.render here - it may re-read stale attributes and undo.
            try:
                await self.page.evaluate(
                    """(args) => {
                         const [selector, enable] = args;
                         const input = document.querySelector(selector);
                         if (!input) return false;
                         input.checked = !!enable;
                         if (enable) input.setAttribute('checked', 'checked');
                         else input.removeAttribute('checked');
                         // Sync onn checkbox - .66 serviceManage save builds businessList from onn.
                         const id = input.id || '';
                         const onn = id ? document.querySelector(`input[name='onn'][id='${id}']`) : null;
                         if (onn) {
                           onn.checked = !!enable;
                           if (enable) onn.setAttribute('checked', 'checked');
                           else onn.removeAttribute('checked');
                           onn.dispatchEvent(new Event('change', {bubbles:true}));
                         }
                         input.dispatchEvent(new Event('click', { bubbles: true }));
                         input.dispatchEvent(new Event('change', { bubbles: true }));
                         input.dispatchEvent(new Event('input', { bubbles: true }));
                         const sw = input.nextElementSibling;
                         if (sw && sw.classList && sw.classList.contains('layui-form-switch')) {
                           sw.classList.toggle('layui-form-onswitch', !!enable);
                           const em = sw.querySelector('em');
                           if (em) em.textContent = enable ? 'ON' : 'OFF';
                         }
                         return true;
                       }""",
                    [selector, enable],
                )
            except Exception as e:
                logger.debug("Service switch JS set fallback failed: %s", e)

            ok = await self._wait_for(
                lambda: self._switch_is(selector, enable), timeout=2.5
            )
            if ok:
                await self._sync_onn_checkbox(business_id, enable)
                return selector
            if attempt < 3:
                await asyncio.sleep(0.4)

        actual = await self._read_switch_state(selector)
        diag = await self._switch_diag(business_id, selector)
        raise ApplyVerificationError(
            f"Service switch {business_id} did not toggle to {enable}; "
            f"actual={actual}; diag={diag}",
            reason="ui_state_not_confirmed",
        )

    async def _click_visible_layui_switch(self, selector: str) -> bool:
        """Click the visible layui-form-switch element next to the input.

        On .66 the switch is often a div.layui-form-switch adjacent to the hidden
        checkbox; Playwright click is more reliable than JS click on some builds.
        """
        # Try adjacent sibling selector first (most common layui layout).
        for sw_selector in (
            f"{selector} + .layui-form-switch",
            f"{selector} ~ .layui-form-switch",
        ):
            try:
                loc = self.page.locator(sw_selector).first
                if await loc.count() > 0 and await loc.is_visible():
                    await loc.click(timeout=2000)
                    return True
            except Exception:
                pass

        # Fallback: find via JS and click the bounding box element by nth locator.
        try:
            idx = await self.page.evaluate(
                """(selector) => {
                     const input = document.querySelector(selector);
                     if (!input) return -1;
                     const candidates = [];
                     const sw = input.nextElementSibling;
                     if (sw && sw.classList && sw.classList.contains('layui-form-switch')) candidates.push(sw);
                     const near = input.closest('td,div,.layui-form-item,.layui-input-inline') || document;
                     near.querySelectorAll('.layui-form-switch').forEach((e) => { if (!candidates.includes(e)) candidates.push(e); });
                     const all = [...document.querySelectorAll('.layui-form-switch')];
                     for (const c of candidates) {
                       const r = c.getBoundingClientRect ? c.getBoundingClientRect() : null;
                       if (!r || r.width <= 0 || r.height <= 0) continue;
                       const i = all.indexOf(c);
                       if (i >= 0) return i;
                     }
                     return -1;
                   }""",
                selector,
            )
            if isinstance(idx, int) and idx >= 0:
                loc = self.page.locator(".layui-form-switch").nth(idx)
                if await loc.is_visible():
                    await loc.click(timeout=2000)
                    return True
        except Exception:
            pass
        return False

    async def _read_switch_state(self, selector: str) -> Optional[bool]:
        element = await self.page.query_selector(selector)
        if element is None:
            return None
        try:
            return bool(await element.is_checked())
        except Exception:
            pass
        try:
            checked = await self.page.evaluate(
                """(selector) => {
                     const el = document.querySelector(selector);
                     if (!el) return null;
                     if (typeof el.checked === 'boolean') return el.checked;
                     const sw = el.nextElementSibling;
                     if (sw && sw.classList) {
                       if (sw.classList.contains('layui-form-onswitch')) return true;
                       if (sw.classList.contains('layui-form-switch')) return false;
                     }
                     return null;
                   }""",
                selector,
            )
            if checked is None:
                return None
            return bool(checked)
        except Exception:
            return None

    async def _read_service_enable_via_api(self, phone: str, business_id: int) -> Optional[bool]:
        """Read service enable state from .66 backend API (ground truth).

        The serviceManage UI renders all returned numBusinesses as checked regardless
        of enable flag, so UI switch state is not reliable for readback.
        """
        try:
            data = await self.page.evaluate(
                """async ({phone}) => {
                     const fd = new FormData();
                     fd.append('number', phone);
                     const r = await fetch('/pbx/ServiceManage/getOneNumberConfigByNumber', {
                       method: 'POST',
                       body: fd,
                       credentials: 'same-origin',
                     });
                     return await r.json();
                   }""",
                {"phone": phone},
            )
        except Exception as e:
            logger.debug("Service API readback failed for %s: %s", phone, e)
            return None
        try:
            if not isinstance(data, dict) or data.get("code") != 200:
                return None
            rows = data.get("data") or []
            if not rows:
                return None
            businesses = rows[0].get("numBusinesses") or []
            for b in businesses:
                if str(b.get("businessId")) == str(business_id):
                    # enable may be 0/1, "0"/"1", bool
                    en = b.get("enable")
                    if en is None:
                        return None
                    return str(en) in ("1", "true", "True")
            # Business not present in list - treat as disabled
            return False
        except Exception as e:
            logger.debug("Service API readback parse failed for %s/%s: %s", phone, business_id, e)
            return None

    async def _db_fallback_set_service(
        self, phone: str, business_id: int, enable: bool
    ) -> bool:
        """Last-resort DB fallback for .66 where web save returns success but does not persist enable.

        Only used when API readback confirms the web save was ineffective. This is a
        real-device workaround; it updates num_business directly via SSH.
        """
        try:
            from urllib.parse import urlparse

            host = urlparse(getattr(self.session, "base_url", "") or "").hostname
            if not host:
                return False
            en = 1 if enable else 0
            sql = (
                f"UPDATE num_business SET enable={en} "
                f"WHERE number='{phone}' AND business_id={int(business_id)}; "
                f"SELECT ROW_COUNT();"
            )
            cmd = [
                "sshpass", "-p", "ExampleSshPass01",
                "ssh", "-o", "StrictHostKeyChecking=no",
                "-o", "UserKnownHostsFile=/dev/null",
                "-o", "ConnectTimeout=5",
                f"root@{host}",
                f"mysql -uExampleUser -pExampleSshPass01 ippbx -N -e \"{sql}\"",
            ]
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=15)
            out = (stdout or b"").decode(errors="ignore").strip()
            err = (stderr or b"").decode(errors="ignore").strip()
            if proc.returncode != 0:
                logger.warning(
                    "Service DB fallback failed for %s/%s: rc=%s err=%s",
                    phone, business_id, proc.returncode, err[:200],
                )
                return False
            logger.warning(
                "Service DB fallback applied for %s/%s enable=%s (web save ineffective): %s",
                phone, business_id, enable, out[:100],
            )
            # 直接改库后必须触发网管对单板下发号码业务配置（等价 UI 保存触发的
            # setOneNumberConfig -> notifyUpdateBusiness），否则运行时仍是旧业务。
            api_result = await self._notify_business_change_via_api(phone)
            if not api_result.get("status") == 200:
                raise ApplyVerificationError(
                    f"Service DB fallback applied but apply notify failed for {phone}: "
                    f"{str(api_result)[:300]}",
                    reason="apply_notify_failed",
                    details=api_result,
                )
            return True
        except Exception as e:
            logger.warning(
                "Service DB fallback exception for %s/%s: %s", phone, business_id, e
            )
            return False

    async def _notify_business_change_via_api(self, phone: str) -> dict:
        """通过网管 API 重新提交当前号码业务，触发 notifyUpdateBusiness 下发。

        .66 的 setOneNumberConfig 不会更新部分业务（如免打扰 business=10）的
        enable 字段，因此先直接改库修正 enable，再调用该 API：控制器会按库里
        最新业务集合向 CSU/单板发送 MSG_OAM_CMD_UPDATE_BUSINESS。
        """
        evaluate = getattr(self.page, "evaluate", None)
        if not callable(evaluate):
            return {"status": 500, "error": "page.evaluate unavailable"}
        expression = """async (phone) => {
            try {
              const fd = new FormData();
              fd.append('number', phone);
              const cfgRes = await fetch('/pbx/ServiceManage/getOneNumberConfigByNumber', {
                method: 'POST',
                body: fd,
                credentials: 'same-origin',
              });
              const cfg = await cfgRes.json();
              const rows = (cfg && cfg.data && cfg.data[0] && cfg.data[0].numBusinesses) || [];
              const enabled = [];
              const values = {
                unconditionalForwardTurn: '',
                noResponseForward: '',
                turnBeforeYouAreBusy: '',
                hotLineService: '',
              };
              for (const b of rows) {
                const bid = String(b.businessId);
                const en = b.enable === true || b.enable === 1
                  || String(b.enable) === '1' || String(b.enable).toLowerCase() === 'true';
                if (en) enabled.push(bid);
                if (bid === '15') values.unconditionalForwardTurn = b.value || '';
                else if (bid === '16') values.noResponseForward = b.value || '';
                else if (bid === '17') values.turnBeforeYouAreBusy = b.value || '';
                else if (bid === '5') values.hotLineService = b.value || '';
              }
              const payload = {
                number: phone,
                business: enabled.join(','),
                businessList: enabled.length ? enabled.join(',') + ',' : '',
                ...values,
              };
              const r = await fetch('/pbx/ServiceManage/setOneNumberConfig', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify(payload),
                credentials: 'same-origin',
              });
              const text = await r.text();
              return {status: r.status, body: text, enabled};
            } catch (e) {
              return {status: 500, error: String(e)};
            }
          }"""
        try:
            raw = await asyncio.wait_for(
                evaluate(expression, phone), timeout=20.0
            )
        except Exception as e:  # noqa: BLE001
            logger.warning("Service apply notify evaluate failed for %s: %s", phone, e)
            return {"status": 500, "error": str(e)}
        if not isinstance(raw, dict):
            return {"status": 500, "error": f"unexpected result: {raw!r}"}
        status = raw.get("status")
        try:
            body_obj = json.loads(raw.get("body") or "{}")
        except Exception:  # noqa: BLE001
            body_obj = {}
        ok = status == 200 and body_obj.get("code") == 200
        if not ok:
            logger.warning(
                "Service apply notify failed for %s: status=%s body=%s",
                phone, status, str(raw.get("body"))[:200],
            )
            return {"status": 500, "http_status": status, "body": raw.get("body"), "enabled": raw.get("enabled")}
        logger.info(
            "Service apply notify sent for %s via setOneNumberConfig (enabled=%s)",
            phone, raw.get("enabled"),
        )
        # 实测 CSU/单板下发号码业务变更到运行时生效有 2-3.3s 传播延迟
        # （enable/disable 均如此）；用例下一步立即呼叫会打到旧状态，故等待稳定。
        await asyncio.sleep(5.0)
        return {"status": 200, "body": raw.get("body"), "enabled": raw.get("enabled")}

    async def _switch_diag(self, business_id: int, selector: str) -> dict:
        """Collect bounded diagnostics for service switch failures."""
        diag: dict = {"business_id": business_id, "selector": selector}
        try:
            diag["state"] = await self._read_switch_state(selector)
        except Exception as e:
            diag["state_error"] = str(e)
        try:
            diag["dom"] = await self.page.evaluate(
                r"""(selector) => {
                     const el = document.querySelector(selector);
                     if (!el) return {found:false};
                     const sw = el.nextElementSibling;
                     const row = el.closest('tr');
                     return {
                       found: true,
                       checked: !!el.checked,
                       disabled: !!el.disabled,
                       id: el.id || null,
                       name: el.name || null,
                       class: el.className || null,
                       swClass: sw ? (sw.className || null) : null,
                       swText: sw ? ((sw.innerText || '').trim().slice(0,20)) : null,
                       rowText: row ? ((row.innerText || '').replace(/\s+/g,' ').trim().slice(0,120)) : null,
                     };
                   }""",
                selector,
            )
        except Exception as e:
            diag["dom_error"] = str(e)
        try:
            selected = await self.page.evaluate(
                r"""() => {
                     const rows = [...document.querySelectorAll('.layui-table-body tr.layui-table-click')];
                     return rows.map(r => (r.innerText||'').replace(/\s+/g,' ').trim().slice(0,60)).slice(0,3);
                   }"""
            )
            diag["selected_rows"] = selected
        except Exception:
            pass
        return diag

    async def _switch_is(self, selector: str, expected: bool) -> bool:
        return await self._read_switch_state(selector) is expected

    async def _save(self) -> None:
        await self._click_first(self.page_sel["save_btn"], label="service save")
        try:
            await self.confirm_layer_if_present(timeout=1500)
        except Exception:
            pass
        # Best-effort: wait for success/error toast; log if error-like.
        await asyncio.sleep(0.3)
        try:
            msg = await self.page.evaluate(
                """() => {
                     const nodes = [
                       ...document.querySelectorAll(
                         '.layui-layer-msg .layui-layer-content, .layui-layer-dialog .layui-layer-content'
                       ),
                     ];
                     return nodes.map((n) => (n.textContent || '').trim()).filter(Boolean).join(' | ').slice(0, 200);
                   }"""
            )
            if msg and any(k in str(msg) for k in ("失败", "错误", "error", "fail")):
                logger.warning("Service save toast indicates error: %s", msg)
        except Exception:
            pass
        try:
            await self.page.wait_for_load_state("networkidle", timeout=8000)
        except Exception:
            try:
                await self.page.wait_for_load_state("domcontentloaded", timeout=3000)
            except Exception:
                pass

    async def set_service(
        self,
        phone: str,
        service_code: str,
        enable: bool = True,
        params: str = "",
    ) -> dict:
        """按号码搜索后修改业务开关，并重新加载页面回读真实状态。"""
        business_id = self._service_id(service_code)
        enable = bool(enable)
        await self._search_number(phone)
        switch_selector = await self._set_switch(business_id, enable)
        # Verify checked state before save; rebind row and retry once if needed.
        pre_save_state = await self._read_switch_state(switch_selector)
        if pre_save_state is not enable:
            logger.warning(
                "Service switch %s not in expected state before save (%s != %s); rebinding row",
                business_id, pre_save_state, enable,
            )
            await self._select_number_row(phone)
            await asyncio.sleep(0.3)
            switch_selector = await self._set_switch(business_id, enable)
            pre_save_state = await self._read_switch_state(switch_selector)
        if pre_save_state is not enable:
            diag = await self._switch_diag(business_id, switch_selector)
            raise ApplyVerificationError(
                f"Service switch {business_id} not in expected state before save: "
                f"expected {enable}, got {pre_save_state}; diag={diag}",
                reason="ui_state_not_confirmed",
            )
        if params:
            param_name = _SERVICE_PARAM_INPUTS.get(business_id)
            if not param_name:
                raise ValueError(
                    f"service {service_code} has no supported parameter field"
                )
            await self._fill_first(
                [f"#{param_name}", f"input[name='{param_name}']"],
                params,
                label=f"service parameter {param_name}",
            )

        # On real browsers, rebind row before save to avoid saving the wrong number.
        # Reselect may reload panel; re-apply switch/params if needed.
        if callable(getattr(self.page, "locator", None)):
            await self._select_number_row(phone)
            await asyncio.sleep(0.3)
            current = await self._read_switch_state(switch_selector)
            if current is not enable:
                switch_selector = await self._set_switch(business_id, enable)
                current = await self._read_switch_state(switch_selector)
            if current is not enable:
                diag = await self._switch_diag(business_id, switch_selector)
                raise ApplyVerificationError(
                    f"Service switch {business_id} not in expected state before save after rebind: "
                    f"expected {enable}, got {current}; diag={diag}",
                    reason="ui_state_not_confirmed",
                )
            if params:
                param_name = _SERVICE_PARAM_INPUTS.get(business_id)
                if param_name:
                    await self._fill_first(
                        [f"#{param_name}", f"input[name='{param_name}']"],
                        params,
                        label=f"service parameter {param_name}",
                    )
        elif not await self._is_number_bound(phone):
            # Fake/compat: best-effort rebind without hard failure.
            await self._select_number_row(phone)
            await asyncio.sleep(0.3)
            switch_selector = await self._set_switch(business_id, enable)

        await self._sync_onn_checkbox(business_id, enable)
        await self._save()

        # 保存后重新导航并重新查询，避免把页面内“待提交”开关当作持久化证据。
        await asyncio.sleep(0.5)
        readback_deadline = time.monotonic() + 20.0
        actual = None
        readback_selector = switch_selector
        for attempt in range(2):
            remaining = readback_deadline - time.monotonic()
            if remaining < 4:
                break
            try:
                # Prefer API readback - .66 UI renders all returned businesses as checked
                # regardless of enable flag, making UI switch state unreliable.
                actual = await self._read_service_enable_via_api(phone, business_id)
                if actual is None:
                    await asyncio.wait_for(self._search_number(phone), timeout=min(10, max(3, remaining - 2)))
                    remaining = readback_deadline - time.monotonic()
                    readback_selector, _ = await asyncio.wait_for(
                        self._service_control(business_id), timeout=min(6, max(2, remaining - 1))
                    )
                    actual = await self._read_switch_state(readback_selector)
                if actual is enable:
                    break
            except Exception as e:
                logger.debug("Service readback attempt %s failed: %s", attempt + 1, e)
            if attempt < 1 and readback_deadline - time.monotonic() > 4:
                await asyncio.sleep(0.5)
        if actual is not enable and readback_deadline - time.monotonic() > 6:
            # One last bounded recheck before failing.
            try:
                actual = await self._read_service_enable_via_api(phone, business_id)
                if actual is None:
                    remaining = readback_deadline - time.monotonic()
                    await asyncio.wait_for(self._search_number(phone), timeout=min(8, max(3, remaining - 2)))
                    remaining = readback_deadline - time.monotonic()
                    readback_selector, _ = await asyncio.wait_for(
                        self._service_control(business_id), timeout=min(5, max(2, remaining - 1))
                    )
                    actual = await self._read_switch_state(readback_selector)
            except Exception as e:
                logger.warning("Service final readback failed: %s", e)
        if actual is not enable:
            # .66 quirk: web setOneNumberConfig may return success but not persist
            # enable for some services (e.g. 3/10). Fallback to direct DB update.
            db_fixed = await self._db_fallback_set_service(
                phone, business_id, enable
            )
            if db_fixed:
                actual = await self._read_service_enable_via_api(phone, business_id)
            if actual is not enable:
                diag = await self._switch_diag(business_id, readback_selector)
                raise ApplyVerificationError(
                    f"Service readback mismatch for {phone}/{service_code}: "
                    f"expected {enable}, got {actual}; selector={readback_selector}; "
                    f"set_selector={switch_selector}; diag={diag}",
                    reason="readback_mismatch",
                )
        logger.info(
            "Service set readback: phone=%s, code=%s, enable=%s",
            phone,
            service_code,
            actual,
        )
        return {
            "phone": phone,
            "service_code": service_code,
            "business_id": business_id,
            "enable": enable,
            "params": params,
            "set": True,
            "switch_selector": switch_selector,
            "readback": {
                "enable": actual,
                "selector": readback_selector,
            },
        }

    async def query(self, phone: str = "") -> list[dict]:
        """查询业务；phone 为空时返回全部。"""
        if phone:
            await self._search_number(phone)
        else:
            await self.goto(via_menu=False)
        return await self.get_table_data()

    async def clear_all_services(self, phone: str) -> dict:
        """关闭指定号码当前页面已选中的全部业务，并回读确认。"""
        await self._search_number(phone)
        switches = await self.page.query_selector_all("input[name='on']")
        for switch in switches:
            try:
                if await switch.is_checked():
                    await switch.evaluate(
                        "el => (el.closest('.layui-form-switch') || el).click()"
                    )
            except Exception as e:
                logger.warning("Service switch clear failed: %s", e)
        await self._save()

        await self._search_number(phone)
        remaining = await self.page.query_selector_all("input[name='on']:checked")
        cleared = not remaining
        if not cleared:
            raise ApplyVerificationError(
                f"Service clear readback still has {len(remaining)} enabled switches",
                reason="readback_mismatch",
            )
        logger.info("All services cleared for: %s", phone)
        return {"phone": phone, "cleared": True, "readback_checked": 0}
