"""SipAccount 注册轮询网格回归（0.05s 细轮询，总超时仍 10s）。"""

from types import SimpleNamespace

import pytest

from app.protocol.sip import sip_account as sip_account_module
from app.protocol.sip.sip_account import AccountConfig, AccountState, SipAccount

pytestmark = pytest.mark.unit


class _FakeRegConfig:
    registrarUri = ""
    timeoutSec = 0


class _FakeTransportConfig:
    boundAddress = ""
    publicAddress = ""


class _FakeMediaConfig:
    transportConfig = _FakeTransportConfig()


class _FakeSipConfig:
    def __init__(self):
        self.authCreds = []


class _FakeAccountConfig:
    def __init__(self):
        self.idUri = ""
        self.regConfig = _FakeRegConfig()
        self.mediaConfig = _FakeMediaConfig()
        self.sipConfig = _FakeSipConfig()


class _FakePjsuaAccount:
    def __init__(self):
        self.created = False

    def create(self, cfg):
        self.created = True


class _FakeEndpoint:
    mock_mode = False

    async def run_in_pjsip_thread(self, fn, *args, **kwargs):
        return fn(*args, **kwargs)


def _setup_account(monkeypatch):
    monkeypatch.setattr(sip_account_module, "_HAS_PJSUA2", True)
    monkeypatch.setattr(
        sip_account_module,
        "pjsua2",
        SimpleNamespace(
            AccountConfig=_FakeAccountConfig,
            AuthCredInfo=lambda *args, **kwargs: ("auth", args),
        ),
    )
    monkeypatch.setattr(
        sip_account_module, "_PjsipAccountProxy", lambda owner: _FakePjsuaAccount()
    )
    config = AccountConfig(
        ua_id="test-ua-poll",
        registrar="127.0.0.1:5060",
        username="633000",
        password="secret",
    )
    return SipAccount("test-ua-poll", config, _FakeEndpoint())


async def test_register_polls_every_005s_for_10s_total(monkeypatch):
    account = _setup_account(monkeypatch)
    delays = []

    async def fake_sleep(delay):
        delays.append(delay)

    monkeypatch.setattr(
        sip_account_module, "asyncio", SimpleNamespace(sleep=fake_sleep)
    )

    with pytest.raises(RuntimeError) as exc_info:
        await account.register()

    assert len(delays) == 200
    assert all(delay == 0.05 for delay in delays)
    assert sum(delays) == pytest.approx(10.0)
    assert "Account test-ua-poll registration timeout after 10.0s" in str(exc_info.value)
    assert account.state == AccountState.FAILED


async def test_register_returns_immediately_when_state_registered_during_dense_poll(monkeypatch):
    account = _setup_account(monkeypatch)
    delays = []

    async def fake_sleep(delay):
        delays.append(delay)
        if len(delays) == 3:
            account._state = AccountState.REGISTERED

    monkeypatch.setattr(
        sip_account_module, "asyncio", SimpleNamespace(sleep=fake_sleep)
    )

    await account.register()

    assert delays == [0.05, 0.05, 0.05]
    assert account.is_registered is True


async def test_register_failed_state_message_unchanged(monkeypatch):
    account = _setup_account(monkeypatch)
    delays = []

    async def fake_sleep(delay):
        delays.append(delay)
        if len(delays) == 2:
            account._state = AccountState.FAILED

    monkeypatch.setattr(
        sip_account_module, "asyncio", SimpleNamespace(sleep=fake_sleep)
    )

    with pytest.raises(RuntimeError) as exc_info:
        await account.register()

    assert delays == [0.05, 0.05]
    assert str(exc_info.value) == (
        "Registration failed: Account test-ua-poll registration failed"
    )
