"""F306 路由配置 fail-closed 与 Web 证据链单元测试。"""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from app.capabilities.routing_plugin import RoutingPlugin
from app.core.errors import DependencyUnavailableError, WebAutomationError

pytestmark = pytest.mark.unit


class FakeWebPlugin:
    """模拟 PBXWeb 的路由动作，并保留可观察的调用与持久化状态。"""

    name = "PBXWeb"
    supported_actions = [
        "pbx_login",
        "pbx_add_route",
        "pbx_delete_route",
        "pbx_query_route",
        "pbx_one_key_apply_and_verify",
    ]

    def __init__(self, rows=None):
        self.rows = deepcopy(rows or [])
        self.calls: list[tuple[str, dict]] = []
        self.result_overrides: dict[str, object] = {}
        self.raise_action: str | None = None
        self.persist_add = True
        self.persist_delete = True

    async def execute(self, action: str, **kwargs):
        self.calls.append((action, deepcopy(kwargs)))
        if action == self.raise_action:
            raise RuntimeError("fake browser failure")
        if action in self.result_overrides:
            return deepcopy(self.result_overrides[action])
        if action == "pbx_login":
            return {"status": "logged_in"}
        if action == "pbx_add_route":
            if self.persist_add:
                self.rows.append(
                    {
                        "name": kwargs["name"],
                        "prefix": kwargs["prefix"],
                        "target": kwargs["trunk"],
                        "priority": kwargs["priority"],
                    }
                )
            return {"name": kwargs["name"], "added": True}
        if action == "pbx_delete_route":
            if self.persist_delete:
                self.rows = [row for row in self.rows if row["name"] != kwargs["name"]]
            return {"name": kwargs["name"], "deleted": True}
        if action == "pbx_query_route":
            name = kwargs.get("name", "")
            rows = [row for row in self.rows if not name or row["name"] == name]
            return {"rows": deepcopy(rows), "count": len(rows)}
        if action == "pbx_one_key_apply_and_verify":
            return {"one_key_applied": True, "verified": True}
        raise AssertionError(f"unexpected web action: {action}")


def route_row(name="route-86", prefix="86", target="SipTrunk-1", priority=1):
    return {"name": name, "prefix": prefix, "target": target, "priority": priority}


@pytest.mark.parametrize(
    ("action", "params"),
    [
        ("configure_route", {"prefix": "86", "target": "SipTrunk-1"}),
        ("delete_route", {"prefix": "86"}),
        ("verify_route", {"called_number": "8613800138000"}),
    ],
)
async def test_production_route_actions_require_web_dependency(action, params):
    plugin = RoutingPlugin()
    original = [route_row()]
    plugin._routes = deepcopy(original)

    with pytest.raises(DependencyUnavailableError, match="F306"):
        await plugin.execute(action, **params)

    assert plugin._routes == original


async def test_preview_flag_cannot_bypass_production_dependency():
    plugin = RoutingPlugin()

    with pytest.raises(DependencyUnavailableError, match="F306"):
        await plugin.execute(
            "configure_route",
            prefix="86",
            target="SipTrunk-1",
            preview=True,
        )

    assert plugin._routes == []


async def test_web_page_fallback_without_pbx_route_actions_is_unavailable():
    plugin = RoutingPlugin()
    web_page = SimpleNamespace(name="WebPage", supported_actions=["launch", "login", "navigate"])
    plugin.bind_registry(SimpleNamespace(get=lambda name: web_page if name == "WebPage" else None))

    with pytest.raises(DependencyUnavailableError, match="PBXWeb"):
        await plugin.execute("configure_route", prefix="86", target="SipTrunk-1")


async def test_route_actions_resolve_injected_registry_web_plugin():
    plugin = RoutingPlugin()
    web = FakeWebPlugin()
    plugin.bind_registry(SimpleNamespace(get=lambda name: web if name == "PBXWeb" else None))

    assert await plugin.execute("configure_route", prefix="86", target="SipTrunk-1", name="route-86")
    assert await plugin.execute("verify_route", called_number="8613800138000") == "SipTrunk-1"
    assert await plugin.execute("delete_route", prefix="86", name="route-86")


def test_real_pbx_web_plugin_satisfies_route_action_contract():
    from app.capabilities.pbx_web_plugin import PBXWebPlugin

    web = PBXWebPlugin()
    assert RoutingPlugin()._require_route_web_plugin(web) is web


async def test_configure_route_requires_remote_persistence_evidence():
    plugin = RoutingPlugin()
    web = FakeWebPlugin()

    assert await plugin.execute(
        "configure_route",
        prefix="86",
        target="SipTrunk-1",
        priority=2,
        name="route-86",
        web_plugin=web,
        ippbx_url="http://192.0.2.10",
        ippbx_user="tester",
        ippbx_password="secret",
    )

    assert plugin._routes == [{"prefix": "86", "target": "SipTrunk-1", "priority": 2}]
    assert [action for action, _ in web.calls] == [
        "pbx_login",
        "pbx_add_route",
        "pbx_one_key_apply_and_verify",
        "pbx_query_route",
    ]
    assert web.calls[0][1] == {
        "device_id": "default",
        "url": "http://192.0.2.10",
        "username": "tester",
        "password": "secret",
    }
    assert web.calls[1][1]["trunk"] == "SipTrunk-1"
    assert web.calls[1][1]["priority"] == 2


@pytest.mark.parametrize(
    ("action", "result"),
    [
        ("pbx_login", None),
        ("pbx_login", {"status": "login_failed"}),
        ("pbx_add_route", {"name": "route-86", "added": False}),
        ("pbx_one_key_apply_and_verify", {"one_key_applied": True, "verified": False}),
        ("pbx_query_route", {"rows": None, "count": 0}),
    ],
)
async def test_configure_route_rejects_missing_or_failed_web_evidence(action, result):
    plugin = RoutingPlugin()
    web = FakeWebPlugin()
    web.result_overrides[action] = result

    with pytest.raises(WebAutomationError, match="F306"):
        await plugin.execute(
            "configure_route",
            prefix="86",
            target="SipTrunk-1",
            name="route-86",
            web_plugin=web,
        )

    assert plugin._routes == []


async def test_configure_route_rejects_acknowledged_but_unpersisted_route():
    plugin = RoutingPlugin()
    web = FakeWebPlugin()
    web.persist_add = False

    with pytest.raises(WebAutomationError, match="evidence"):
        await plugin.execute(
            "configure_route",
            prefix="86",
            target="SipTrunk-1",
            name="route-86",
            web_plugin=web,
        )

    assert plugin._routes == []


async def test_configure_route_wraps_web_exception():
    plugin = RoutingPlugin()
    web = FakeWebPlugin()
    web.raise_action = "pbx_add_route"

    with pytest.raises(WebAutomationError, match="fake browser failure"):
        await plugin.execute(
            "configure_route",
            prefix="86",
            target="SipTrunk-1",
            name="route-86",
            web_plugin=web,
        )

    assert plugin._routes == []


async def test_delete_route_uses_web_and_verifies_absence_before_local_update():
    plugin = RoutingPlugin()
    original = [route_row(), route_row(name="route-9", prefix="9", target="Other", priority=2)]
    plugin._routes = deepcopy(original)
    web = FakeWebPlugin(original)

    assert await plugin.execute(
        "delete_route",
        prefix="86",
        target="SipTrunk-1",
        name="route-86",
        web_plugin=web,
    )

    assert plugin._routes == [original[1]]
    assert [action for action, _ in web.calls] == [
        "pbx_login",
        "pbx_query_route",
        "pbx_delete_route",
        "pbx_one_key_apply_and_verify",
        "pbx_query_route",
    ]
    assert web.calls[2][1] == {"device_id": "default", "name": "route-86"}


async def test_delete_route_without_name_resolves_route_from_remote_evidence():
    plugin = RoutingPlugin()
    plugin._routes = [route_row()]
    web = FakeWebPlugin([route_row()])

    assert await plugin.execute("delete_route", prefix="86", target="SipTrunk-1", web_plugin=web)

    assert plugin._routes == []
    assert web.calls[2][1]["name"] == "route-86"


async def test_delete_route_returns_false_when_remote_route_is_absent():
    plugin = RoutingPlugin()
    plugin._routes = [route_row()]
    web = FakeWebPlugin()

    assert not await plugin.execute("delete_route", prefix="86", web_plugin=web)
    assert plugin._routes == [route_row()]
    assert all(action != "pbx_delete_route" for action, _ in web.calls)


@pytest.mark.parametrize(
    ("action", "result"),
    [
        ("pbx_delete_route", {"name": "route-86", "deleted": False}),
        ("pbx_one_key_apply_and_verify", {"one_key_applied": True, "verified": False}),
    ],
)
async def test_delete_route_rejects_failed_web_evidence(action, result):
    plugin = RoutingPlugin()
    plugin._routes = [route_row()]
    web = FakeWebPlugin([route_row()])
    web.result_overrides[action] = result

    with pytest.raises(WebAutomationError, match="F306"):
        await plugin.execute("delete_route", prefix="86", name="route-86", web_plugin=web)

    assert plugin._routes == [route_row()]


async def test_delete_route_rejects_route_still_present_after_apply():
    plugin = RoutingPlugin()
    plugin._routes = [route_row()]
    web = FakeWebPlugin([route_row()])
    web.persist_delete = False

    with pytest.raises(WebAutomationError, match="evidence"):
        await plugin.execute("delete_route", prefix="86", name="route-86", web_plugin=web)

    assert plugin._routes == [route_row()]


async def test_verify_route_uses_remote_rows_instead_of_local_cache():
    plugin = RoutingPlugin()
    plugin._routes = [route_row(target="StaleTrunk")]
    web = FakeWebPlugin(
        [
            route_row(name="route-9", prefix="9", target="LowPriority", priority=2),
            route_row(name="route-86", prefix="86", target="RealTrunk", priority=1),
        ]
    )

    assert await plugin.execute("verify_route", called_number="8613800138000", web_plugin=web) == "RealTrunk"
    assert [action for action, _ in web.calls] == ["pbx_login", "pbx_query_route"]
    assert plugin._routes == [route_row(target="StaleTrunk")]


async def test_verify_route_returns_empty_only_with_valid_remote_evidence():
    plugin = RoutingPlugin()
    plugin._routes = [route_row()]
    web = FakeWebPlugin()

    assert await plugin.execute("verify_route", called_number="8613800138000", web_plugin=web) == ""


async def test_verify_route_accepts_pbx_table_header_evidence():
    plugin = RoutingPlugin()
    web = FakeWebPlugin(
        [{"路由名称": "route-86", "前缀": "86", "中继": "SipTrunk-1", "优先级": "1"}]
    )

    assert await plugin.execute("verify_route", called_number="8613800138000", web_plugin=web) == "SipTrunk-1"


@pytest.mark.parametrize("result", [None, True, {"rows": None}, {"rows": [{"prefix": "86"}]}])
async def test_verify_route_rejects_malformed_remote_evidence(result):
    plugin = RoutingPlugin()
    plugin._routes = [route_row()]
    web = FakeWebPlugin()
    web.result_overrides["pbx_query_route"] = result

    with pytest.raises(WebAutomationError, match="F306"):
        await plugin.execute("verify_route", called_number="8613800138000", web_plugin=web)


async def test_preview_route_is_explicit_local_only_and_cannot_pass_verification():
    plugin = RoutingPlugin()

    preview = await plugin.execute(
        "preview_route",
        prefix="86",
        target="PreviewTrunk",
        priority=1,
        called_number="8613800138000",
    )

    assert preview == {
        "preview": True,
        "configured": False,
        "verified": False,
        "source": "local_preview",
        "routes": [{"prefix": "86", "target": "PreviewTrunk", "priority": 1}],
        "target": "PreviewTrunk",
    }
    assert plugin._routes == []
    assert "preview_route" in plugin.supported_actions
    assert await plugin.execute("verify_route", called_number="8613800138000", web_plugin=FakeWebPlugin()) == ""
