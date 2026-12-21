# -*- coding: utf-8 -*-
"""双部署路径（systemd 生产路径 vs docker-compose）一致性离线守卫。

只解析仓库内清单文件，不需要 Docker daemon 或 systemd 运行时。
规范契约（systemd 为生产路径单一事实源）：
- 5 个常驻应用服务：api / worker / scheduler / sip / pbx-log-receiver；
  systemd unit 命名为 ippbx-test-<service>.service，compose 服务名为 <service>。
- compose 额外允许的基础设施/一次性任务：postgres、redis（对应宿主机 postgresql/redis）
  与 migrate（对应 scripts/deploy.sh 的 alembic + settings_api 迁移步骤）。
"""

from __future__ import annotations

import json
import re
import shlex
from collections import defaultdict
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
COMPOSE_PATH = ROOT / "docker-compose.yaml"
DOCKERFILE_PATH = ROOT / "Dockerfile"
DEPLOY_SCRIPT = ROOT / "scripts" / "deploy.sh"
SYSTEMD_DIR = ROOT / "scripts" / "systemd"
CI_WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"
BACKEND_CHECKS = ROOT / "scripts" / "ci" / "backend-checks.sh"
MANIFEST_CHECK_SCRIPT = ROOT / "scripts" / "ci" / "check-deploy-manifests.sh"

SYSTEMD_PREFIX = "ippbx-test-"
EXPECTED_APP_SERVICES = {"api", "worker", "scheduler", "sip", "pbx-log-receiver"}
COMPOSE_NON_SYSTEMD_SERVICES = {
    "postgres": "infra",
    "redis": "infra",
    "migrate": "one-shot-migration-job",
}
ENV_FILE_DEFAULT = "/etc/sysconfig/ippbx-test"
API_PORT = "8003"
PBX_LOG_RECEIVER_PORT = "5515"
METRICS_SNAPSHOT_DIR = "/opt/AutoTestForIPPBX/data/metrics"
TRACE_LOG_PATH = "/opt/AutoTestForIPPBX/data/logs/traces.jsonl"
WORKER_OBSERVABILITY_ENV = {
    "IPPBX_METRICS_SNAPSHOT_DIR": METRICS_SNAPSHOT_DIR,
    "IPPBX_TRACING_ENABLED": "true",
    "IPPBX_TRACE_LOG_PATH": TRACE_LOG_PATH,
}
API_OBSERVABILITY_ENV = {
    "IPPBX_METRICS_SNAPSHOT_DIR": METRICS_SNAPSHOT_DIR,
}

REQUIRED_COMPOSE_ENV = {
    "api": {
        "IPPBX_DATABASE_URL",
        "IPPBX_REDIS_URL",
        "IPPBX_CELERY_BROKER_URL",
        "IPPBX_CELERY_RESULT_BACKEND",
        "IPPBX_SIP_SOCKET_PATH",
        "IPPBX_SIP_REGISTRAR",
        "IPPBX_SIP_PASSWORD",
        "IPPBX_METRICS_SNAPSHOT_DIR",
        "TZ",
    },
    "worker": {
        "IPPBX_DATABASE_URL",
        "IPPBX_REDIS_URL",
        "IPPBX_CELERY_BROKER_URL",
        "IPPBX_CELERY_RESULT_BACKEND",
        "IPPBX_SIP_SOCKET_PATH",
        "IPPBX_SIP_REGISTRAR",
        "IPPBX_SIP_PASSWORD",
        "IPPBX_METRICS_SNAPSHOT_DIR",
        "IPPBX_TRACING_ENABLED",
        "IPPBX_TRACE_LOG_PATH",
        "TZ",
    },
    "scheduler": {
        "IPPBX_DATABASE_URL",
        "IPPBX_REDIS_URL",
        "IPPBX_CELERY_BROKER_URL",
        "IPPBX_CELERY_RESULT_BACKEND",
        "TZ",
    },
    "sip": {
        "IPPBX_DATABASE_URL",
        "IPPBX_REDIS_URL",
        "IPPBX_SIP_SOCKET_PATH",
        "IPPBX_SIP_REGISTRAR",
        "IPPBX_SIP_PASSWORD",
        "TZ",
    },
    "pbx-log-receiver": {
        "IPPBX_DATABASE_URL",
        "IPPBX_REDIS_URL",
        "IPPBX_PBX_LOG_RECEIVER_HOST",
        "IPPBX_PBX_LOG_RECEIVER_PORT",
        "TZ",
    },
}


def _load_compose() -> dict:
    return yaml.safe_load(COMPOSE_PATH.read_text(encoding="utf-8"))


def _parse_systemd_unit(path: Path) -> dict[str, dict[str, list[str]]]:
    sections: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    current: str | None = None
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("[") and line.endswith("]"):
            current = line[1:-1]
            continue
        if current is None:
            raise AssertionError(f"{path.name}: key outside section: {raw}")
        key, sep, value = line.partition("=")
        if not sep:
            raise AssertionError(f"{path.name}: malformed line: {raw}")
        sections[current][key.strip()].append(value.strip())
    return sections


def _first(unit: dict, section: str, key: str) -> str:
    values = unit.get(section, {}).get(key)
    if not values:
        raise AssertionError(f"missing [{section}] {key}")
    return values[0]


def _unit_env(unit: dict) -> dict[str, str]:
    result: dict[str, str] = {}
    for entry in unit.get("Service", {}).get("Environment", []):
        token = entry.strip().strip('"')
        key, sep, value = token.partition("=")
        if sep:
            result[key] = value
    return result


def _normalize_command(argv: list[str] | str) -> list[str]:
    tokens = shlex.split(argv) if isinstance(argv, str) else list(argv)
    if not tokens:
        raise AssertionError("empty command")
    tokens[0] = Path(tokens[0]).name
    return tokens


def _units_by_service() -> dict[str, dict]:
    result = {}
    for path in sorted(SYSTEMD_DIR.glob("*.service")):
        service = path.stem.removeprefix(SYSTEMD_PREFIX)
        result[service] = _parse_systemd_unit(path)
    return result


def find_manifest_drift(compose_services: set[str], unit_names: set[str]) -> dict[str, list[str]]:
    """返回 compose 应用服务与 systemd unit（去前缀）之间的双向差集。"""
    compose_app = set(compose_services) - set(COMPOSE_NON_SYSTEMD_SERVICES)
    units = {name.removeprefix(SYSTEMD_PREFIX).removesuffix(".service") for name in unit_names}
    return {
        "compose_only": sorted(compose_app - units),
        "systemd_only": sorted(units - compose_app),
    }


def test_service_sets_match_between_compose_and_systemd():
    compose = _load_compose()
    compose_services = set(compose["services"])
    unit_names = {path.name for path in SYSTEMD_DIR.glob("*.service")}

    assert set(COMPOSE_NON_SYSTEMD_SERVICES) <= compose_services
    assert find_manifest_drift(compose_services, unit_names) == {
        "compose_only": [],
        "systemd_only": [],
    }
    assert _units_by_service().keys() == EXPECTED_APP_SERVICES
    assert compose_services - set(COMPOSE_NON_SYSTEMD_SERVICES) == EXPECTED_APP_SERVICES
    assert {
        path.stem.removeprefix(SYSTEMD_PREFIX) for path in SYSTEMD_DIR.glob("*.service")
    } == EXPECTED_APP_SERVICES


def test_new_service_added_to_one_manifest_is_detected():
    compose = _load_compose()
    compose_services = set(compose["services"])
    unit_names = {path.name for path in SYSTEMD_DIR.glob("*.service")}

    compose_drift = find_manifest_drift(compose_services | {"new-service"}, unit_names)
    assert compose_drift == {"compose_only": ["new-service"], "systemd_only": []}

    systemd_drift = find_manifest_drift(
        compose_services, unit_names | {"ippbx-test-new-service.service"}
    )
    assert systemd_drift == {"compose_only": [], "systemd_only": ["new-service"]}


def test_compose_services_define_required_env_and_shared_backends():
    compose = _load_compose()
    for service, required_keys in REQUIRED_COMPOSE_ENV.items():
        env = compose["services"][service].get("environment") or {}
        assert required_keys <= set(env), f"{service} missing env keys: {required_keys - set(env)}"
        assert env["TZ"] == "Asia/Shanghai"
        assert env["IPPBX_DATABASE_URL"].endswith("@postgres:5432/ippbx_test")
        assert env["IPPBX_REDIS_URL"] == "redis://redis:6379/0"
        if "IPPBX_CELERY_BROKER_URL" in required_keys:
            assert env["IPPBX_CELERY_BROKER_URL"] == "redis://redis:6379/1"
            assert env["IPPBX_CELERY_RESULT_BACKEND"] == "redis://redis:6379/2"


def test_systemd_units_share_env_file_and_runtime_layout():
    deploy_text = DEPLOY_SCRIPT.read_text(encoding="utf-8")
    match = re.search(r'ENV_FILE="\$\{IPPBX_ENV_FILE:-([^}]+)\}"', deploy_text)
    assert match and match.group(1) == ENV_FILE_DEFAULT
    assert 'source "$ENV_FILE"' in deploy_text

    for service, unit in _units_by_service().items():
        assert _first(unit, "Service", "EnvironmentFile") == ENV_FILE_DEFAULT, service
        assert _first(unit, "Service", "WorkingDirectory") == "/opt/AutoTestForIPPBX", service
        assert _first(unit, "Service", "User") == "ippbx", service
        assert _first(unit, "Service", "Group") == "ippbx", service
        assert _first(unit, "Service", "Restart") == "always", service
        env = _unit_env(unit)
        assert set(env) >= {"PATH", "PYTHONPATH", "PGSSLMODE"}, service
        assert "/opt/AutoTestForIPPBX/venv/bin" in env["PATH"], service
        assert env["PYTHONPATH"] == "/opt/AutoTestForIPPBX", service
        assert env["PGSSLMODE"] == "disable", service


def test_observability_env_defaults_align_between_systemd_and_compose():
    """API/worker 默认注入快照目录，worker 默认注入 trace 输出；其他服务不误注入。"""
    units = _units_by_service()
    compose = _load_compose()

    worker_unit = units["worker"]
    worker_env = _unit_env(worker_unit)
    assert WORKER_OBSERVABILITY_ENV.items() <= worker_env.items()
    api_unit = units["api"]
    api_env = _unit_env(api_unit)
    assert API_OBSERVABILITY_ENV.items() <= api_env.items()

    # 默认值必须在 EnvironmentFile 之前，允许 /etc/sysconfig/ippbx-test 覆盖。
    all_expected_env = {**WORKER_OBSERVABILITY_ENV, **API_OBSERVABILITY_ENV}
    for service, expected in (
        ("worker", WORKER_OBSERVABILITY_ENV),
        ("api", API_OBSERVABILITY_ENV),
    ):
        lines = [
            line.strip()
            for line in (SYSTEMD_DIR / f"{SYSTEMD_PREFIX}{service}.service")
            .read_text(encoding="utf-8")
            .splitlines()
            if line.strip()
        ]
        env_file_idx = next(i for i, line in enumerate(lines) if line.startswith("EnvironmentFile="))
        observed: dict[str, tuple[int, str]] = {}
        for idx, line in enumerate(lines[:env_file_idx]):
            if not line.startswith("Environment="):
                continue
            token = line.partition("=")[2].strip().strip('"')
            key, sep, value = token.partition("=")
            if sep:
                observed[key] = (idx, value)
        for key in expected:
            assert key in observed, f"{service} missing Environment {key} before EnvironmentFile"
            assert observed[key][1] == all_expected_env[key], f"{service} {key} value drift"

    worker_compose_env = compose["services"]["worker"]["environment"]
    for key, value in WORKER_OBSERVABILITY_ENV.items():
        assert str(worker_compose_env[key]) == value
    api_compose_env = compose["services"]["api"]["environment"]
    for key, value in API_OBSERVABILITY_ENV.items():
        assert str(api_compose_env[key]) == value

    for service in ("scheduler", "sip", "pbx-log-receiver"):
        env = _unit_env(units[service])
        assert not (set(WORKER_OBSERVABILITY_ENV) | set(API_OBSERVABILITY_ENV)) & set(env), service
        compose_env = compose["services"][service].get("environment") or {}
        assert not (set(WORKER_OBSERVABILITY_ENV) | set(API_OBSERVABILITY_ENV)) & set(compose_env), service
    migrate_env = compose["services"]["migrate"].get("environment") or {}
    assert not (set(WORKER_OBSERVABILITY_ENV) | set(API_OBSERVABILITY_ENV)) & set(migrate_env)


def test_commands_align_between_systemd_compose_and_dockerfile():
    compose = _load_compose()
    units = _units_by_service()
    for service in sorted(EXPECTED_APP_SERVICES):
        unit_cmd = _normalize_command(_first(units[service], "Service", "ExecStart"))
        compose_cmd = _normalize_command(compose["services"][service]["command"])
        assert unit_cmd == compose_cmd, service
    assert _normalize_command(_first(units["api"], "Service", "ExecStart"))[0] == "uvicorn"
    assert "beat" in _normalize_command(_first(units["scheduler"], "Service", "ExecStart"))
    assert "worker" in _normalize_command(_first(units["worker"], "Service", "ExecStart"))

    dockerfile_text = DOCKERFILE_PATH.read_text(encoding="utf-8")
    cmd_match = re.search(r"^CMD\s+(\[.*\])\s*$", dockerfile_text, re.MULTILINE)
    assert cmd_match, "Dockerfile CMD not found"
    assert _normalize_command(json.loads(cmd_match.group(1))) == _normalize_command(
        compose["services"]["api"]["command"]
    )


def test_api_port_and_healthcheck_contract_is_consistent():
    compose = _load_compose()
    api = compose["services"]["api"]
    assert f"127.0.0.1:{API_PORT}:{API_PORT}" in api["ports"]
    health_cmd = " ".join(api["healthcheck"]["test"])
    assert f"http://localhost:{API_PORT}/health" in health_cmd

    api_unit_exec = _first(_units_by_service()["api"], "Service", "ExecStart")
    assert "--port" in api_unit_exec and API_PORT in api_unit_exec
    assert "--host 0.0.0.0" in api_unit_exec

    dockerfile_text = DOCKERFILE_PATH.read_text(encoding="utf-8")
    assert f"EXPOSE {API_PORT}" in dockerfile_text
    assert re.search(
        rf"HEALTHCHECK[^\n]*\n\s*CMD curl -f http://localhost:{API_PORT}/health",
        dockerfile_text,
    )

    deploy_text = DEPLOY_SCRIPT.read_text(encoding="utf-8")
    assert f"http://localhost:{API_PORT}/health" in deploy_text

    nginx_text = (ROOT / "scripts" / "nginx.conf").read_text(encoding="utf-8")
    assert f"server 127.0.0.1:{API_PORT};" in nginx_text


def test_pbx_log_receiver_port_and_command_align():
    compose = _load_compose()
    receiver = compose["services"]["pbx-log-receiver"]
    assert receiver["environment"]["IPPBX_PBX_LOG_RECEIVER_PORT"] == PBX_LOG_RECEIVER_PORT
    assert receiver["environment"]["IPPBX_PBX_LOG_RECEIVER_HOST"] == "0.0.0.0"
    assert any(f"{PBX_LOG_RECEIVER_PORT}/udp" in port for port in receiver["ports"])

    receiver_unit = _units_by_service()["pbx-log-receiver"]
    env = _unit_env(receiver_unit)
    assert env["IPPBX_PBX_LOG_RECEIVER_PORT"] == PBX_LOG_RECEIVER_PORT
    assert env["IPPBX_PBX_LOG_RECEIVER_HOST"] == "0.0.0.0"
    assert _normalize_command(_first(receiver_unit, "Service", "ExecStart")) == [
        "python",
        "-m",
        "app.services.pbx_log.receiver",
    ]

    config_text = (ROOT / "app" / "config.py").read_text(encoding="utf-8")
    port_match = re.search(r"^\s*pbx_log_receiver_port:\s*int\s*=\s*(\d+)", config_text, re.M)
    assert port_match and port_match.group(1) == PBX_LOG_RECEIVER_PORT


def test_migration_flow_is_consistent_between_deploy_and_compose():
    deploy_text = DEPLOY_SCRIPT.read_text(encoding="utf-8")
    assert "alembic upgrade head" in deploy_text
    assert "python -m app.api.settings_api --apply" in deploy_text

    compose = _load_compose()
    migrate = compose["services"]["migrate"]
    migrate_cmd = " ".join(migrate["command"])
    assert "alembic upgrade head" in migrate_cmd
    assert "python -m app.api.settings_api --apply" in migrate_cmd
    assert migrate["restart"] == "no"
    assert migrate["depends_on"]["postgres"]["condition"] == "service_healthy"

    for service in EXPECTED_APP_SERVICES:
        depends = compose["services"][service].get("depends_on", {})
        assert depends.get("migrate", {}).get("condition") == "service_completed_successfully", service

    ci_text = CI_WORKFLOW.read_text(encoding="utf-8")
    assert "alembic upgrade head" in ci_text


def test_deploy_script_derives_services_from_systemd_directory():
    deploy_text = DEPLOY_SCRIPT.read_text(encoding="utf-8")
    assert "basename -s .service scripts/systemd/*.service" in deploy_text
    assert 'sudo systemctl enable "${SERVICES[@]}"' in deploy_text
    assert 'sudo systemctl restart "${SERVICES[@]}"' in deploy_text
    assert 'for svc in "${SERVICES[@]}"; do' in deploy_text
    assert not re.search(r"systemctl\s+(?:enable|restart|start)\s+ippbx-test-", deploy_text)


def test_ci_wires_deploy_manifest_check_without_docker():
    assert MANIFEST_CHECK_SCRIPT.is_file()
    check_script = MANIFEST_CHECK_SCRIPT.read_text(encoding="utf-8")
    assert "tests/scripts/test_deploy_manifest.py" in check_script
    assert "scripts/ci/check-deploy-manifests.sh" in CI_WORKFLOW.read_text(encoding="utf-8")


def test_install_script_derives_services_from_systemd_directory():
    """install.sh 不得硬编码部分服务清单导致新增 unit 漏装/漏启。"""
    install_text = (ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
    assert "basename -s .service" in install_text
    assert 'systemctl enable "${SERVICES[@]}"' in install_text
    assert 'systemctl start "${SERVICES[@]}"' in install_text
    command_lines = [
        line.strip()
        for line in install_text.splitlines()
        if line.strip() and not line.strip().startswith(("#", "echo"))
    ]
    assert not any(
        re.match(r"systemctl\s+(?:enable|start|restart)\s+ippbx-test-", line)
        for line in command_lines
    )
    assert "scripts/ci/check-deploy-manifests.sh" in BACKEND_CHECKS.read_text(encoding="utf-8")
