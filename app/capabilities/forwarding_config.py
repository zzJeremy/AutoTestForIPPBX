"""
IPPBX 网管前转业务开通封装

通过 WebPagePlugin 驱动 PBX 网管（Playwright），为指定号码开通
无条件前转 / 无应答前转 / 遇忙前转，并在网管点击"应用"使配置生效。

业务流程：
1. 登录网管
2. 进入"号码业务"页，勾选对应前转业务权限，点击应用
3. 进入"号码配置"页，找到该号码编辑行，填写"转移号码"，点击应用

UI 选择器（checkbox / 输入框 / 应用按钮）基于
references/PBX网管系统界面自动化参考手册.md 的 LayUI 结构（.layui-form /
.layui-table / #div_menu）约定，实际字段 name 需在真实网管上抓取确认。

禁止 mock：本模块所有动作均作用于真实网管，无单测。
"""

import asyncio
import json
import logging
import time
from typing import Any

from app.config import setting_or
from app.services.device_db import FORWARD_TYPE_TO_BUSINESS_ID

logger = logging.getLogger(__name__)


# 前转类型 → 网管"号码业务"页业务名称（勾选文字，用于定位 checkbox）
FORWARD_TYPE_TO_BUSINESS_LABEL: dict[str, str] = {
    "unconditional": "无条件转",
    "no_answer": "无应答转",
    "busy": "遇忙前转",
}
FORWARD_TYPE_TO_SWITCH_ID: dict[str, str] = {
    "unconditional": "15",
    "no_answer": "16",
    "busy": "17",
}
FORWARD_TYPE_TO_TARGET_INPUT_ID: dict[str, str] = {
    "unconditional": "unconditionalForwardTurn",
    "no_answer": "noResponseForward",
    "busy": "turnBeforeYouAreBusy",
}

# F220 禁止呼出业务在网管"号码业务"页的业务标签
CALL_BAR_BUSINESS_LABEL = "禁止呼出"
CALL_BAR_SWITCH_ID = "21"

# 网管页面 URL（相对于 ippbx_url 根）
SERVICE_MANAGE_PATH = "/pbx/views/userConfig/serviceManage"
NUMBER_CONFIG_PATH = "/pbx/views/userConfig/numberConfig"
# Sprint H-C: F407 系统参数配置页
SYSTEM_PARAMS_PATH = "/pbx/views/systemConfig/params"

# 页面内"应用"按钮选择器（LayUI 常见提交按钮）
APPLY_SELECTOR = "button:has-text('应用')"
# 号码业务页实际使用“保存”提交当前号码的业务配置。
SAVE_SELECTOR = "button:has-text('保存')"
NUMBER_SEARCH_INPUT_SELECTOR = "#selectNumber"
NUMBER_SEARCH_BUTTON_SELECTOR = "#selectBtn"
# 顶部导航"一键应用"按钮：位于用户操作下拉菜单，文本为"一键应用"
ONE_CLICK_APPLY_SELECTOR = "#li_notifyAll"


# F407: 系统参数 → 网管输入框 name 映射
SYSTEM_PARAM_FIELD_MAP: dict[str, str] = {
    "global_ringback": "input[name='globalRingback']",          # 全局彩铃
    "max_concurrent_calls": "input[name='maxConcurrentCalls']",  # 呼叫并发限制
    "nms_address": "input[name='nmsAddress']",                   # 统一网管地址
    "feature_code_prefix": "input[name='featureCodePrefix']",    # 功能码自定义前缀
}


async def configure_system_params(
    plugin: Any,
    params: dict,
    ippbx_url: str = "http://198.51.100.1",
    ippbx_user: str | None = None,
    ippbx_password: str | None = None,
    apply_wait: float = 2.0,
) -> bool:
    """F407: 配置 IPPBX 系统参数。

    通过网管 Web 自动化填表配置系统参数，支持以下键：
    - global_ringback: 全局彩铃文件路径或启用标志
    - max_concurrent_calls: 呼叫并发限制（int）
    - nms_address: 统一网管地址（IP:port）
    - feature_code_prefix: 功能码自定义前缀

    Args:
        plugin: WebPagePlugin 实例
        params: 参数字典，键见 SYSTEM_PARAM_FIELD_MAP
        ippbx_url / ippbx_user / ippbx_password: 网管登录信息
        apply_wait: 应用后等待秒数

    Returns:
        True=配置成功；False=失败（详见日志）
    """
    ippbx_user = setting_or(ippbx_user, "device_web_user")
    ippbx_password = setting_or(ippbx_password, "device_web_password")
    if not params or not isinstance(params, dict):
        logger.error("F407 configure_system_params: params empty or not dict")
        return False

    unknown_keys = [k for k in params if k not in SYSTEM_PARAM_FIELD_MAP]
    if unknown_keys:
        logger.warning(f"F407 configure_system_params: unknown keys {unknown_keys}, will be ignored")

    results: dict[str, Any] = {"params": params}
    launch = await plugin.execute("launch", url=ippbx_url)
    page_id = launch["page_id"]
    await plugin.execute(
        "login",
        page_id=page_id,
        url=f"{ippbx_url}/pbx/views/login",
        username=ippbx_user,
        password=ippbx_password,
    )

    try:
        await plugin.execute(
            "navigate", page_id=page_id, url=f"{ippbx_url}{SYSTEM_PARAMS_PATH}"
        )
        # 逐项填写
        filled = []
        for key, value in params.items():
            selector = SYSTEM_PARAM_FIELD_MAP.get(key)
            if not selector:
                continue
            try:
                await plugin.execute(
                    "fill",
                    page_id=page_id,
                    selector=selector,
                    value=str(value),
                )
                filled.append(key)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"F407 fill {key} failed: {e}")
        results["filled"] = filled

        # 应用 + 一键应用
        await plugin.execute("click", page_id=page_id, selector=APPLY_SELECTOR)
        await asyncio.sleep(apply_wait)
        await plugin.execute("navigate", page_id=page_id, url=f"{ippbx_url}/pbx/views/index")
        await _one_click_apply(plugin, page_id)
        await asyncio.sleep(apply_wait)
        results["applied"] = True
    except Exception as e:  # noqa: BLE001
        logger.error(f"F407 configure_system_params failed: {e}", exc_info=True)
        return False
    finally:
        try:
            await plugin.execute("close", page_id=page_id)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"F407 close page failed: {e}")

    logger.info(f"F407 system params configured: {results}")
    return True


async def _select_number(plugin: Any, page_id: str, number: str) -> None:
    await plugin.execute("fill", page_id=page_id, selector=NUMBER_SEARCH_INPUT_SELECTOR, value=number)
    await plugin.execute("click", page_id=page_id, selector=NUMBER_SEARCH_BUTTON_SELECTOR)
    # 查询通过异步接口加载业务开关；给页面对象一个短暂但有上界的稳定窗口。
    # 本地网管 AJAX 通常 <100ms，0.3s 兼顾并发抖动（原 1s 固定等待）。
    await asyncio.sleep(0.3)


async def _dismiss_dialogs(plugin: Any, page_id: str) -> None:
    for _ in range(5):
        result = await plugin.execute(
            "evaluate",
            page_id=page_id,
            expression="document.querySelectorAll('.layui-layer').length",
        )
        if not result.get("result"):
            return
        await plugin.execute(
            "evaluate",
            page_id=page_id,
            expression="document.querySelectorAll('.layui-layer-btn0').forEach(b => b.click())",
        )
        await asyncio.sleep(0.5)


def _notify_all_expression() -> str:
    return (
        "fetch('/pbx/notify/csu/notifyAll', {method:'POST'})"
        ".then(async r => ({status:r.status, body:await r.text()}))"
    )


async def _notify_all_api(plugin: Any, page_id: str) -> None:
    result = await plugin.execute(
        "evaluate",
        page_id=page_id,
        expression=_notify_all_expression(),
    )
    body = json.loads(result["result"]["body"])
    if result["result"].get("status") != 200 or body.get("code") != 200:
        raise RuntimeError(f"one-click apply failed: status={result['result'].get('status')}")


async def _notify_all_page(page: Any) -> None:
    result = await page.evaluate(_notify_all_expression())
    body = json.loads(result.get("body") or "{}")
    if result.get("status") != 200 or body.get("code") != 200:
        raise RuntimeError(f"one-click apply failed: status={result.get('status')}")


def _configure_number_business_expression(
    number: str,
    *,
    grant: list[str],
    add: list[str],
    remove: list[str],
    targets: dict[str, str] | None = None,
) -> str:
    targets = targets or {}
    return f"""(async () => {{
      const permitted = [...new Set([
        ...Array.from(document.querySelectorAll("input[name='onn']")).map(e => e.id),
        ...{json.dumps(grant)}
      ])].filter(id => !{json.dumps(remove)}.includes(id));
      const enabled = [...new Set([
        ...Array.from(document.querySelectorAll("input[name='on']:checked")).map(e => e.id),
        ...{json.dumps(add)}
      ])].filter(id => !{json.dumps(remove)}.includes(id));
      const values = {{
        unconditionalForwardTurn: document.getElementById('unconditionalForwardTurn')?.value || '',
        noResponseForward: document.getElementById('noResponseForward')?.value || '',
        turnBeforeYouAreBusy: document.getElementById('turnBeforeYouAreBusy')?.value || '',
        hotLineService: document.getElementById('hotLineService')?.value || ''
      }};
      Object.assign(values, {json.dumps(targets)});
      const payload = {{
        number: {json.dumps(number)},
        business: enabled.join(','),
        businessList: permitted.join(',') + (permitted.length ? ',' : ''),
        ...values
      }};
      const response = await fetch('/pbx/ServiceManage/setOneNumberConfig', {{
        method: 'POST',
        headers: {{'Content-Type': 'application/json'}},
        body: JSON.stringify(payload)
      }});
      return {{status: response.status, body: await response.text()}};
    }})()"""


async def _configure_number_business_api(
    plugin: Any,
    page_id: str,
    number: str,
    *,
    grant: list[str],
    add: list[str],
    remove: list[str],
    targets: dict[str, str] | None = None,
) -> None:
    expression = _configure_number_business_expression(
        number, grant=grant, add=add, remove=remove, targets=targets
    )
    result = await plugin.execute("evaluate", page_id=page_id, expression=expression)
    body = json.loads(result["result"]["body"])
    if result["result"].get("status") != 200 or body.get("code") != 200:
        raise RuntimeError(f"number business save failed: status={result['result'].get('status')}")


def _configure_number_business_batch_expression(configs: list[dict]) -> str:
    """批量版号码业务配置：一次 evaluate 内 Promise.all 并发提交多号码。"""
    return f"""(async () => {{
      const configs = {json.dumps(configs, ensure_ascii=False)};
      const onnIds = Array.from(document.querySelectorAll("input[name='onn']")).map(e => e.id);
      const checkedIds = Array.from(document.querySelectorAll("input[name='on']:checked")).map(e => e.id);
      const domValues = {{
        unconditionalForwardTurn: document.getElementById('unconditionalForwardTurn')?.value || '',
        noResponseForward: document.getElementById('noResponseForward')?.value || '',
        turnBeforeYouAreBusy: document.getElementById('turnBeforeYouAreBusy')?.value || '',
        hotLineService: document.getElementById('hotLineService')?.value || ''
      }};
      const results = await Promise.all(configs.map(async (cfg) => {{
        const grant = cfg.grant || [];
        const add = cfg.add || [];
        const remove = cfg.remove || [];
        const permitted = [...new Set([...onnIds, ...grant])].filter(id => !remove.includes(id));
        const enabled = [...new Set([...checkedIds, ...add])].filter(id => !remove.includes(id));
        const values = Object.assign({{}}, domValues, cfg.targets || {{}});
        const payload = {{
          number: cfg.number,
          business: enabled.join(','),
          businessList: permitted.join(',') + (permitted.length ? ',' : ''),
          ...values
        }};
        const response = await fetch('/pbx/ServiceManage/setOneNumberConfig', {{
          method: 'POST',
          headers: {{'Content-Type': 'application/json'}},
          body: JSON.stringify(payload)
        }});
        const text = await response.text();
        return {{number: cfg.number, status: response.status, body: text}};
      }}));
      return {{status: 200, body: JSON.stringify({{results}})}};
    }})()"""


async def configure_number_business_batch_page(
    page: Any, configs: list[dict]
) -> list[dict]:
    """批量提交号码业务配置并校验每项返回 code=200。"""
    if not configs:
        return []
    expression = _configure_number_business_batch_expression(configs)
    result = await page.evaluate(expression)
    body = json.loads((result or {}).get("body") or "{}")
    results = body.get("results") or []
    failures = []
    for item in results:
        try:
            parsed = json.loads(item.get("body") or "{}")
        except Exception:  # noqa: BLE001
            parsed = {}
        if item.get("status") != 200 or parsed.get("code") != 200:
            failures.append(
                f"{item.get('number')}:status={item.get('status')},code={parsed.get('code')}"
            )
    if failures:
        raise RuntimeError("number business batch save failed: " + "; ".join(failures))
    return results


async def _configure_number_business_page(
    page: Any,
    number: str,
    *,
    grant: list[str],
    add: list[str],
    remove: list[str],
    targets: dict[str, str] | None = None,
) -> None:
    expression = _configure_number_business_expression(
        number, grant=grant, add=add, remove=remove, targets=targets
    )
    result = await page.evaluate(expression)
    body = json.loads((result or {}).get("body") or "{}")
    if (result or {}).get("status") != 200 or body.get("code") != 200:
        raise RuntimeError(f"number business save failed: status={(result or {}).get('status')}")


async def _one_click_apply(plugin: Any, page_id: str) -> None:
    await _dismiss_dialogs(plugin, page_id)
    await plugin.execute(
        "hover", page_id=page_id, selector="#Hui-userbar .dropDown_hover > a.dropDown_A"
    )
    await plugin.execute(
        "evaluate",
        page_id=page_id,
        expression="document.getElementById('li_notifyAll').click()",
    )
    await _dismiss_dialogs(plugin, page_id)


async def _start_number_session(
    plugin: Any, ippbx_url: str, ippbx_user: str | None, ippbx_password: str | None,
    *, session: dict | None = None,
) -> tuple[str, dict]:
    """解析网管凭据，打开页面并登录，返回 (page_id, login 结果)。

    ``session``（共享 rig/FWD 车道）非空且已有 page_id 时复用常驻 page（不重复
    launch+login）；首次仍 launch+login 并写回 session。默认 None 保持旧行为。
    """
    username = setting_or(ippbx_user, "device_web_user")
    password = setting_or(ippbx_password, "device_web_password")
    if session is not None:
        cached_page = session.get("page_id")
        if cached_page:
            login = session.get("login") or {
                "page_id": cached_page,
                "status": "reused_logged_in",
            }
            logger.debug("reuse number session page=%s", cached_page)
            return cached_page, login
    launch = await plugin.execute("launch", url=ippbx_url)
    page_id = launch["page_id"]
    try:
        login = await plugin.execute(
            "login",
            page_id=page_id,
            url=f"{ippbx_url}/pbx/views/login",
            username=username,
            password=password,
        )
    except Exception:
        # 登录失败不留半开页面（常驻会话下次仍从全新 page 开始）。
        if session is not None:
            session["page_id"] = None
            session["login"] = None
        await _close_number_page(plugin, page_id)
        raise
    if session is not None:
        session["page_id"] = page_id
        session["login"] = login
    return page_id, login


async def _close_number_page(plugin: Any, page_id: str) -> None:
    try:
        await plugin.execute("close", page_id=page_id)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"close page failed: {e}")


async def _change_number_business(
    plugin: Any,
    *,
    number: str,
    ippbx_url: str,
    ippbx_user: str | None,
    ippbx_password: str | None,
    apply_wait: float,
    grant: list[str],
    add: list[str],
    remove: list[str],
    state: str,
    targets: dict[str, str] | None = None,
    device_db: Any | None = None,
    forward_type: str | None = None,
    include_login: bool = False,
    extra: dict[str, Any] | None = None,
    keep_page: bool = False,
    session: dict | None = None,
    notify: bool = True,
) -> dict:
    """号码业务开通/取消的公共流程：登录 → 选号 → 提交业务 → 一键应用 → 关页。

    ``keep_page=True``（共享 rig FWD 车道）保留复用浏览器页面/登录会话，
    不每次关闭 page；``session`` 保存 page_id/login 供同车道后续 open/close 复用。
    """
    results: dict[str, Any] = {"number": number, **(extra or {})}
    timing: dict[str, float] = {}
    mark = time.monotonic()

    def _lap(name: str) -> None:
        nonlocal mark
        now = time.monotonic()
        timing[name] = round(now - mark, 3)
        mark = now

    page_id, login = await _start_number_session(
        plugin, ippbx_url, ippbx_user, ippbx_password, session=session
    )
    _lap("session")
    if include_login:
        results["login"] = login
    try:
        # 共享/常驻 page 已停在号码业务页时无需重复 goto（每次导航 networkidle
        # 约 1–4s）；仅首次从登录首页导航一次，后续 open/close 复用当前页面。
        current_path = ""
        try:
            loc = await plugin.execute(
                "evaluate", page_id=page_id, expression="window.location.pathname"
            )
            current_path = str(loc.get("result") or "") if isinstance(loc, dict) else ""
        except Exception:  # noqa: BLE001
            current_path = ""
        if current_path.rstrip("/") != SERVICE_MANAGE_PATH.rstrip("/"):
            await plugin.execute("navigate", page_id=page_id, url=f"{ippbx_url}{SERVICE_MANAGE_PATH}")
        _lap("navigate")
        await _select_number(plugin, page_id, number)
        _lap("select_number")
        await _configure_number_business_api(
            plugin, page_id, number, grant=grant, add=add, remove=remove, targets=targets
        )
        _lap("configure")
        # notifyAll 与保存同源，直接在当前页 fetch，避免为调一次接口再导航回首页
        # （省掉一次 ~2s networkidle 导航且不改变设备侧重载语义）。
        if notify:
            await _notify_all_api(plugin, page_id)
        _lap("notify_all")
        if device_db is not None:
            await device_db.disable_forward(number, forward_type)
            results["database_cleanup"] = "deleted"
        _lap("db_cleanup")
        if notify:
            await asyncio.sleep(apply_wait)
        _lap("apply_wait")
        results["service_manage"] = state
        results["one_click_apply"] = state if notify else "deferred"
        logger.info("forward business number=%s state=%s notify=%s timing=%s", number, state, notify, timing)
    finally:
        if not keep_page:
            await _close_number_page(plugin, page_id)
    return results


async def open_forward_via_web(
    plugin: Any,
    number: str,
    forward_type: str,
    target: str,
    ippbx_url: str = "http://198.51.100.1",
    ippbx_user: str | None = None,
    ippbx_password: str | None = None,
    apply_wait: float = 2.0,
    keep_page: bool = False,
    session: dict | None = None,
) -> dict:
    """
    在网管为 number 开通 forward_type 前转，转移号码为 target。

    Args:
        plugin: WebPagePlugin 实例
        number: 被开通前转的号码（如 FXS 话机 B = 661020）
        forward_type: "unconditional" / "no_answer" / "busy"
        target: 转移目标号码（C 或 D）
        ippbx_url / ippbx_user / ippbx_password: 网管登录信息
        apply_wait: 每次"应用"后等待配置生效的秒数

    Returns:
        dict: 各步骤结果汇总
    """
    if forward_type not in FORWARD_TYPE_TO_BUSINESS_ID:
        raise ValueError(f"Unknown forward_type: {forward_type}")
    if not str(target).isdigit():
        raise ValueError("forward target must be a numeric phone number")

    switch_id = FORWARD_TYPE_TO_SWITCH_ID[forward_type]
    return await _change_number_business(
        plugin,
        number=number,
        ippbx_url=ippbx_url,
        ippbx_user=ippbx_user,
        ippbx_password=ippbx_password,
        apply_wait=apply_wait,
        grant=[switch_id],
        add=[switch_id],
        remove=[],
        targets={FORWARD_TYPE_TO_TARGET_INPUT_ID[forward_type]: str(target)},
        state="applied",
        include_login=True,
        extra={"forward_type": forward_type, "target": target},
        keep_page=keep_page,
        session=session,
    )


async def close_forward_via_web(
    plugin: Any,
    number: str,
    forward_type: str,
    ippbx_url: str = "http://198.51.100.1",
    ippbx_user: str | None = None,
    ippbx_password: str | None = None,
    apply_wait: float = 2.0,
    device_db: Any | None = None,
    keep_page: bool = False,
    session: dict | None = None,
    notify: bool = True,
) -> dict:
    """
    在网管取消 number 的 forward_type 前转（取消勾选业务权限并应用）。

    用于测试清理，避免用例间相互干扰。
    """
    if forward_type not in FORWARD_TYPE_TO_BUSINESS_ID:
        raise ValueError(f"Unknown forward_type: {forward_type}")

    return await _change_number_business(
        plugin,
        number=number,
        ippbx_url=ippbx_url,
        ippbx_user=ippbx_user,
        ippbx_password=ippbx_password,
        apply_wait=apply_wait,
        grant=[],
        add=[],
        remove=[FORWARD_TYPE_TO_SWITCH_ID[forward_type]],
        state="revoked",
        device_db=device_db,
        forward_type=forward_type,
        extra={"forward_type": forward_type},
        keep_page=keep_page,
        session=session,
        notify=notify,
    )


async def open_forward_via_api_page(
    page: Any,
    number: str,
    forward_type: str,
    target: str,
    *,
    apply_wait: float = 2.0,
    notify: bool = True,
) -> dict:
    """直接在当前已登录网管 page 上调用 JSON API 开通前转（不导航/不操作 DOM）。"""
    if forward_type not in FORWARD_TYPE_TO_BUSINESS_ID:
        raise ValueError(f"Unknown forward_type: {forward_type}")
    if not str(target).isdigit():
        raise ValueError("forward target must be a numeric phone number")
    switch_id = FORWARD_TYPE_TO_SWITCH_ID[forward_type]
    await _configure_number_business_page(
        page,
        number,
        grant=[switch_id],
        add=[switch_id],
        remove=[],
        targets={FORWARD_TYPE_TO_TARGET_INPUT_ID[forward_type]: str(target)},
    )
    if notify:
        await _notify_all_page(page)
        await asyncio.sleep(apply_wait)
    return {
        "number": number,
        "forward_type": forward_type,
        "target": target,
        "status": "applied" if notify else "deferred",
        "api": "page-evaluate",
    }


async def close_forward_via_api_page(
    page: Any,
    number: str,
    forward_type: str,
    *,
    notify: bool = False,
    apply_wait: float = 0.3,
) -> dict:
    """直接在当前已登录网管 page 上撤销前转（默认不 notifyAll，由后续 open/批次末统一重载）。"""
    if forward_type not in FORWARD_TYPE_TO_BUSINESS_ID:
        raise ValueError(f"Unknown forward_type: {forward_type}")
    switch_id = FORWARD_TYPE_TO_SWITCH_ID[forward_type]
    await _configure_number_business_page(
        page,
        number,
        grant=[],
        add=[],
        remove=[switch_id],
        targets={},
    )
    if notify:
        await _notify_all_page(page)
        await asyncio.sleep(apply_wait)
    return {
        "number": number,
        "forward_type": forward_type,
        "status": "revoked" if notify else "revoked_deferred",
        "api": "page-evaluate",
    }


# ---- F220 禁止呼出（通过网管配置启用/禁用） ----

async def open_call_bar_via_web(
    plugin: Any,
    number: str,
    ippbx_url: str = "http://198.51.100.1",
    ippbx_user: str | None = None,
    ippbx_password: str | None = None,
    apply_wait: float = 2.0,
) -> dict:
    """F220 在网管为 number 启用"禁止呼出"业务。"""
    return await _change_number_business(
        plugin,
        number=number,
        ippbx_url=ippbx_url,
        ippbx_user=ippbx_user,
        ippbx_password=ippbx_password,
        apply_wait=apply_wait,
        grant=[CALL_BAR_SWITCH_ID],
        add=[CALL_BAR_SWITCH_ID],
        remove=[],
        state="applied",
        include_login=True,
        extra={"forward_type": "call_bar"},
    )


async def close_call_bar_via_web(
    plugin: Any,
    number: str,
    ippbx_url: str = "http://198.51.100.1",
    ippbx_user: str | None = None,
    ippbx_password: str | None = None,
    apply_wait: float = 2.0,
) -> dict:
    """F220 在网管为 number 取消"禁止呼出"业务（测试清理）。"""
    return await _change_number_business(
        plugin,
        number=number,
        ippbx_url=ippbx_url,
        ippbx_user=ippbx_user,
        ippbx_password=ippbx_password,
        apply_wait=apply_wait,
        grant=[],
        add=[],
        remove=[CALL_BAR_SWITCH_ID],
        state="revoked",
        extra={"forward_type": "call_bar"},
    )
