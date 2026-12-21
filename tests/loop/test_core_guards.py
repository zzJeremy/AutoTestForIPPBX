"""Loop 核心守卫测试：写窗口、lease/lease_guard、r01 守卫、CURRENT 占用、密钥扫描、解析。"""

from __future__ import annotations

from datetime import datetime, timedelta

from _loop_helpers import write_json

from loopctl import core
from loopctl.core import (
    CST,
    active_leases,
    current_occupy_conflict,
    default_config,
    in_write_window,
    iso,
    lease_conflict,
    normalize_title,
    now_cst,
    parse_iso,
    parse_json_stdout,
    r01_guard_active,
    scan_text_secrets,
    sha256_tree,
    write_window_status,
)


def at_cst(y, m, d, hh, mm=0) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=CST)


# ---------------------------------------------------------------- 写窗口

def test_in_write_window_edges():
    cfg = default_config()
    assert in_write_window(cfg, at_cst(2026, 12, 16, 23, 30)) is True
    assert in_write_window(cfg, at_cst(2026, 12, 17, 3, 0)) is True  # 跨零点（周四凌晨，周三窗口）
    assert in_write_window(cfg, at_cst(2026, 12, 17, 5, 59)) is True
    assert in_write_window(cfg, at_cst(2026, 12, 17, 6, 1)) is False
    assert in_write_window(cfg, at_cst(2026, 12, 16, 12, 0)) is False


def test_write_window_status_manual_and_auto(tmp_path):
    home = tmp_path / "home"
    cfg = default_config()
    noon = at_cst(2026, 12, 16, 12, 0)
    ok, reason = write_window_status(home, cfg, noon)
    assert ok is False and "写窗口" in reason
    write_json(home / "state" / "window.json", {
        "opened_at": iso(noon), "expires_at": iso(noon + timedelta(minutes=30)),
        "ttl_s": 1800, "reason": "手动测试", "agent": "human",
    })
    ok, reason = write_window_status(home, cfg, noon)
    assert ok is True and "manual" in reason and "手动测试" in reason
    # 过期后失效
    ok, _ = write_window_status(home, cfg, noon + timedelta(minutes=31))
    assert ok is False
    # 写窗口时段自动开放
    ok, reason = write_window_status(home, cfg, at_cst(2026, 12, 16, 23, 0))
    assert ok is True and "auto" in reason


# ---------------------------------------------------------------- lease

def _lease(lock_dir, device: str, *, agent: str = "opencode", expires: datetime, name: str | None = None) -> None:
    lock = lock_dir / f"atip-{name or device}.lock"
    write_json(lock / "info.json", {
        "device": device, "agent": agent, "expires_iso": iso(expires),
        "restore_plan": "test only",
    })


def test_active_leases_filters_expired(tmp_path):
    lock_dir = tmp_path / "locks"
    now = now_cst()
    _lease(lock_dir, "198.51.100.6", expires=now + timedelta(hours=1))
    _lease(lock_dir, "198.51.100.1", expires=now - timedelta(hours=1))
    leases = active_leases(lock_dir)
    assert [le["device"] for le in leases] == ["198.51.100.6"]
    assert leases[0]["agent"] == "opencode"


def test_lease_conflict_live_vs_any(tmp_path):
    lock_dir = tmp_path / "locks"
    _lease(lock_dir, "198.51.100.6", expires=now_cst() + timedelta(hours=1))
    cfg = default_config()  # lease_guard = live
    # live：仅与 live_devices 交集才冲突
    assert lease_conflict(cfg, [], lock_dir=lock_dir) is None
    assert lease_conflict(cfg, ["198.51.100.1:5060"], lock_dir=lock_dir) is None
    conflict = lease_conflict(cfg, ["198.51.100.6:5060"], lock_dir=lock_dir)
    assert conflict and "198.51.100.6" in conflict
    # any：存在任何活跃 lease 即冲突
    cfg["lease_guard"] = "any"
    conflict = lease_conflict(cfg, ["198.51.100.1"], lock_dir=lock_dir)
    assert conflict and "存在活跃 lease" in conflict


# ---------------------------------------------------------------- r01 守卫

def test_r01_guard_until_active(tmp_path, monkeypatch):
    cfg = default_config()
    cfg["r01_guard_until"] = iso(now_cst() + timedelta(hours=1))
    monkeypatch.setattr(core.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError("pgrep")))
    assert r01_guard_active(cfg, lock_dir=tmp_path / "empty") is True


def test_r01_guard_inactive_when_past_and_no_process(tmp_path, monkeypatch):
    cfg = default_config()
    cfg["r01_guard_until"] = iso(now_cst() - timedelta(hours=1))
    monkeypatch.setattr(core.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError("pgrep")))
    assert r01_guard_active(cfg, lock_dir=tmp_path / "empty") is False


def test_r01_guard_detects_active_lease(tmp_path, monkeypatch):
    cfg = default_config()
    cfg["r01_guard_until"] = iso(now_cst() - timedelta(hours=1))
    monkeypatch.setattr(core.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError("pgrep")))
    lock_dir = tmp_path / "locks"
    _lease(lock_dir, "198.51.100.6", expires=now_cst() + timedelta(hours=1))
    assert r01_guard_active(cfg, lock_dir=lock_dir) is True


# ---------------------------------------------------------------- CURRENT 占用

def test_current_occupy_conflict(tmp_path):
    root = tmp_path / "repo"
    (root / "docs" / "handoff").mkdir(parents=True)
    current = root / "docs" / "handoff" / "CURRENT.md"
    assert current_occupy_conflict(root) is None
    current.write_text("# 当前交接\n\n- 占用：opencode 正在修复 R-01（预计 22:00 释放）\n", encoding="utf-8")
    conflict = current_occupy_conflict(root)
    assert conflict and "opencode" in conflict
    current.write_text("# 当前交接\n\n- 占用：opencode 修复已完成，lease 已释放\n", encoding="utf-8")
    assert current_occupy_conflict(root) is None
    # 无关占用（非 agent）不阻挡
    current.write_text("# 当前交接\n\n- 占用：人工维护本机代理\n", encoding="utf-8")
    assert current_occupy_conflict(root) is None


# ---------------------------------------------------------------- 密钥扫描 / 工具

def test_scan_text_secrets():
    assert scan_text_secrets("普通日志，无凭据") == []
    hits = scan_text_secrets("password=supersecret1234")
    assert "credential-assign" in hits
    hits = scan_text_secrets("Authorization: Bearer abcdefghijklmnopqrstuvwxyz")
    assert "bearer" in hits or "credential-assign" in hits
    assert "jwt" in scan_text_secrets("tok=eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijk")
    assert "private-key" in scan_text_secrets("-----BEGIN RSA " + "PRIVATE KEY-----")
    hits = scan_text_secrets("sk-" + "1234567890abcdefghij")
    assert "cloud-key" in hits


def test_parse_json_stdout_and_normalize_title():
    assert parse_json_stdout("noise\n{\"verdict\": \"pass\"}\n") == {"verdict": "pass"}
    assert parse_json_stdout("not json") is None
    assert parse_json_stdout("") is None
    assert normalize_title("用例列表 筛选：不刷新！") == normalize_title("用例列表筛选不刷新")
    assert normalize_title("用例列表 筛选：不刷新！") != normalize_title("列表不刷新")


def test_parse_iso_naive_is_utc():
    dt = parse_iso("2026-12-17 03:16:07")
    assert dt.tzinfo is not None and dt.utcoffset() == timedelta(0)
    assert parse_iso("2026-12-17T03:16:07Z") == dt


def test_sha256_tree_stable_and_exclude(tmp_path):
    d = tmp_path / "dist"
    (d / "assets").mkdir(parents=True)
    (d / "index.html").write_text("a", encoding="utf-8")
    (d / "assets" / "app.js").write_text("b", encoding="utf-8")
    h1 = sha256_tree(d)
    h2 = sha256_tree(d)
    assert h1 == h2
    (d / "loop-release.json").write_text("marker", encoding="utf-8")
    assert sha256_tree(d) != h1
    assert sha256_tree(d, exclude={"loop-release.json"}) == h1
    (d / "assets" / "app.js").write_text("changed", encoding="utf-8")
    assert sha256_tree(d, exclude={"loop-release.json"}) != h1
