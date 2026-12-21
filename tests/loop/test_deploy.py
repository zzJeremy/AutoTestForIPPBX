"""loop_deploy / loopctl.deploy 测试：baseline、构建+健康检查、失败回滚、HEAD 校验、组件限制。"""

from __future__ import annotations

from datetime import datetime

from _loop_helpers import git_head, init_git_repo, loop_home

from loopctl import deploy as deploy_mod
from loopctl import schema as schema_mod
from loopctl.core import SCHEMA_DIR, read_json, sha256_tree


def _repo(tmp_path) -> tuple:
    repo = tmp_path / "repo"
    head = init_git_repo(repo, extra_files={".gitignore": "web/dist/\nnode_modules/\n"})
    dist = repo / "web" / "dist"
    dist.mkdir(parents=True)
    (dist / "index.html").write_text("old-dist\n", encoding="utf-8")
    return repo, head, dist


def _fake_build(repo, timeout=600):
    dist = repo / "web" / "dist"
    (dist / "index.html").write_text("new-dist\n", encoding="utf-8")
    (dist / "assets").mkdir(exist_ok=True)
    (dist / "assets" / "app.js").write_text("console.log('new')\n", encoding="utf-8")
    return True, "built ok"


def test_init_release_baseline(tmp_path, monkeypatch):
    home, _cfg, _state = loop_home(tmp_path)
    repo, head, _dist = _repo(tmp_path)
    monkeypatch.setattr(deploy_mod, "health_ok", lambda *a, **k: (True, "ok"))
    rel = deploy_mod.init_release(home, repo, base_url="http://x", api_url="http://y",
                                  now=datetime.fromisoformat("2026-12-16T22:00:00+08:00"))
    assert rel["release_git"] == head and rel["baseline"] is True and rel["health"] == "ok"
    assert schema_mod.validate_named(rel, SCHEMA_DIR, "release") == []
    on_disk = read_json(home / "outbox" / "release.json")
    assert on_disk == rel
    # 幂等
    rel2 = deploy_mod.init_release(home, repo, base_url="http://x", api_url="http://y")
    assert rel2 == rel


def test_init_release_health_failed_recorded(tmp_path, monkeypatch):
    home, _cfg, _state = loop_home(tmp_path)
    repo, _head, _dist = _repo(tmp_path)
    monkeypatch.setattr(deploy_mod, "health_ok", lambda *a, **k: (False, "front http://x/ 不可达"))
    rel = deploy_mod.init_release(home, repo, base_url="http://x", api_url="http://y")
    assert rel["health"] == "failed"


def test_deploy_web_success(tmp_path):
    home, _cfg, _state = loop_home(tmp_path)
    repo, head, dist = _repo(tmp_path)
    old_sha = sha256_tree(dist)
    old_release = {
        "schema_version": "1.0", "release_git": head, "built_at": "2026-12-16T21:00:00+08:00",
        "dist_sha256": old_sha, "deployed_components": ["web"], "services_restarted": [],
        "health": "ok", "baseline": True, "loop_run": "",
    }
    from loopctl.core import atomic_write_json
    atomic_write_json(home / "outbox" / "release.json", old_release)

    res = deploy_mod.deploy_web(
        home, repo, git_sha=head, prev_sha=head, components=["web"], run_id="run-001",
        base_url="http://x", api_url="http://y", now=datetime.fromisoformat("2026-12-16T22:10:00+08:00"),
        build_fn=_fake_build, health_fn=lambda *a, **k: (True, "ok"),
    )
    assert res["ok"] is True and res["release"]["loop_run"] == "run-001"
    assert res["release"]["release_git"] == head
    assert res["release"]["prev_dist_snapshot"] == res["snapshot"]
    assert (dist / "index.html").read_text(encoding="utf-8") == "new-dist\n"
    marker = read_json(dist / "loop-release.json")
    assert marker["release_git"] == head and marker["loop_run"] == "run-001"
    assert read_json(home / "outbox" / "release.json")["loop_run"] == "run-001"
    assert read_json(home / "state" / "prev_release.json") == old_release
    assert res["snapshot"] and (home / "state" / "dist-snapshots").is_dir()
    assert schema_mod.validate_named(res["release"], SCHEMA_DIR, "release") == []


def test_deploy_web_build_failure_restores_dist_and_release(tmp_path):
    home, _cfg, _state = loop_home(tmp_path)
    repo, head, dist = _repo(tmp_path)
    old_release = {
        "schema_version": "1.0", "release_git": head, "built_at": "2026-12-16T21:00:00+08:00",
        "dist_sha256": sha256_tree(dist), "deployed_components": ["web"], "services_restarted": [],
        "health": "ok", "baseline": True, "loop_run": "",
    }
    from loopctl.core import atomic_write_json
    atomic_write_json(home / "outbox" / "release.json", old_release)

    def bad_build(repo_root, timeout=600):
        (repo_root / "web" / "dist" / "index.html").write_text("broken\n", encoding="utf-8")
        return False, "npm ERR! build failed" + "x" * 300

    res = deploy_mod.deploy_web(
        home, repo, git_sha=head, prev_sha=head, components=["web"], run_id="run-002",
        build_fn=bad_build, health_fn=lambda *a, **k: (True, "ok"),
    )
    assert res["ok"] is False and res["rolled_back"] is True
    assert (dist / "index.html").read_text(encoding="utf-8") == "old-dist\n"
    assert read_json(home / "outbox" / "release.json") == old_release
    assert any("构建失败" in e for e in res["errors"])
    assert (home / "state" / "last_build.log").is_file()


def test_deploy_web_health_failure_restores(tmp_path):
    home, _cfg, _state = loop_home(tmp_path)
    repo, head, dist = _repo(tmp_path)
    res = deploy_mod.deploy_web(
        home, repo, git_sha=head, prev_sha=head, components=["web"], run_id="run-003",
        build_fn=_fake_build, health_fn=lambda *a, **k: (False, "health down"),
    )
    assert res["ok"] is False and res["rolled_back"] is True
    assert (dist / "index.html").read_text(encoding="utf-8") == "old-dist\n"
    assert not (dist / "loop-release.json").exists()
    assert not (home / "outbox" / "release.json").exists()
    assert any("健康检查失败" in e for e in res["errors"])


def test_deploy_web_rejects_unsupported_component(tmp_path):
    home, _cfg, _state = loop_home(tmp_path)
    repo, head, _dist = _repo(tmp_path)
    res = deploy_mod.deploy_web(home, repo, git_sha=head, prev_sha=head, components=["app"])
    assert res["ok"] is False
    assert any("不支持的组件" in e for e in res["errors"])


def test_deploy_web_rejects_head_mismatch(tmp_path):
    home, _cfg, _state = loop_home(tmp_path)
    repo, _head, _dist = _repo(tmp_path)
    res = deploy_mod.deploy_web(home, repo, git_sha="deadbeefdeadbeef", prev_sha="", components=["web"])
    assert res["ok"] is False and any("HEAD" in e for e in res["errors"])


def test_rollback_web_restores_dist_release_and_git(tmp_path):
    home, _cfg, _state = loop_home(tmp_path)
    repo, head, dist = _repo(tmp_path)
    old_release = {
        "schema_version": "1.0", "release_git": head, "built_at": "2026-12-16T21:00:00+08:00",
        "dist_sha256": sha256_tree(dist), "deployed_components": ["web"], "services_restarted": [],
        "health": "ok", "baseline": True, "loop_run": "",
    }
    snap = tmp_path / "snap"
    import shutil
    shutil.copytree(dist, snap)
    # 模拟已部署新版本 + 主树前进
    (dist / "index.html").write_text("new-dist\n", encoding="utf-8")
    (repo / "web" / "index.html").write_text("fixed\n", encoding="utf-8")
    from _loop_helpers import git_run
    git_run(repo, "add", "-A")
    git_run(repo, "commit", "-m", "fix")
    new_head = git_head(repo)
    assert new_head != head
    from loopctl.core import atomic_write_json
    atomic_write_json(home / "outbox" / "release.json", {**old_release, "release_git": new_head, "loop_run": "run-004"})
    atomic_write_json(home / "state" / "prev_release.json", old_release)

    res = deploy_mod.rollback_web(home, repo, snapshot=str(snap), prev_sha=head, prev_release=old_release, reset_git=True)
    assert res["ok"] is True and res["restored_dist"] is True and res["git_reset"] is True
    assert (dist / "index.html").read_text(encoding="utf-8") == "old-dist\n"
    assert read_json(home / "outbox" / "release.json") == old_release
    assert git_head(repo) == head
    assert (repo / "web" / "index.html").read_text(encoding="utf-8") == "<!doctype html>\n<title>loop</title>\n<main>v1</main>\n"


def test_rollback_web_reads_prev_release_when_unset(tmp_path):
    home, _cfg, _state = loop_home(tmp_path)
    repo, head, dist = _repo(tmp_path)
    snap = tmp_path / "snap"
    import shutil
    shutil.copytree(dist, snap)
    (dist / "index.html").write_text("new-dist\n", encoding="utf-8")
    old_release = {
        "schema_version": "1.0", "release_git": head, "built_at": "2026-12-16T21:00:00+08:00",
        "dist_sha256": sha256_tree(dist), "deployed_components": ["web"], "services_restarted": [],
        "health": "ok", "baseline": True, "loop_run": "",
    }
    from loopctl.core import atomic_write_json
    atomic_write_json(home / "state" / "prev_release.json", old_release)
    atomic_write_json(home / "outbox" / "release.json", {**old_release, "loop_run": "run-005"})
    res = deploy_mod.rollback_web(home, repo, snapshot=str(snap), prev_sha="", reset_git=False)
    assert res["ok"] is True
    assert read_json(home / "outbox" / "release.json") == old_release


def test_rollback_web_without_prev_release_deletes_release(tmp_path):
    home, _cfg, _state = loop_home(tmp_path)
    repo, head, _dist = _repo(tmp_path)
    from loopctl.core import atomic_write_json
    atomic_write_json(home / "outbox" / "release.json", {"schema_version": "1.0"})
    res = deploy_mod.rollback_web(home, repo, snapshot=None, prev_sha="", reset_git=False)
    assert res["ok"] is True
    assert not (home / "outbox" / "release.json").exists()
