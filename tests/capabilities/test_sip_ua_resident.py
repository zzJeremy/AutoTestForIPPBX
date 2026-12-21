"""SIP UA 常驻池回归测试（Plan §3.3 / §11.2 行 5）。

覆盖：空闲+registered 入池复用、挂机失败销毁重建、残留活动呼叫超时销毁、
复用分支活动呼叫检查、信令事件清理与跨用例隔离、池上限与空闲 TTL 淘汰、
批次末 teardown 销毁整池、SipManager 重启后重建、开关 False 回退旧行为、
UDP 探针终端不入池。
"""

import asyncio
import logging
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import app.capabilities.sip_terminal_plugin as sip_terminal_plugin
from app.capabilities.sip_terminal_plugin import SipTerminalPlugin


class _FakeNumberDb:
    async def get_number_type(self, number):
        return {"number": str(number), "exists": True, "fxs": False, "fxs_port": None}

    async def get_fxs_credentials(self, extension):
        return None

    async def close(self):
        return None


class _FakeSipClient:
    """有状态 SipManager 替身：模拟已存在 UA、活动呼叫、信令事件与重启。"""

    _next_call = 0

    def __init__(self):
        self.uas: dict[str, dict] = {}
        self.events: dict[str, list[dict]] = {}
        self.created: list[str] = []
        self.create_attempts: list[str] = []
        self.destroyed: list[str] = []
        self.hangups: list[tuple[str, str | None]] = []
        self.cleared: list[str] = []
        self.status_sequence: dict[str, list[dict]] = {}
        self.hangup_error: Exception | None = None
        self.disconnect = AsyncMock(return_value=None)

    def seed_ua(self, ua_id: str, *, registered: bool = True, call_id=None, **extra):
        self.uas[ua_id] = {
            "ua_id": ua_id,
            "registered": registered,
            "call_id": call_id,
            **extra,
        }
        self.events.setdefault(ua_id, [])

    async def create_terminal(self, extension, password, registrar, **kwargs):
        self.create_attempts.append(extension)
        if extension in self.uas:
            raise RuntimeError(f"UA {extension} already exists")
        self.seed_ua(extension, registered=True, call_id=None)
        self.created.append(extension)
        return extension

    async def get_status(self, ua_id):
        sequence = self.status_sequence.get(ua_id)
        if sequence:
            if len(sequence) > 1:
                return dict(sequence.pop(0))
            return dict(sequence[0])
        ua = self.uas.get(ua_id)
        if ua is None:
            raise RuntimeError(f"UA {ua_id} not found")
        status = {k: v for k, v in ua.items() if k not in ("registered", "call_id")}
        status.update(
            {
                "ua_id": ua_id,
                "registered": bool(ua.get("registered")),
                "call_id": ua.get("call_id"),
            }
        )
        return status

    async def make_call(self, from_ua, to_uri):
        ua = self.uas.get(from_ua)
        if ua is None:
            raise RuntimeError(f"UA {from_ua} not found")
        type(self)._next_call += 1
        call_id = f"call-{type(self)._next_call}"
        ua["call_id"] = call_id
        self.events.setdefault(from_ua, []).append(
            {"state": "confirmed", "call_id": call_id}
        )
        return call_id

    async def hangup(self, ua_id, call_id=None):
        self.hangups.append((ua_id, call_id))
        if self.hangup_error is not None:
            raise self.hangup_error
        if ua_id in self.uas:
            self.uas[ua_id]["call_id"] = None

    async def destroy_terminal(self, ua_id):
        self.destroyed.append(ua_id)
        self.uas.pop(ua_id, None)
        self.events.pop(ua_id, None)

    async def clear_signal_events(self, ua_id):
        self.cleared.append(ua_id)
        count = len(self.events.get(ua_id, []))
        self.events[ua_id] = []
        return {"ua_id": ua_id, "cleared": count}

    async def get_signal_events(self, ua_id):
        return {"events": list(self.events.get(ua_id, [])), "dtmf_digits": []}

    async def _send(self, request):
        method = request.get("method")
        params = request.get("params") or {}
        if method == "hangup_call":
            ua_id = params.get("ua_id")
            self.hangups.append((ua_id, params.get("call_id")))
            if self.hangup_error is not None:
                raise self.hangup_error
            if ua_id in self.uas:
                self.uas[ua_id]["call_id"] = None
            return {"ua_id": ua_id, "status": "hung_up", "signal_events": []}
        return {}


def _make_plugin():
    plugin = SipTerminalPlugin()
    plugin._device_db = _FakeNumberDb()
    client = _FakeSipClient()
    plugin._client = client
    plugin._udp_client = None
    plugin._resolve_sip_credentials = AsyncMock(
        side_effect=lambda extension, password, *args, **kwargs: (
            str(extension),
            str(password),
        )
    )
    plugin._wait_for_call_progress = AsyncMock()
    return plugin, client


async def _register(plugin, extension, registrar="198.51.100.49"):
    return await plugin.execute(
        "register",
        extension=extension,
        password="pass",
        registrar=registrar,
    )


def test_pool_constants_defaults():
    assert sip_terminal_plugin.UA_POOL_MAX_SIZE == 64
    assert sip_terminal_plugin.UA_POOL_IDLE_TTL_SECONDS == 1800
    assert sip_terminal_plugin.UA_IDLE_POLL_INTERVAL == 0.1
    assert sip_terminal_plugin.UA_IDLE_TIMEOUT_SECONDS == 5.0


@pytest.mark.asyncio
async def test_idle_registered_ua_returns_to_pool_and_is_reused():
    plugin, client = _make_plugin()
    plugin.begin_case()
    result = await _register(plugin, "1001")
    assert result["status"] == "registered"

    call = await plugin.execute(
        "call", from_ua="1001", to_uri="sip:1002@198.51.100.49"
    )
    assert client.uas["1001"]["call_id"] == call["call_id"]
    await plugin.execute("hangup", ua_id="1001")
    assert client.uas["1001"]["call_id"] is None

    await plugin.teardown_case()

    assert plugin._case_resources.get() is None
    assert plugin._terminals == {}
    assert plugin._terminal_owners == {}
    assert set(plugin._resident_pool) == {"1001"}
    assert client.destroyed == []
    assert client.cleared == ["1001"]

    plugin.begin_case()
    result2 = await _register(plugin, "1001")
    assert result2["status"] == "registered"
    assert client.destroyed == []
    assert client.created == ["1001"]
    assert client.create_attempts == ["1001", "1001"]  # 第二次 already exists 后复用
    assert plugin._resident_pool == {}
    assert "1001" in plugin._terminals
    await plugin.teardown_case()


@pytest.mark.asyncio
async def test_teardown_hangup_failure_destroys_ua_and_next_case_recreates(caplog):
    plugin, client = _make_plugin()
    plugin.begin_case()
    await _register(plugin, "1001")
    await plugin.execute(
        "call", from_ua="1001", to_uri="sip:1002@198.51.100.49"
    )
    client.hangup_error = RuntimeError("hangup failed")

    with caplog.at_level(logging.WARNING):
        await plugin.teardown_case()

    assert plugin._case_resources.get() is None
    assert client.destroyed == ["1001"]
    assert plugin._resident_pool == {}
    assert plugin._terminals == {}
    assert plugin._terminal_owners == {}
    assert any(
        record.levelno == logging.WARNING
        and "hangup call" in record.getMessage()
        for record in caplog.records
    )

    plugin.begin_case()
    client.hangup_error = None
    result = await _register(plugin, "1001")
    assert result["status"] == "registered"
    assert client.destroyed == ["1001"]
    assert client.created == ["1001", "1001"]
    await plugin.teardown_case()


@pytest.mark.asyncio
async def test_residual_active_call_times_out_and_destroys(monkeypatch, caplog):
    monkeypatch.setattr(sip_terminal_plugin, "UA_IDLE_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(sip_terminal_plugin, "UA_IDLE_POLL_INTERVAL", 0.01)
    plugin, client = _make_plugin()
    plugin.begin_case()
    await _register(plugin, "1001")
    client.uas["1001"]["call_id"] = "residual-call"

    with caplog.at_level(logging.WARNING):
        await plugin.teardown_case()

    assert client.destroyed == ["1001"]
    assert client.cleared == []
    assert plugin._resident_pool == {}
    assert plugin._terminals == {}
    assert plugin._case_resources.get() is None
    assert any(
        "did not confirm idle+registered" in record.getMessage()
        for record in caplog.records
    )


@pytest.mark.asyncio
async def test_teardown_polls_until_idle_and_registered(monkeypatch):
    monkeypatch.setattr(sip_terminal_plugin, "UA_IDLE_TIMEOUT_SECONDS", 0.5)
    monkeypatch.setattr(sip_terminal_plugin, "UA_IDLE_POLL_INTERVAL", 0.01)
    plugin, client = _make_plugin()
    plugin.begin_case()
    await _register(plugin, "1001")
    client.status_sequence["1001"] = [
        {"ua_id": "1001", "registered": True, "call_id": "still-active"},
        {"ua_id": "1001", "registered": False, "call_id": None},
        {"ua_id": "1001", "registered": True, "call_id": None},
    ]

    await plugin.teardown_case()

    assert set(plugin._resident_pool) == {"1001"}
    assert client.destroyed == []
    assert client.cleared == ["1001"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "active_fields",
    [
        {"call_id": "call-active"},
        {"call_id": None, "calls": [{"call_id": "call-from-calls"}]},
    ],
)
async def test_register_recreates_registered_ua_with_active_call(active_fields):
    plugin, client = _make_plugin()
    client.seed_ua("1001", registered=True, **active_fields)
    plugin.begin_case()

    result = await _register(plugin, "1001")

    assert result["status"] == "registered"
    assert client.destroyed == ["1001"]
    assert client.created == ["1001"]
    assert client.create_attempts == ["1001", "1001"]
    assert "1001" not in plugin._resident_pool
    assert "1001" in plugin._terminals
    await plugin.teardown_case()


@pytest.mark.asyncio
async def test_signal_events_cleared_on_pool_return_and_cases_isolated():
    plugin, client = _make_plugin()
    plugin.begin_case()
    await _register(plugin, "1001")
    await _register(plugin, "489994")  # 内部共享固定号码 UA
    await plugin.execute(
        "call", from_ua="1001", to_uri="sip:1002@198.51.100.49"
    )
    assert len((await client.get_signal_events("1001"))["events"]) == 1
    await plugin.execute("hangup", ua_id="1001")
    client.events["489994"].append({"state": "incoming", "case": 1})

    await plugin.teardown_case()

    assert set(plugin._resident_pool) == {"1001", "489994"}
    assert set(client.cleared) == {"1001", "489994"}
    assert (await client.get_signal_events("1001"))["events"] == []
    assert (await client.get_signal_events("489994"))["events"] == []

    plugin.begin_case()
    await _register(plugin, "1001")
    before = await plugin.execute("get_signal_events", ua_id="1001")
    assert before["signal_events"] == []

    await plugin.execute(
        "call", from_ua="1001", to_uri="sip:1002@198.51.100.49"
    )
    after = await plugin.execute("get_signal_events", ua_id="1001")
    assert len(after["signal_events"]) == 1
    assert after["signal_events"][0].get("case") is None
    await plugin.teardown_case()


@pytest.mark.asyncio
async def test_pool_max_size_evicts_oldest_ua(monkeypatch):
    monkeypatch.setattr(sip_terminal_plugin, "UA_POOL_MAX_SIZE", 2)
    plugin, client = _make_plugin()

    for extension in ("1001", "1002", "1003"):
        plugin.begin_case()
        await _register(plugin, extension)
        await plugin.teardown_case()

    assert set(plugin._resident_pool) == {"1002", "1003"}
    assert client.destroyed == ["1001"]
    assert client.cleared == ["1001", "1002", "1003"]


@pytest.mark.asyncio
async def test_pool_idle_ttl_evicts_expired_ua(monkeypatch):
    monkeypatch.setattr(sip_terminal_plugin, "UA_POOL_IDLE_TTL_SECONDS", 0.02)
    plugin, client = _make_plugin()
    plugin.begin_case()
    await _register(plugin, "1001")
    await plugin.teardown_case()
    assert set(plugin._resident_pool) == {"1001"}

    await asyncio.sleep(0.06)
    plugin.begin_case()
    await _register(plugin, "1002")

    assert "1001" not in plugin._resident_pool
    assert client.destroyed == ["1001"]
    await plugin.teardown_case()
    assert set(plugin._resident_pool) == {"1002"}


@pytest.mark.asyncio
async def test_pool_ttl_eviction_direct_with_aged_entry():
    plugin, client = _make_plugin()
    plugin.begin_case()
    await _register(plugin, "1001")
    await plugin.teardown_case()
    assert set(plugin._resident_pool) == {"1001"}

    plugin._resident_pool["1001"].last_used_at = (
        time.monotonic() - sip_terminal_plugin.UA_POOL_IDLE_TTL_SECONDS - 1
    )
    evicted = await plugin._evict_resident_pool()

    assert evicted == ["1001"]
    assert plugin._resident_pool == {}
    assert client.destroyed == ["1001"]


@pytest.mark.asyncio
async def test_plugin_teardown_destroys_whole_resident_pool():
    plugin, client = _make_plugin()
    for extension in ("1001", "1002"):
        plugin.begin_case()
        await _register(plugin, extension)
        await plugin.teardown_case()
    assert set(plugin._resident_pool) == {"1001", "1002"}
    client.destroyed.clear()

    await plugin.teardown()

    assert set(client.destroyed) == {"1001", "1002"}
    assert plugin._resident_pool == {}
    assert plugin._terminals == {}
    assert plugin._terminal_owners == {}
    assert plugin._client is None
    client.disconnect.assert_awaited_once()


@pytest.mark.asyncio
async def test_sip_manager_restart_recreates_unregistered_pooled_ua():
    plugin, client = _make_plugin()
    plugin.begin_case()
    await _register(plugin, "1001")
    await plugin.teardown_case()
    assert set(plugin._resident_pool) == {"1001"}

    # SipManager 重启后 UA 条目仍在但注册态丢失
    client.uas["1001"]["registered"] = False
    plugin.begin_case()
    result = await _register(plugin, "1001")

    assert result["status"] == "registered"
    assert client.destroyed == ["1001"]
    assert client.created == ["1001", "1001"]
    assert plugin._resident_pool == {}
    assert "1001" in plugin._terminals
    await plugin.teardown_case()


@pytest.mark.asyncio
async def test_sip_manager_restart_after_state_loss_reregisters_pooled_ua():
    plugin, client = _make_plugin()
    plugin.begin_case()
    await _register(plugin, "1001")
    await plugin.teardown_case()
    assert set(plugin._resident_pool) == {"1001"}

    # SipManager 进程重启后内存 UA 注册表被清空
    client.uas.clear()
    client.events.clear()
    plugin.begin_case()
    result = await _register(plugin, "1001")

    assert result["status"] == "registered"
    assert client.created == ["1001", "1001"]
    assert client.destroyed == []
    assert plugin._resident_pool == {}
    assert "1001" in plugin._terminals
    await plugin.teardown_case()


@pytest.mark.asyncio
async def test_switch_false_restores_legacy_per_case_destroy(monkeypatch):
    monkeypatch.setattr(
        "app.config.get_settings",
        lambda: SimpleNamespace(sip_ua_resident_pool=False),
    )
    plugin, client = _make_plugin()
    plugin.begin_case()
    await _register(plugin, "1001")

    await plugin.teardown_case()

    assert client.destroyed == ["1001"]
    assert client.cleared == []
    assert plugin._resident_pool == {}
    assert plugin._terminals == {}
    assert plugin._terminal_owners == {}
    assert plugin._case_resources.get() is None


@pytest.mark.asyncio
async def test_udp_probe_terminal_unregisters_and_does_not_enter_pool():
    plugin = SipTerminalPlugin()
    plugin._device_db = _FakeNumberDb()
    plugin._client = None
    plugin._udp_client = MagicMock()
    plugin._udp_client.register = AsyncMock(return_value=True)
    plugin._udp_client.unregister = AsyncMock(return_value=True)
    plugin._udp_client.hangup = AsyncMock(return_value=None)

    plugin.begin_case()
    await plugin._execute_udp(
        "register",
        extension="7634999",
        password="ExampleSipPass01",
        registrar="198.51.100.1:5060",
    )
    assert "7634999" in plugin._terminals

    await plugin.teardown_case()

    plugin._udp_client.unregister.assert_awaited_once()
    assert plugin._resident_pool == {}
    assert plugin._terminals == {}
    assert plugin._terminal_owners == {}
