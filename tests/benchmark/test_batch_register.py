"""
N014 批量注册性能基准测试

测量 SipUaRegistry 批量注册 N 个 UA 的性能。
使用 @pytest.mark.benchmark 标记，可通过 pytest-benchmark 生成性能报告。
"""

import asyncio
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from tests.benchmark.conftest import BATCH_REGISTER_COUNT


@pytest.mark.benchmark
def test_batch_register_serial(benchmark, mock_sip_account_register):
    """基准测试：串行批量注册 UA（mock 注册延迟）。"""
    from app.protocol.sip.sip_account import SipAccount
    from app.protocol.sip.sip_ua_registry import AccountConfig

    async def _register_batch():
        endpoint = MagicMock(mock_mode=True)
        accounts = []
        for i in range(BATCH_REGISTER_COUNT):
            cfg = AccountConfig(
                ua_id=f"bench-{i}",
                username=f"633{i:04d}",
                password="test123",
                registrar="127.0.0.1",
            )
            account = SipAccount(cfg.ua_id, cfg, endpoint)
            accounts.append(account)
            await account.register()
        return len(accounts)

    result = benchmark.pedantic(lambda: asyncio.run(_register_batch()), iterations=1, rounds=3)
    assert result == BATCH_REGISTER_COUNT


@pytest.mark.benchmark
def test_batch_register_concurrent(benchmark, mock_sip_account_register):
    """基准测试：并发批量注册 UA（mock 注册延迟）。"""
    from app.protocol.sip.sip_account import SipAccount
    from app.protocol.sip.sip_ua_registry import AccountConfig

    async def _register_concurrent():
        endpoint = MagicMock(mock_mode=True)

        async def _register_one(i):
            cfg = AccountConfig(
                ua_id=f"bench-c-{i}",
                username=f"634{i:04d}",
                password="test123",
                registrar="127.0.0.1",
            )
            account = SipAccount(cfg.ua_id, cfg, endpoint)
            await account.register()
            return account

        accounts = await asyncio.gather(
            *[_register_one(i) for i in range(BATCH_REGISTER_COUNT)]
        )
        return len(accounts)

    result = benchmark.pedantic(lambda: asyncio.run(_register_concurrent()), iterations=1, rounds=3)
    assert result == BATCH_REGISTER_COUNT
