# -*- coding: utf-8 -*-
"""用例执行前环境预检测试（纯逻辑/桩，不连真实设备）。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app.models.device import Device, DeviceStatus, DeviceType
from app.services import preflight_service as pf

pytestmark = pytest.mark.unit


def _case(**kwargs):
    defaults = dict(
        id=1, case_id="TC-X", case_name="测试", test_steps="",
        verify_points="", expected_result="", verify_method="",
        steps=None, parameters={},
    )
    defaults.update(kwargs)
    return SimpleNamespace(**defaults)


def _device():
    return Device(
        id=1, name="DUT", device_type=DeviceType.IPPBX,
        ip_address="127.0.0.1", status=DeviceStatus.ONLINE,
        web_url="http://127.0.0.1", web_user="u",
        ssh_user="root", db_user="root",
    )


class _Repo:
    def __init__(self, device, credentials=None):
        self.device = device
        self.credentials = credentials or {
            "web_password": "x", "ssh_password": "x", "db_password": "x",
        }

    async def get(self, _id):
        return self.device

    def decrypt_credentials(self, device, **kwargs):
        return dict(self.credentials)


def test_detect_codecs_from_case_spec_and_text():
    case = _case(
        steps={"format": "case-spec-v2", "compiled": {"steps": [
            {"action": "run_capacity_load", "params": {"codec": "g729"}},
        ]}},
    )
    assert "G.729" in pf.detect_codecs(case)
    text_case = _case(case_name="G.711A/G.729/AMR 并发")
    found = pf.detect_codecs(text_case)
    assert {"G.711A", "G.729", "AMR"} <= set(found)


def test_required_checks_web_ssh_db():
    case = _case(
        verify_method="Web网管,SSH命令,CDR话单",
        steps={"format": "flow-v1", "nodes": [
            {"type": "action", "action": "web_sub"},
            {"type": "action", "action": "ssh"},
        ]},
    )
    checks, codecs = pf.required_checks(case)
    assert {"device", "web", "ssh", "db"} <= checks
    assert codecs == []


def test_required_checks_capacity_codec():
    case = _case(steps={"format": "case-spec-v2", "compiled": {"steps": [
        {"action": "run_capacity_load", "params": {"codec": "g711a"}},
    ]}})
    checks, codecs = pf.required_checks(case)
    assert "codec" in checks and codecs == ["G.711A"]


async def test_codec_check_blocks_disabled(monkeypatch):
    async def rows(*_a, **_k):
        return [{"description": "G.729", "enable": 0}]

    monkeypatch.setattr(pf, "_load_codec_rows", rows)
    result = await pf._check_codecs(_device(), {"db_password": "x"}, ["G.729"])
    assert result["status"] == "failed"
    assert "G.729" in result["reason"]


async def test_codec_check_passes_enabled(monkeypatch):
    async def rows(*_a, **_k):
        return [{"description": "G.729", "enable": 1}, {"description": "G.711A", "enable": 1}]

    monkeypatch.setattr(pf, "_load_codec_rows", rows)
    result = await pf._check_codecs(_device(), {"db_password": "x"}, ["G.729", "G.711A"])
    assert result["status"] == "passed"


async def test_preflight_blocks_offline_device():
    device = _device()
    device.status = DeviceStatus.OFFLINE
    result = await pf.run_case_preflight(_case(), SimpleNamespace(device=_Repo(device)), {"device_id": 1}, use_cache=False)
    assert result.ok is False
    assert "状态" in result.message


async def test_preflight_passes_codec_case(monkeypatch):
    async def rows(*_a, **_k):
        return [{"description": "G.729", "enable": 1}]

    monkeypatch.setattr(pf, "_load_codec_rows", rows)
    case = _case(steps={"format": "case-spec-v2", "compiled": {"steps": [
        {"action": "run_capacity_load", "params": {"codec": "g729"}},
    ]}})
    result = await pf.run_case_preflight(case, SimpleNamespace(device=_Repo(_device())), {"device_id": 1}, use_cache=False)
    assert result.ok is True
    assert any(item["check"] == "codec" and item["status"] == "passed" for item in result.checks)


async def test_preflight_blocks_missing_web_credentials():
    case = _case(verify_method="Web网管")
    repo = SimpleNamespace(device=_Repo(_device(), {"web_password": None}))
    result = await pf.run_case_preflight(case, repo, {"device_id": 1}, use_cache=False)
    assert result.ok is False
    assert "Web" in result.message


async def test_preflight_caches_device_and_credentials_across_cases():
    pf.clear_cache()
    calls = {"get": 0, "decrypt": 0}

    class _CountingRepo(_Repo):
        async def get(self, _id):
            calls["get"] += 1
            return self.device

        def decrypt_credentials(self, device, **kwargs):
            calls["decrypt"] += 1
            return super().decrypt_credentials(device, **kwargs)

    repo = SimpleNamespace(device=_CountingRepo(_device()))
    cases = [_case(case_id=f"TC-{i}") for i in range(5)]
    try:
        results = [
            await pf.run_case_preflight(case, repo, {"device_id": 1}, use_cache=True)
            for case in cases
        ]
    finally:
        pf.clear_cache()

    assert all(item.ok for item in results)
    assert calls == {"get": 1, "decrypt": 1}


async def test_preflight_tcp_cache_is_target_specific():
    pf.clear_cache()
    checked: list[tuple[str, int]] = []

    async def fake_tcp(host, port, timeout=2.0):  # noqa: ARG001
        checked.append((host, port))
        return True, f"{host}:{port} 可达"

    original = pf._check_tcp
    pf._check_tcp = fake_tcp
    try:
        device = _device()
        repo = SimpleNamespace(device=_Repo(device))
        case = _case(verify_method="Web网管")
        await pf.run_case_preflight(case, repo, {"device_id": 1}, use_cache=True)
        # 同目标第二次命中缓存
        await pf.run_case_preflight(case, repo, {"device_id": 1}, use_cache=True)
        assert checked == [("127.0.0.1", 80)]

        # 另一台设备/目标地址不能复用旧目标的检查结果
        device2 = _device()
        device2.id = 2
        device2.web_url = "http://127.0.0.1:8080"
        repo2 = SimpleNamespace(device=_Repo(device2))
        await pf.run_case_preflight(case, repo2, {"device_id": 2}, use_cache=True)
        assert checked == [("127.0.0.1", 80), ("127.0.0.1", 8080)]
    finally:
        pf._check_tcp = original
        pf.clear_cache()


class _CountingRepo(_Repo):
    def __init__(self, device, calls, credentials=None):
        super().__init__(device, credentials)
        self.calls = calls

    async def get(self, _id):
        self.calls["get"] += 1
        return self.device

    def decrypt_credentials(self, device, **kwargs):
        self.calls["decrypt"] += 1
        return super().decrypt_credentials(device, **kwargs)


async def test_full_result_cache_hit_avoids_repo_and_tcp(monkeypatch):
    pf.clear_cache()
    calls = {"get": 0, "decrypt": 0, "tcp": 0}

    async def fake_tcp(host, port, timeout=2.0):  # noqa: ARG001
        calls["tcp"] += 1
        return True, f"{host}:{port} 可达"

    monkeypatch.setattr(pf, "_check_tcp", fake_tcp)
    device = _device()
    repo = SimpleNamespace(device=_CountingRepo(device, calls))
    case = _case(verify_method="Web网管")
    try:
        first = await pf.run_case_preflight(case, repo, {"device_id": 1}, use_cache=True)
        assert first.ok is True
        # 删掉设备快照/凭据子缓存，若没有命中完整结果缓存则必会重新读取仓库
        pf._CACHE.pop(("device", 1), None)
        pf._CACHE.pop(("device_creds", 1), None)

        second = await pf.run_case_preflight(case, repo, {"device_id": 1}, use_cache=True)
        assert second.ok is True
        assert calls == {"get": 1, "decrypt": 1, "tcp": 1}
        assert ("device", 1) not in pf._CACHE
    finally:
        pf.clear_cache()


async def test_invalidate_device_forces_reevaluation_and_keeps_other_devices(monkeypatch):
    pf.clear_cache()
    calls = {"get": 0, "decrypt": 0, "tcp": 0}

    async def fake_tcp(host, port, timeout=2.0):  # noqa: ARG001
        calls["tcp"] += 1
        return True, f"{host}:{port} 可达"

    monkeypatch.setattr(pf, "_check_tcp", fake_tcp)
    device = _device()
    repo = SimpleNamespace(device=_CountingRepo(device, calls))
    case = _case(verify_method="Web网管")
    try:
        await pf.run_case_preflight(case, repo, {"device_id": 1}, use_cache=True)
        assert calls == {"get": 1, "decrypt": 1, "tcp": 1}
        # 其它设备缓存不受影响
        pf._CACHE[("device", 2)] = (10**12, "other-device")
        pf._CACHE[("preflight_result", 2, frozenset({"device"}), ())] = (10**12, "other-result")

        pf.invalidate_device(1)

        remaining = [key for key in pf._CACHE if len(key) > 1 and key[1] == 1]
        assert remaining == []
        assert ("device", 2) in pf._CACHE
        assert ("preflight_result", 2, frozenset({"device"}), ()) in pf._CACHE

        again = await pf.run_case_preflight(case, repo, {"device_id": 1}, use_cache=True)
        assert again.ok is True
        assert calls == {"get": 2, "decrypt": 2, "tcp": 2}
    finally:
        pf.clear_cache()


async def test_invalidate_device_clears_all_cache_kinds():
    pf.clear_cache()
    keys = [
        ("device", 5),
        ("device_creds", 5),
        ("call_codec", 5),
        ("web", 5, "127.0.0.1", 80),
        ("ssh", 5, "127.0.0.1", 22),
        ("db", 5, "127.0.0.1", 3306),
        ("preflight_result", 5, frozenset({"device"}), ()),
        ("device", 6),
    ]
    for key in keys:
        pf._CACHE[key] = (10**12, "v")
    try:
        pf.invalidate_device(5)
        assert [key for key in pf._CACHE] == [("device", 6)]
    finally:
        pf.clear_cache()


async def test_cached_result_mutation_does_not_corrupt_cache(monkeypatch):
    pf.clear_cache()

    async def fake_tcp(host, port, timeout=2.0):  # noqa: ARG001
        return True, f"{host}:{port} 可达"

    monkeypatch.setattr(pf, "_check_tcp", fake_tcp)
    repo = SimpleNamespace(device=_Repo(_device()))
    case = _case(verify_method="Web网管")
    try:
        first = await pf.run_case_preflight(case, repo, {"device_id": 1}, use_cache=True)
        first.ok = False
        first.message = "hacked"
        first.checks[0]["status"] = "failed"
        first.checks.append({"check": "junk", "status": "failed"})

        second = await pf.run_case_preflight(case, repo, {"device_id": 1}, use_cache=True)
        assert second is not first
        assert second.ok is True
        assert second.message.startswith("预检通过")
        assert second.checks[0] == {"check": "device", "status": "passed"}
        assert all(item["check"] != "junk" for item in second.checks)
    finally:
        pf.clear_cache()


async def test_offline_device_failure_is_not_cached():
    pf.clear_cache()
    device = _device()
    device.status = DeviceStatus.OFFLINE
    calls = {"get": 0, "decrypt": 0}
    repo = SimpleNamespace(device=_CountingRepo(device, calls))
    case = _case()
    try:
        first = await pf.run_case_preflight(case, repo, {"device_id": 1}, use_cache=True)
        assert first.ok is False
        assert calls["get"] == 1
        assert ("device", 1) not in pf._CACHE
        assert not any(key[0] == "preflight_result" for key in pf._CACHE)

        device.status = DeviceStatus.ONLINE
        second = await pf.run_case_preflight(case, repo, {"device_id": 1}, use_cache=True)
        assert second.ok is True
        assert calls["get"] == 2
    finally:
        pf.clear_cache()


async def test_credentials_failure_is_not_cached():
    pf.clear_cache()

    class _FlakyRepo(_Repo):
        def __init__(self, device):
            super().__init__(device)
            self.attempts = 0

        def decrypt_credentials(self, device, **kwargs):
            self.attempts += 1
            if self.attempts == 1:
                raise RuntimeError("vault unavailable")
            return super().decrypt_credentials(device, **kwargs)

    repo = SimpleNamespace(device=_FlakyRepo(_device()))
    case = _case()
    try:
        first = await pf.run_case_preflight(case, repo, {"device_id": 1}, use_cache=True)
        assert first.ok is False
        assert "凭据" in first.message
        second = await pf.run_case_preflight(case, repo, {"device_id": 1}, use_cache=True)
        assert second.ok is True
        assert repo.device.attempts == 2
    finally:
        pf.clear_cache()


async def test_device_update_endpoint_invalidates_preflight_cache(monkeypatch):
    from unittest.mock import AsyncMock, MagicMock

    from app.api import device_api
    from app.api.schemas import DeviceUpdate

    invalidated: list[int] = []
    monkeypatch.setattr(device_api.preflight_service, "invalidate_device", invalidated.append)

    existing = _device()
    updated = _device()
    repos = MagicMock()
    repos.device.get = AsyncMock(return_value=existing)
    repos.device.update = AsyncMock(return_value=updated)
    repos.session.commit = AsyncMock()

    resp = await device_api.update_device(
        1, DeviceUpdate(web_password="new-secret"), repos=repos
    )

    assert resp.success is True
    assert invalidated == [1]


async def test_batch_preflight_dedupes_duplicate_combos(monkeypatch):
    pf.clear_cache()
    calls = {"get": 0, "decrypt": 0, "tcp": 0}

    async def fake_tcp(host, port, timeout=2.0):  # noqa: ARG001
        calls["tcp"] += 1
        return True, f"{host}:{port} 可达"

    monkeypatch.setattr(pf, "_check_tcp", fake_tcp)
    repo = SimpleNamespace(device=_CountingRepo(_device(), calls))
    cases = [_case(id=i, verify_method="Web网管") for i in (1, 2, 3)]
    try:
        results = await pf.run_batch_preflight(
            cases, repo, default_device_config={"device_id": 1}, max_concurrency=4,
        )
    finally:
        pf.clear_cache()

    assert set(results) == {1, 2, 3}
    assert all(item.ok for item in results.values())
    assert results[1] is not results[2]
    assert calls == {"get": 1, "decrypt": 1, "tcp": 1}
    assert results.summary["unique_keys"] == 1
    assert results.summary["total_cases"] == 3
    assert results.summary["ok_cases"] == 3
    assert results.summary["failed_cases"] == 0
    assert isinstance(results.summary["duration_ms"], float)


async def test_batch_preflight_dedupes_failed_outcomes_within_batch_only():
    pf.clear_cache()
    device = _device()
    device.status = DeviceStatus.OFFLINE
    calls = {"get": 0, "decrypt": 0}
    repo = SimpleNamespace(device=_CountingRepo(device, calls))
    cases = [_case(id=i) for i in (1, 2, 3)]
    try:
        results = await pf.run_batch_preflight(
            cases, repo, default_device_config={"device_id": 1},
        )
        assert calls["get"] == 1
        assert all(item.ok is False for item in results.values())
        assert results.summary["unique_keys"] == 1
        assert results.summary["failed_cases"] == 3
        assert not any(key[0] == "preflight_result" for key in pf._CACHE)

        device.status = DeviceStatus.ONLINE
        second = await pf.run_batch_preflight(
            cases, repo, default_device_config={"device_id": 1},
        )
        assert all(item.ok for item in second.values())
        assert calls["get"] == 2
    finally:
        pf.clear_cache()


async def test_batch_preflight_evaluates_distinct_combos_and_shares_device(monkeypatch):
    pf.clear_cache()
    calls = {"get": 0, "decrypt": 0, "tcp": []}

    async def fake_tcp(host, port, timeout=2.0):  # noqa: ARG001
        calls["tcp"].append((host, port))
        return True, f"{host}:{port} 可达"

    monkeypatch.setattr(pf, "_check_tcp", fake_tcp)
    repo = SimpleNamespace(device=_CountingRepo(_device(), calls))
    cases = [
        _case(id=1, verify_method="Web网管"),
        _case(id=2, verify_method="SSH命令"),
        _case(id=3),
    ]
    try:
        results = await pf.run_batch_preflight(
            cases, repo, default_device_config={"device_id": 1}, max_concurrency=3,
        )
    finally:
        pf.clear_cache()

    assert all(item.ok for item in results.values())
    assert results.summary["unique_keys"] == 3
    assert calls["get"] == 1
    assert calls["decrypt"] == 1
    assert sorted(calls["tcp"]) == [("127.0.0.1", 22), ("127.0.0.1", 80)]


async def test_batch_preflight_bounds_concurrency_and_isolates_errors(monkeypatch):
    calls = {"active": 0, "max_active": 0}

    async def fake_run(case, repos, config, *, use_cache=True):  # noqa: ARG001
        calls["active"] += 1
        calls["max_active"] = max(calls["max_active"], calls["active"])
        try:
            await asyncio.sleep(0.02)
            if config["device_id"] == 2:
                raise RuntimeError("boom")
            return pf.PreflightResult(True, [], f"ok {config['device_id']}")
        finally:
            calls["active"] -= 1

    monkeypatch.setattr(pf, "run_case_preflight", fake_run)
    cases = [_case(id=i) for i in range(1, 7)]
    configs = {i: {"device_id": i} for i in range(1, 7)}
    results = await pf.run_batch_preflight(
        cases, SimpleNamespace(), case_device_configs=configs, max_concurrency=2,
    )

    assert calls["max_active"] == 2
    assert len(results) == 6
    assert results[2].ok is False and "boom" in results[2].message
    assert all(results[i].ok for i in (1, 3, 4, 5, 6))
    assert results.summary["unique_keys"] == 6
    assert results.summary["ok_cases"] == 5
    assert results.summary["failed_cases"] == 1


async def test_batch_preflight_preserves_no_device_and_stub_behavior():
    pf.clear_cache()
    try:
        no_device = await pf.run_batch_preflight(
            [_case(id=1), _case(id=2)], SimpleNamespace(), default_device_config={},
        )
        assert all(item.ok for item in no_device.values())
        assert all("未绑定设备" in item.message for item in no_device.values())

        calls = {"get": 0, "decrypt": 0}
        stub = SimpleNamespace(id=9, name="stub")
        repo = SimpleNamespace(device=_CountingRepo(stub, calls))
        stubbed = await pf.run_batch_preflight(
            [_case(id=1), _case(id=2)], repo, default_device_config={"device_id": 9},
        )
        assert all(item.ok for item in stubbed.values())
        assert all("非真实设备对象" in item.message for item in stubbed.values())
        assert calls == {"get": 1, "decrypt": 0}
    finally:
        pf.clear_cache()


async def test_batch_preflight_reuses_global_success_cache(monkeypatch):
    pf.clear_cache()
    calls = {"get": 0, "decrypt": 0, "tcp": 0}

    async def fake_tcp(host, port, timeout=2.0):  # noqa: ARG001
        calls["tcp"] += 1
        return True, f"{host}:{port} 可达"

    monkeypatch.setattr(pf, "_check_tcp", fake_tcp)
    repo = SimpleNamespace(device=_CountingRepo(_device(), calls))
    case = _case(id=1, verify_method="Web网管")
    try:
        warm = await pf.run_case_preflight(case, repo, {"device_id": 1}, use_cache=True)
        assert warm.ok is True
        batch = await pf.run_batch_preflight(
            [case, _case(id=2, verify_method="Web网管")],
            repo, default_device_config={"device_id": 1},
        )
        assert all(item.ok for item in batch.values())
        assert calls == {"get": 1, "decrypt": 1, "tcp": 1}
    finally:
        pf.clear_cache()
