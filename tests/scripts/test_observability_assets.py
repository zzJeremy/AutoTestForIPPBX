"""可观测性部署资产离线契约测试（YAML/JSON 解析，无网络/无 Docker）。"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from app.core.tracing import DEFAULT_TRACE_FILENAME

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
OBS_DIR = ROOT / "deploy" / "observability"
PROMETHEUS_PATH = OBS_DIR / "prometheus.yml"
DASHBOARD_PATH = OBS_DIR / "grafana-dashboard.json"
LOKI_PATH = OBS_DIR / "loki-config.yml"
PROMTAIL_PATH = OBS_DIR / "promtail-config.yml"
README_PATH = OBS_DIR / "README.md"
DESIGN_PATH = ROOT / "docs" / "design" / "observability-deployment.md"
COMPOSE_PATH = OBS_DIR / "docker-compose.observability.yml"
DATASOURCES_PATH = (
    OBS_DIR / "grafana" / "provisioning" / "datasources" / "prometheus.yml"
)
DASHBOARDS_PROVIDER_PATH = (
    OBS_DIR / "grafana" / "provisioning" / "dashboards" / "dashboards.yml"
)
DASHBOARD_LINK_PATH = (
    OBS_DIR / "grafana" / "provisioning" / "dashboards" / "ippbx-dashboard.json"
)
SCRIPT_PATH = ROOT / "scripts" / "observability_up.sh"


def _load_yaml(path: Path) -> dict:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict), f"{path.name} must parse to a mapping"
    return data


def _all_dashboard_expressions(dashboard: dict) -> list[str]:
    expressions: list[str] = []
    for panel in dashboard["panels"]:
        for target in panel.get("targets", []):
            expr = target.get("expr")
            if isinstance(expr, str):
                expressions.append(expr)
    return expressions


def _promtail_paths(promtail: dict) -> list[str]:
    paths: list[str] = []
    for job in promtail.get("scrape_configs", []):
        for static in job.get("static_configs", []):
            labels = static.get("labels", {})
            path = labels.get("__path__")
            if isinstance(path, str):
                paths.append(path)
    return paths


def test_prometheus_config_scrapes_api_metrics_on_8003():
    config = _load_yaml(PROMETHEUS_PATH)
    global_config = config.get("global", {})
    assert global_config["scrape_interval"] == "15s"
    assert global_config["scrape_timeout"] == "5s"

    scrapes = config["scrape_configs"]
    assert isinstance(scrapes, list) and scrapes
    api_jobs = [job for job in scrapes if job.get("job_name") == "ippbx-api"]
    assert len(api_jobs) == 1
    job = api_jobs[0]
    assert job["metrics_path"] == "/metrics"
    assert job.get("scheme", "http") == "http"
    assert job["scrape_interval"] == "15s"

    targets: list[str] = []
    labels: dict[str, str] = {}
    for static in job["static_configs"]:
        targets.extend(static["targets"])
        labels.update(static.get("labels", {}))
    assert "127.0.0.1:8003" in targets
    assert any(target.endswith(":8003") for target in targets)
    assert labels.get("service") == "ippbx-api"
    assert labels.get("component") == "api"


def test_grafana_dashboard_structure_templating_and_required_panels():
    dashboard = json.loads(DASHBOARD_PATH.read_text(encoding="utf-8"))
    assert isinstance(dashboard, dict)
    assert dashboard["uid"] == "ippbx-observability"
    assert isinstance(dashboard["title"], str) and dashboard["title"]
    assert isinstance(dashboard["schemaVersion"], int) and dashboard["schemaVersion"] >= 30
    assert isinstance(dashboard["version"], int)
    assert isinstance(dashboard["panels"], list) and len(dashboard["panels"]) >= 7

    variables = dashboard["templating"]["list"]
    ds_vars = [item for item in variables if item.get("name") == "DS_PROMETHEUS"]
    assert len(ds_vars) == 1
    assert ds_vars[0]["type"] == "datasource"
    assert ds_vars[0]["query"] == "prometheus"

    panel_ids: set[int] = set()
    titles: list[str] = []
    for panel in dashboard["panels"]:
        assert isinstance(panel.get("id"), int)
        assert panel["id"] not in panel_ids
        panel_ids.add(panel["id"])
        assert isinstance(panel.get("title"), str) and panel["title"]
        titles.append(panel["title"])
        assert panel.get("type") in {"timeseries", "stat", "gauge", "bargauge", "table"}
        grid = panel["gridPos"]
        assert {"h", "w", "x", "y"} <= set(grid)
        assert panel.get("datasource", {}).get("uid") == "${DS_PROMETHEUS}"
        targets = panel.get("targets", [])
        assert targets, f"panel {panel['title']} has no targets"
        ref_ids = set()
        for target in targets:
            assert target.get("datasource", {}).get("uid") == "${DS_PROMETHEUS}"
            assert isinstance(target.get("expr"), str) and target["expr"].strip()
            assert isinstance(target.get("refId"), str) and target["refId"]
            ref_ids.add(target["refId"])
        assert len(ref_ids) == len(targets)

    lowered_titles = [title.lower() for title in titles]
    assert any("http requests" in title for title in lowered_titles)
    assert any("latency" in title and "p95" in title for title in lowered_titles)
    assert any("error rate" in title for title in lowered_titles)
    assert any("in-flight" in title for title in lowered_titles)
    assert any("execution cases" in title and "status" in title for title in lowered_titles)
    assert any("executions" in title and "status" in title for title in lowered_titles)
    assert any("uptime" in title and "rss" in title for title in lowered_titles)

    expressions = _all_dashboard_expressions(dashboard)
    joined = "\n".join(expressions)
    assert "rate(ippbx_http_requests_total" in joined
    assert "histogram_quantile(0.95" in joined
    assert "ippbx_http_request_duration_seconds_bucket" in joined
    assert 'ippbx_http_requests_total{status=~"5.."}' in joined
    assert "ippbx_http_requests_in_flight" in joined
    assert "sum by (status) (increase(ippbx_execution_cases_total" in joined
    assert "sum by (status) (increase(ippbx_executions_total" in joined
    assert "ippbx_process_uptime_seconds" in joined
    assert "process_resident_memory_bytes" in joined


def test_loki_config_is_local_filesystem_single_binary_with_retention():
    config = _load_yaml(LOKI_PATH)
    assert config["auth_enabled"] is False
    assert config["server"]["http_listen_address"] == "127.0.0.1"
    assert config["server"]["http_listen_port"] == 3100
    assert config["server"]["grpc_listen_address"] == "127.0.0.1"
    assert config["server"]["grpc_listen_port"] == 9096
    assert config["common"]["storage"]["filesystem"]["chunks_directory"] == "/loki/chunks"
    assert config["common"]["replication_factor"] == 1

    schemas = config["schema_config"]["configs"]
    assert schemas
    schema = schemas[0]
    assert schema["store"] == "tsdb"
    assert schema["object_store"] == "filesystem"
    assert schema["schema"] == "v13"
    assert schema["index"]["period"] == "24h"

    assert config["limits_config"]["retention_period"] == "168h"
    compactor = config["compactor"]
    assert compactor["retention_enabled"] is True
    assert compactor["delete_request_store"] == "filesystem"


def test_promtail_config_pushes_to_loki_and_matches_trace_default_path():
    config = _load_yaml(PROMTAIL_PATH)
    assert config["server"]["http_listen_address"] == "127.0.0.1"
    assert config["server"]["http_listen_port"] == 9080
    assert config["server"]["grpc_listen_address"] == "127.0.0.1"
    assert config["server"]["grpc_listen_port"] == 0
    clients = config["clients"]
    assert clients and any(
        client.get("url") == "http://127.0.0.1:3100/loki/api/v1/push"
        for client in clients
    )
    assert config["positions"]["filename"]

    paths = _promtail_paths(config)
    expected_trace_path = f"/opt/AutoTestForIPPBX/{DEFAULT_TRACE_FILENAME}"
    assert DEFAULT_TRACE_FILENAME == "data/logs/traces.jsonl"
    assert expected_trace_path in paths
    assert any(path.endswith("/data/logs/app.log*") for path in paths)

    job_labels = {}
    for job in config["scrape_configs"]:
        for static in job["static_configs"]:
            labels = static.get("labels", {})
            job_labels[job["job_name"]] = labels
    assert job_labels["ippbx-traces"]["log_type"] == "trace"
    assert job_labels["ippbx-app-logs"]["log_type"] == "app"
    for labels in job_labels.values():
        assert labels["job"] == "ippbx"
        assert labels["service"] == "ippbx-api"


def test_promtail_traces_job_json_pipeline_and_bounded_labels():
    config = _load_yaml(PROMTAIL_PATH)
    jobs = {job["job_name"]: job for job in config["scrape_configs"]}

    traces_job = jobs["ippbx-traces"]
    stages = traces_job.get("pipeline_stages")
    assert isinstance(stages, list) and stages, "traces job must define pipeline_stages"

    json_stage_indexes = [
        index
        for index, stage in enumerate(stages)
        if isinstance(stage, dict) and "json" in stage
    ]
    assert len(json_stage_indexes) == 1, "traces job needs exactly one json stage"
    json_stage = stages[json_stage_indexes[0]]["json"]
    assert isinstance(json_stage, dict)
    # 残缺/半行 JSON 不得被丢弃，保持原样转发。
    assert json_stage.get("drop_malformed") is False

    expressions = json_stage.get("expressions")
    assert isinstance(expressions, dict)
    assert expressions["span_name"] == "name"
    assert expressions["span_status"] == "status"
    assert expressions["duration_ms"] == "duration_ms"
    assert expressions["trace_id"] == "trace_id"
    assert expressions["span_id"] == "span_id"
    assert expressions["error_message"] == "error_message"

    label_stage_indexes = [
        index
        for index, stage in enumerate(stages)
        if isinstance(stage, dict) and "labels" in stage
    ]
    assert len(label_stage_indexes) == 1, "traces job needs exactly one labels stage"
    assert json_stage_indexes[0] < label_stage_indexes[0]
    labels_stage = stages[label_stage_indexes[0]]["labels"]
    assert isinstance(labels_stage, dict)
    # 仅提升有界/低基数字段；标签必须来自已解析字段。
    assert set(labels_stage) == {"span_name", "span_status"}
    assert set(labels_stage) <= set(expressions)

    # 无界或可能含自由文本/敏感信息的字段禁止作为 Loki 标签。
    unbounded_fields = {
        "trace_id",
        "span_id",
        "parent_span_id",
        "error_message",
        "attributes",
        "duration_ms",
        "start_time_unix_nano",
        "end_time_unix_nano",
        "service.name",
    }
    for job in jobs.values():
        for stage in job.get("pipeline_stages") or []:
            if isinstance(stage, dict) and "labels" in stage:
                configured = stage["labels"]
                keys = set(configured) if isinstance(configured, dict) else set(configured or [])
                assert not (keys & unbounded_fields), (
                    f"unbounded field promoted to Loki label in {job['job_name']}: "
                    f"{sorted(keys & unbounded_fields)}"
                )
        for static in job.get("static_configs", []):
            assert not (set(static.get("labels", {})) & unbounded_fields)

    # 应用日志为纯文本，保持不加 JSON pipeline_stages。
    assert not jobs["ippbx-app-logs"].get("pipeline_stages")


def test_readme_and_design_doc_cover_env_vars_security_and_limitations():
    assert README_PATH.is_file()
    assert DESIGN_PATH.is_file()
    readme = README_PATH.read_text(encoding="utf-8")
    design = DESIGN_PATH.read_text(encoding="utf-8")

    for text_name, text, required in (
        (
            "README",
            readme,
            (
                "8003",
                "/metrics",
                "IPPBX_METRICS_PUBLIC",
                "IPPBX_METRICS_SNAPSHOT_DIR",
                "IPPBX_OTLP_METRICS_ENABLED",
                "IPPBX_OTLP_METRICS_ENDPOINT",
                "IPPBX_OTLP_SERVICE_NAME",
                "IPPBX_OTLP_METRICS_INTERVAL",
                "IPPBX_OTLP_EXPORT_TIMEOUT",
                "IPPBX_OTLP_HEADERS",
                "data/logs/traces.jsonl",
                "span_name",
                "span_status",
                "drop_malformed",
                "3100",
                "4318",
            ),
        ),
        (
            "DESIGN",
            design,
            (
                "IPPBX_METRICS_PUBLIC=false",
                "IPPBX_METRICS_SNAPSHOT_DIR",
                "IPPBX_OTLP_METRICS_ENABLED",
                "IPPBX_OTLP_METRICS_ENDPOINT",
                "IPPBX_OTLP_SERVICE_NAME",
                "IPPBX_OTLP_METRICS_INTERVAL",
                "IPPBX_OTLP_EXPORT_TIMEOUT",
                "IPPBX_OTLP_HEADERS",
                "IPPBX_TRACING_ENABLED",
                "IPPBX_OTLP_TRACES_ENDPOINT",
                "IPPBX_TRACE_LOG_PATH",
                "aggregationTemporality=1",
                "CUMULATIVE",
                "explicitBounds",
                "bucketCounts",
                "service.name",
                "data/logs/traces.jsonl",
                "process_resident_memory_bytes",
                "168h",
                "OTLP Logs",
                "gRPC",
                "进程内",
                "in_flight",
                "Bearer <token>",
                "历史累积",
                "http_listen_address",
                "IPPBX_OTLP_GRPC_TLS_RELOAD_SECONDS",
                "IPPBX_OTLP_GRPC_RETRY_DEADLINE_SECONDS",
                "IPPBX_OTLP_GRPC_RETRY_JITTER",
                "IPPBX_OTLP_GRPC_PARTIAL_SPLIT_DEPTH",
                "span_name",
                "span_status",
                "drop_malformed",
            ),
        ),
    ):
        missing = [token for token in required if token not in text]
        assert not missing, f"{text_name} missing required content: {missing}"


def test_observability_assets_and_docs_contain_no_real_secrets():
    asset_texts = {
        path.name: path.read_text(encoding="utf-8")
        for path in (PROMETHEUS_PATH, DASHBOARD_PATH, LOKI_PATH, PROMTAIL_PATH)
    }
    for name, text in asset_texts.items():
        assert "Authorization" not in text, f"{name} must not embed auth headers"
        assert not re.search(
            r"(?i)(password|passwd|secret|api[_-]?key|access[_-]?token)\s*[:=]\s*['\"]?"
            r"[A-Za-z0-9._~+/=-]{4,}",
            text,
        ), f"{name} looks like it contains a literal credential"
        assert not re.search(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}", text)

    docs_text = README_PATH.read_text(encoding="utf-8") + "\n" + DESIGN_PATH.read_text(
        encoding="utf-8"
    )
    assert ("BEGIN " + "PRIVATE KEY") not in docs_text
    assert ("BEGIN RSA " + "PRIVATE KEY") not in docs_text
    assert not re.search(r"(?i)\bBearer\s+(?!<token>|\$\{|\*{3}|token\b)[A-Za-z0-9._~+/=-]{12,}", docs_text)
    # 文档里的凭据只允许占位符/环境变量名，不允许形如 password=真实值 的赋值。
    assert not re.search(
        r"(?i)\b(password|passwd|secret|token)\s*=\s*"
        r"(?!\$|<|\*{3}|true\b|false\b|\"|\')[A-Za-z0-9._~+/=-]{8,}",
        docs_text,
    )
    assert "IPPBX_OTLP_HEADERS" in docs_text
    assert "脱敏" in docs_text


def _service_depends(service: dict) -> set[str]:
    depends = service.get("depends_on") or []
    if isinstance(depends, dict):
        return set(depends)
    return set(depends)


def test_observability_compose_stack_services_network_volumes_and_healthchecks():
    compose = _load_yaml(COMPOSE_PATH)
    assert compose.get("name") == "ippbx-observability"
    services = compose["services"]
    assert set(services) == {"prometheus", "grafana", "loki", "promtail"}

    for name, service in services.items():
        image = service["image"]
        assert re.search(r":v?\d+\.\d+\.\d+$", image), f"{name} image must pin a version: {image}"
        assert not image.endswith(":latest")
        assert service.get("network_mode") == "host", f"{name} must use host network"
        assert service.get("container_name") == f"${{OBS_CONTAINER_PREFIX:-ippbx}}-{name}"
        assert not service.get("ports"), f"{name} host network must not declare ports"
        assert not service.get("privileged")
        healthcheck = service.get("healthcheck") or {}
        assert healthcheck.get("test"), f"{name} missing healthcheck"
        assert isinstance(healthcheck.get("interval"), str)

    prometheus = services["prometheus"]
    assert "--config.file=/etc/prometheus/prometheus.yml" in prometheus["command"]
    assert "--web.listen-address=127.0.0.1:9090" in prometheus["command"]
    assert any(
        arg.startswith("--storage.tsdb.retention.time=") for arg in prometheus["command"]
    )
    prom_volumes = prometheus["volumes"]
    assert "./prometheus.yml:/etc/prometheus/prometheus.yml:ro" in prom_volumes
    assert "prometheus_data:/prometheus" in prom_volumes
    assert "9090/-/healthy" in " ".join(prometheus["healthcheck"]["test"])

    grafana = services["grafana"]
    assert "prometheus" in _service_depends(grafana)
    grafana_env = grafana["environment"]
    assert grafana_env["GF_SECURITY_ADMIN_PASSWORD"].startswith(
        "${GRAFANA_ADMIN_PASSWORD:?"
    )
    assert grafana_env["GF_SERVER_HTTP_ADDR"] == "127.0.0.1"
    assert grafana_env["GF_SERVER_HTTP_PORT"] == "${GRAFANA_HTTP_PORT:-3000}"
    assert str(grafana_env["GF_AUTH_ANONYMOUS_ENABLED"]).lower() == "false"
    grafana_volumes = grafana["volumes"]
    assert (
        "./grafana/provisioning/datasources:/etc/grafana/provisioning/datasources:ro"
        in grafana_volumes
    )
    assert (
        "./grafana/provisioning/dashboards/dashboards.yml:"
        "/etc/grafana/provisioning/dashboards/dashboards.yml:ro"
        in grafana_volumes
    )
    assert (
        "./grafana-dashboard.json:/var/lib/grafana/dashboards/ippbx-dashboard.json:ro"
        in grafana_volumes
    )
    assert "grafana_data:/var/lib/grafana" in grafana_volumes
    assert (
        "127.0.0.1:${GRAFANA_HTTP_PORT:-3000}/api/health"
        in " ".join(grafana["healthcheck"]["test"])
    )

    loki = services["loki"]
    assert "-config.file=/etc/loki/local-config.yaml" in loki["command"]
    assert "./loki-config.yml:/etc/loki/local-config.yaml:ro" in loki["volumes"]
    assert "loki_data:/loki" in loki["volumes"]
    assert "3100/ready" in " ".join(loki["healthcheck"]["test"])

    promtail = services["promtail"]
    assert "loki" in _service_depends(promtail)
    assert "-config.file=/etc/promtail/config.yml" in promtail["command"]
    assert "./promtail-config.yml:/etc/promtail/config.yml:ro" in promtail["volumes"]
    assert (
        "/opt/AutoTestForIPPBX/data/logs:/opt/AutoTestForIPPBX/data/logs:ro"
        in promtail["volumes"]
    )
    assert "9080/ready" in " ".join(promtail["healthcheck"]["test"])

    assert set(compose["volumes"]) >= {"prometheus_data", "grafana_data", "loki_data"}


def test_grafana_provisioning_datasources_and_dashboard_provider_match_stack():
    datasources = _load_yaml(DATASOURCES_PATH)
    assert datasources["apiVersion"] == 1
    by_type = {ds["type"]: ds for ds in datasources["datasources"]}
    prom = by_type["prometheus"]
    assert prom["name"] == "Prometheus"
    assert prom["uid"] == "prometheus"
    assert prom["access"] == "proxy"
    assert prom["url"] == "http://127.0.0.1:9090"
    assert prom["isDefault"] is True
    assert prom["editable"] is False

    loki = by_type["loki"]
    assert loki["uid"] == "loki"
    assert loki["url"] == "http://127.0.0.1:3100"
    assert loki["access"] == "proxy"
    assert loki["editable"] is False

    provider = _load_yaml(DASHBOARDS_PROVIDER_PATH)
    assert provider["apiVersion"] == 1
    providers = provider["providers"]
    assert len(providers) == 1
    entry = providers[0]
    assert entry["type"] == "file"
    assert entry["allowUiUpdates"] is False
    assert entry["disableDeletion"] is True
    assert entry["options"]["path"] == "/var/lib/grafana/dashboards"

    dashboard = json.loads(DASHBOARD_PATH.read_text(encoding="utf-8"))
    assert dashboard["uid"] == "ippbx-observability"
    assert DASHBOARD_LINK_PATH.is_symlink()
    assert DASHBOARD_LINK_PATH.resolve() == DASHBOARD_PATH.resolve()

    compose = _load_yaml(COMPOSE_PATH)
    grafana = compose["services"]["grafana"]
    assert (
        f"./grafana-dashboard.json:{entry['options']['path']}/ippbx-dashboard.json:ro"
        in grafana["volumes"]
    )

    # 数据源 URL 端口与栈内服务监听端口一致（host network 下共用 127.0.0.1）。
    prom_address = next(
        arg.split("=", 1)[1]
        for arg in compose["services"]["prometheus"]["command"]
        if arg.startswith("--web.listen-address=")
    )
    assert prom["url"].removeprefix("http://") == prom_address
    promtail = _load_yaml(PROMTAIL_PATH)
    loki_port = _load_yaml(LOKI_PATH)["server"]["http_listen_port"]
    assert any(
        client["url"] == f"http://127.0.0.1:{loki_port}/loki/api/v1/push"
        for client in promtail["clients"]
    )
    assert loki["url"] == f"http://127.0.0.1:{loki_port}"


def test_design_doc_covers_observability_stack_quickstart_security_and_validation():
    design = DESIGN_PATH.read_text(encoding="utf-8")
    required = (
        "docker-compose.observability.yml",
        "scripts/observability_up.sh --dry-run",
        "scripts/observability_up.sh --up",
        "scripts/observability_up.sh --down",
        "scripts/observability_up.sh --status",
        "GRAFANA_ADMIN_PASSWORD",
        "http://127.0.0.1:3000",
        "http://127.0.0.1:9090",
        "http://127.0.0.1:3100",
        "network_mode: host",
        "IPPBX_METRICS_PUBLIC=false",
        "authorization:",
        "credentials_file: /etc/prometheus/metrics_token",
        "IPPBX_OTLP_TRACES_ENDPOINT",
        "/opt/AutoTestForIPPBX/data/logs",
        "不启动真实",
        "168h",
        "docker compose -f",
        "grafana-dashboard.json",
        "http_listen_address",
        "grpc_listen_address",
        "127.0.0.1",
    )
    missing = [token for token in required if token not in design]
    assert not missing, f"observability design doc missing stack content: {missing}"


def test_observability_stack_assets_and_script_contain_no_literal_secrets():
    asset_texts = {
        path.name: path.read_text(encoding="utf-8")
        for path in (
            COMPOSE_PATH,
            DATASOURCES_PATH,
            DASHBOARDS_PROVIDER_PATH,
            SCRIPT_PATH,
            DESIGN_PATH,
        )
    }
    for name, text in asset_texts.items():
        assert not re.search(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}", text), name
        assert not re.search(
            r"(?i)(password|passwd|secret|api[_-]?key|access[_-]?token)\s*[:=]\s*"
            r"['\"]?(?!\$\{|\$[A-Za-z_]|<|true\b|false\b|\"|')[A-Za-z0-9._~+/=-]{4,}",
            text,
        ), f"{name} looks like it contains a literal credential"
    compose_text = COMPOSE_PATH.read_text(encoding="utf-8")
    assert "${GRAFANA_ADMIN_PASSWORD:?" in compose_text
    assert "changeme" not in compose_text.lower()


def _write_fake_docker(tmp_path: Path) -> tuple[Path, Path]:
    log_path = tmp_path / "docker-calls.log"
    fake_dir = tmp_path / "bin"
    fake_dir.mkdir()
    fake = fake_dir / "docker"
    fake.write_text(
        "#!/usr/bin/env bash\n"
        'printf "%s\\n" "$*" >> "${FAKE_DOCKER_LOG:?}"\n'
        "exit 0\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    return fake_dir, log_path


def _script_env(fake_dir: Path, log_path: Path) -> dict[str, str]:
    env = os.environ.copy()
    env.pop("GRAFANA_ADMIN_PASSWORD", None)
    env["PATH"] = f"{fake_dir}:{env.get('PATH', '')}"
    env["FAKE_DOCKER_LOG"] = str(log_path)
    return env


def test_observability_up_script_syntax_help_and_argument_errors():
    assert SCRIPT_PATH.is_file()
    assert os.access(SCRIPT_PATH, os.X_OK)
    assert SCRIPT_PATH.read_text(encoding="utf-8").startswith("#!/usr/bin/env bash")

    syntax = subprocess.run(
        ["bash", "-n", str(SCRIPT_PATH)], capture_output=True, text=True, check=False
    )
    assert syntax.returncode == 0, syntax.stderr

    help_result = subprocess.run(
        ["bash", str(SCRIPT_PATH), "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert help_result.returncode == 0
    for option in ("--dry-run", "--up", "--down", "--status", "--help"):
        assert option in help_result.stdout
    assert "GRAFANA_ADMIN_PASSWORD" in help_result.stdout
    assert "GRAFANA_HTTP_PORT" in help_result.stdout
    assert "OBS_CONTAINER_PREFIX" in help_result.stdout

    for bad_args in (["--bogus"], ["--up", "--down"]):
        result = subprocess.run(
            ["bash", str(SCRIPT_PATH), *bad_args],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 2
        assert "错误" in result.stderr

    bad_port_env = {**os.environ, "GRAFANA_HTTP_PORT": "not-a-port"}
    bad_port = subprocess.run(
        ["bash", str(SCRIPT_PATH), "--dry-run"],
        env=bad_port_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad_port.returncode == 2
    assert "GRAFANA_HTTP_PORT" in bad_port.stderr


def test_observability_up_script_dry_run_is_offline_and_never_calls_docker(tmp_path: Path):
    fake_dir, log_path = _write_fake_docker(tmp_path)
    env = _script_env(fake_dir, log_path)

    for args in (["--dry-run"], []):
        result = subprocess.run(
            ["bash", str(SCRIPT_PATH), *args],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert "可观测性资产校验通过" in result.stdout
        assert f"docker compose -f {COMPOSE_PATH} up -d" in result.stdout
        assert "http://127.0.0.1:9090" in result.stdout
        assert "http://127.0.0.1:3000" in result.stdout
        assert "GRAFANA_ADMIN_PASSWORD" in result.stderr
        assert not log_path.exists(), "dry-run must not invoke docker"

    custom_env = {**env, "GRAFANA_HTTP_PORT": "13000"}
    custom = subprocess.run(
        ["bash", str(SCRIPT_PATH), "--dry-run"],
        cwd=ROOT,
        env=custom_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert custom.returncode == 0, custom.stderr
    assert "http://127.0.0.1:13000" in custom.stdout
    assert "http://127.0.0.1:3000" not in custom.stdout
    assert not log_path.exists(), "dry-run must not invoke docker"

    # --up 无密码：校验通过后以 2 退出且不调用 docker。
    up_no_secret = subprocess.run(
        ["bash", str(SCRIPT_PATH), "--up"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert up_no_secret.returncode == 2
    assert "GRAFANA_ADMIN_PASSWORD" in up_no_secret.stderr
    assert not log_path.exists()


def test_observability_up_script_up_down_status_delegate_to_docker_compose(tmp_path: Path):
    fake_dir, log_path = _write_fake_docker(tmp_path)
    env = _script_env(fake_dir, log_path)
    env["GRAFANA_ADMIN_PASSWORD"] = "dummy-test-only-password"

    up = subprocess.run(
        ["bash", str(SCRIPT_PATH), "--up"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert up.returncode == 0, up.stderr
    assert "dummy-test-only-password" not in up.stdout + up.stderr
    lines = log_path.read_text(encoding="utf-8").splitlines()
    assert "compose version" in lines
    assert f"compose -f {COMPOSE_PATH} up -d" in lines
    assert not any("dummy-test-only-password" in line for line in lines)

    log_path.unlink()
    env_no_secret = _script_env(fake_dir, log_path)
    down = subprocess.run(
        ["bash", str(SCRIPT_PATH), "--down"],
        cwd=ROOT,
        env=env_no_secret,
        capture_output=True,
        text=True,
        check=False,
    )
    assert down.returncode == 0, down.stderr
    assert f"compose -f {COMPOSE_PATH} down" in log_path.read_text(
        encoding="utf-8"
    ).splitlines()

    log_path.unlink()
    status = subprocess.run(
        ["bash", str(SCRIPT_PATH), "--status"],
        cwd=ROOT,
        env=env_no_secret,
        capture_output=True,
        text=True,
        check=False,
    )
    assert status.returncode == 0, status.stderr
    assert f"compose -f {COMPOSE_PATH} ps" in log_path.read_text(
        encoding="utf-8"
    ).splitlines()
