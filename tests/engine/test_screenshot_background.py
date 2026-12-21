"""用例收尾页面证据（全页截图）后台化回归。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from app.engine.executor import TestExecutor, _StepRunState

pytestmark = pytest.mark.unit


class _Registry:
    def __init__(self, **plugins):
        self._plugins = plugins

    def get(self, name):
        return self._plugins.get(name)


def _case(case_id="TC-SHOT-1"):
    return SimpleNamespace(id=1, case_id=case_id)


def _state(device_config=None):
    state = _StepRunState(
        ua_session=MagicMock(),
        device_config=device_config if device_config is not None else {},
    )
    state.web_device_id = "dev1"
    return state


def _patch_settings():
    return patch(
        "app.config.get_settings",
        return_value=SimpleNamespace(pbx_log_enabled=False),
    )


async def test_case_end_capture_runs_in_background_and_harvests_before_finalize():
    capture_started = asyncio.Event()
    release = asyncio.Event()
    calls = []

    async def capture(**kwargs):
        calls.append(kwargs)
        capture_started.set()
        await release.wait()
        return {
            "action": "case_end",
            "session_id": "pbx-session:dev1",
            "page_id": "pbx-page:1",
            "page_title": "号码配置",
            "url": "http://192.0.2.10/pbx/views/number",
            "page_text": "号码 633001",
            "screenshot_path": "/tmp/TC-SHOT-1_case_end.png",
        }

    plugin = SimpleNamespace(capture_context=capture)
    executor = TestExecutor(_Registry(PBXWeb=plugin))
    case = _case()
    state = _state()
    ctx = SimpleNamespace(device_config=state.device_config)

    # 启动后台采集后立即返回，主流程可继续做证据收尾。
    await executor._capture_case_web_context(case, state)
    await asyncio.wait_for(capture_started.wait(), timeout=1.0)
    assert state.step_results == []
    assert "web_context" not in state.device_config
    assert id(state) in executor._pending_case_web_contexts

    release.set()
    with _patch_settings():
        await executor._finalize_pbx_log(case, ctx, state.device_config)

    assert executor._pending_case_web_contexts == {}
    assert calls == [{
        "device_id": "dev1",
        "page_id": None,
        "action": "case_end",
        "name": "TC-SHOT-1_case_end",
    }]
    web_context = state.device_config["web_context"]
    assert web_context["screenshot_path"] == "/tmp/TC-SHOT-1_case_end.png"
    assert web_context["page_title"] == "号码配置"
    assert state.device_config["web_screenshot_path"] == "/tmp/TC-SHOT-1_case_end.png"
    assert len(state.step_results) == 1
    step = state.step_results[0]
    assert step["step"] == "case_web_context"
    assert step["action"] == "pbx_capture_context"
    assert step["status"] == "passed"
    assert step["duration"] >= 0.0
    assert step["params"] == {"device_id": "dev1", "page_id": None}
    assert step["web_context"] == web_context
    assert step["data"] == {"web_context": step["web_context"]}

    # 显式收割点幂等：重复收尾不会重复追加证据步骤。
    with _patch_settings():
        await executor._finalize_pbx_log(case, ctx, state.device_config)
    assert len(state.step_results) == 1


async def test_case_end_capture_exception_is_handled_and_recorded():
    async def capture(**kwargs):
        raise RuntimeError("page crashed")

    plugin = SimpleNamespace(capture_context=capture)
    executor = TestExecutor(_Registry(PBXWeb=plugin))
    case = _case()
    state = _state()
    ctx = SimpleNamespace(device_config=state.device_config)

    await executor._capture_case_web_context(case, state)
    with _patch_settings():
        await executor._finalize_pbx_log(case, ctx, state.device_config)

    web_context = state.device_config["web_context"]
    assert web_context["action"] == "case_end"
    assert "page crashed" in web_context["collection_error"]
    assert state.device_config["web_collection_error"] == "page crashed"
    assert state.step_results[-1]["web_context"] == web_context


async def test_case_end_capture_non_dict_result_produces_no_extra_evidence():
    async def capture(**kwargs):
        return ["not-a-dict"]

    plugin = SimpleNamespace(capture_context=capture)
    executor = TestExecutor(_Registry(PBXWeb=plugin))
    case = _case()
    state = _state()

    await executor._capture_case_web_context(case, state)
    await executor._harvest_case_web_context(state)

    assert state.step_results == []
    assert "web_context" not in state.device_config


async def test_case_end_capture_without_web_target_starts_nothing():
    async def capture(**kwargs):  # pragma: no cover - 不应被调用
        raise AssertionError("capture should not run without web target")

    plugin = SimpleNamespace(capture_context=capture)
    executor = TestExecutor(_Registry(PBXWeb=plugin))
    state = _StepRunState(ua_session=MagicMock(), device_config={})

    await executor._capture_case_web_context(_case(), state)
    await executor._harvest_case_web_context(state)

    assert state.step_results == []
    assert getattr(executor, "_pending_case_web_contexts", {}) == {}


async def test_harvest_cancellation_cancels_background_capture_task_cleanly():
    capture_cancelled = asyncio.Event()
    started = asyncio.Event()

    async def capture(**kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            capture_cancelled.set()
            raise

    plugin = SimpleNamespace(capture_context=capture)
    executor = TestExecutor(_Registry(PBXWeb=plugin))
    state = _state()

    await executor._capture_case_web_context(_case(), state)
    await asyncio.wait_for(started.wait(), timeout=1.0)
    harvest_task = asyncio.create_task(executor._harvest_case_web_context(state))
    await asyncio.sleep(0)
    harvest_task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await harvest_task

    await asyncio.wait_for(capture_cancelled.wait(), timeout=1.0)
    assert executor._pending_case_web_contexts == {}
    assert state.step_results == []
