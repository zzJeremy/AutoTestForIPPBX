"""
应用配置模块
使用 pydantic-settings 读取环境变量和 config/settings.yaml
"""

import os
import re
from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import SecretStr
from pydantic_settings import BaseSettings

# 项目根目录
BASE_DIR = Path(__file__).resolve().parent.parent

# SEC-012 修复：匹配 ${VAR} 或 ${VAR:-default} 形式的环境变量占位符
_ENV_VAR_PATTERN = re.compile(r"\$\{([A-Z_][A-Z0-9_]*)(?::-(.*))?\}")


def _expand_env_placeholders(value):
    """递归展开配置值中的 ${VAR} 环境变量占位符。

    支持：
    - ${VAR} — 替换为环境变量 VAR 的值，未设置则为空字符串
    - ${VAR:-default} — 替换为 VAR 的值，未设置则用 default

    Args:
        value: 任意类型的配置值

    Returns:
        展开后的值
    """
    if isinstance(value, str):
        def replace(match):
            var_name = match.group(1)
            default = match.group(2) or ""
            return os.getenv(var_name, default)
        return _ENV_VAR_PATTERN.sub(replace, value)
    if isinstance(value, dict):
        return {k: _expand_env_placeholders(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand_env_placeholders(v) for v in value]
    return value


class Settings(BaseSettings):
    """应用配置"""

    # 应用
    app_name: str = "IPPBX AutoTest Platform"
    app_version: str = "2.0.0"
    debug: bool = False

    # 服务
    host: str = "127.0.0.1"
    port: int = 8000

    # 数据库（必须通过环境变量 IPPBX_DATABASE_URL 或 config/settings.yaml 设置）
    database_url: str = ""

    # N017: settings 表敏感字段加密密钥（Fernet.generate_key() 生成的 URL-safe base64）
    # 缺密钥时敏感设置写入必须失败，不能回退为明文存储。
    settings_encryption_key: SecretStr = SecretStr("")

    # Redis（必须通过环境变量或 config/settings.yaml 设置）
    redis_url: str = "redis://localhost:6379/0"

    # Celery
    celery_broker_url: str = "redis://localhost:6379/1"
    celery_result_backend: str = "redis://localhost:6379/2"
    # Redis 队列的 visibility_timeout 必须大于最长任务时长：全量 ACTIVE 批次
    # 需 60-100 分钟，低于任务时长会被 Redis 重新投递给第二个 worker 并发重跑。
    celery_visibility_timeout: int = 43200

    # 孤儿/卡死执行自动收敛（reaper）
    # 全量 109 条用例曾运行约 28 分钟，RUNNING 阈值必须大于该时长
    execution_stale_pending_seconds: int = 600
    execution_stale_running_seconds: int = 3600

    # SIP
    # SEC-007 修复：从 /tmp 改为 /run/sipp（systemd RuntimeDirectory=sipp 管理，权限更严格）
    sip_socket_path: str = "/run/sipp/manager.sock"
    sip_registrar: str = ""
    sip_extension_range_start: int = 633000
    sip_extension_range_end: int = 634999
    sip_account_range_start: int = 7633000
    sip_account_range_end: int = 7634999
    sip_password: str = ""

    # IPPBX 设备（必须通过环境变量或 config/settings.yaml 设置）
    ippbx_web_url: str = ""
    ippbx_web_user: str = ""
    ippbx_web_password: str = ""
    # CDR/告警数据库保存设备本地时间；可通过 IPPBX_DEVICE_TIMEZONE 覆盖
    device_timezone: str = "Asia/Shanghai"

    # 中继
    trunk_peer_ip: str = "198.51.100.2"
    trunk_peer_port: int = 5080

    # 文件存储
    data_dir: str = str(BASE_DIR / "data")
    pcap_dir: str = str(BASE_DIR / "data" / "pcap")
    screenshot_dir: str = str(BASE_DIR / "data" / "screenshots")
    report_dir: str = str(BASE_DIR / "data" / "reports")

    # Playwright
    playwright_headless: bool = True
    browser_pool_size: int = 4

    # IPPBX MySQL CDR 话单采集
    ippbx_mysql_host: str = "198.51.100.1"
    ippbx_mysql_port: int = 3306
    ippbx_mysql_user: str = ""
    ippbx_mysql_password: str = ""
    ippbx_mysql_database: str = "ippbx"
    ippbx_cdr_table_prefix: str = "cdr"
    ippbx_cdr_lookback_days: int = 2
    # 设备 CDR 时间戳可能早于平台用例起点；仅放宽查询下界，上界保持固定。
    ippbx_cdr_window_slack_sec: int = 5

    # 性能优化
    pjsip_thread_pool_size: int = 1  # PJSIP 线程池大小（设计文档 §19.4: 默认单线程最安全）
    batch_register_concurrency: int = 50  # 批量注册并发数
    batch_register_rate_per_sec: float = 10.0  # 批量注册速率限制（每秒），设计文档 P1-6
    sip_client_pool_size: int = 10  # IPC 连接池大小
    max_concurrent_tests: int = 20  # 最大并发测试数
    # ---- 10x 用例执行加速（docs/design/refactor-case-execution-10x-20261218.md）----
    # 流式资源调度器：按资源键并行重叠执行 + case_final 唯一终态恢复；
    # False 回退旧「顺序组→并发组」两阶段路径（保留用于回滚）。
    resource_scheduling_enabled: bool = True
    # 模拟线路共享 rig：批次内复用 SSH/ESL/DB/UA，套件末统一 stop；
    # False 回退每例新建/销毁 rig。
    analog_shared_rig: bool = True
    # 模拟线路单口场景端口分片轮转（0..analog_shard_port_count-1）
    analog_port_sharding: bool = True
    analog_shard_port_count: int = 8
    # SIP UA 常驻池：用例 teardown 校验空闲后返回池复用；
    # False 回退每例销毁重建。
    sip_ua_resident_pool: bool = True
    # 执行前自愈：按用例声明的接口类型校验本局号码；缺失/停用号码按可用号码
    # 从大到小替换，避免 3U/6U 切换或号码回收后用例静默失败。
    case_number_self_healing: bool = True
    # 仅「已激活」状态的用例参与执行；其余记为 SKIPPED 并写明原因。
    # 调试时可通过 IPPBX_EXECUTE_ONLY_ACTIVE_CASES=false 关闭。
    execute_only_active_cases: bool = True
    sip_max_clients: int = 1000  # SipManager 最大客户端数
    celery_concurrency: int = 16  # Celery Worker 并发数
    db_pool_size: int = 20  # DB 连接池大小
    db_max_overflow: int = 40  # DB 连接池溢出大小

    # CORS（逗号分隔的 origins，例如 "http://localhost:5173,https://example.com"）
    # SEC-006 修复：默认空字符串表示不启用 CORS；生产环境必须显式配置允许的源
    cors_origins: str = ""

    # SEC-002 修复：API 鉴权配置
    auth_enabled: bool = True
    jwt_secret: str = ""  # 必须通过环境变量 IPPBX_JWT_SECRET 设置
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 480  # Token 默认有效期 8 小时
    # 鉴权白名单（无需 token 即可访问），逗号分隔
    auth_public_paths: str = "/health,/api/auth/login,/docs,/redoc,/openapi.json,/docs/oauth2-redirect"
    # 安全：默认禁止 mock 插件（真实设备测试不得使用 mock），仅在本地/单测中显式开启
    allow_mock_plugins: bool = False
    # 安全：默认不允许关闭鉴权，仅在本地/单测中显式开启
    allow_auth_disabled: bool = False
    # R-08: 细粒度授权 operator 默认 scopes（逗号/空格分隔）；空=默认 read:all
    operator_scopes: str = ""
    # R-08: OIDC JWT 校验适配器（默认关闭，保持本地 HS256 路径不变）
    oidc_enabled: bool = False
    oidc_issuer: str = ""
    oidc_audience: str = ""
    # oidc_jwks_url 留空时从 {issuer}/.well-known/openid-configuration 发现 jwks_uri
    oidc_jwks_url: str = ""
    oidc_algorithms: str = "RS256"
    # 发现文档/JWKS 缓存 TTL 与未知 kid 强制刷新冷却（秒）
    oidc_discovery_ttl_seconds: int = 3600
    oidc_jwks_ttl_seconds: int = 3600
    oidc_jwks_refresh_cooldown_seconds: int = 30
    oidc_http_timeout_seconds: float = 3.0
    # 可选 token introspection（默认关闭；关闭时仅本地校验 JWT）
    oidc_introspection_enabled: bool = False
    oidc_introspection_url: str = ""
    oidc_introspection_client_id: str = ""
    oidc_introspection_client_secret: str = ""
    oidc_introspection_cache_ttl_seconds: int = 60
    # R-08: OIDC 主体 ↔ 本地 users 表禁用状态联动
    # 本地无匹配用户时默认允许外部 OIDC 用户；设为 True 则要求必须存在本地账户。
    oidc_require_local_user: bool = False
    # subject -> 本地用户 disabled 查询缓存 TTL（秒）；<=0 表示不缓存。
    oidc_user_cache_ttl_seconds: float = 30.0
    # 多实例共享缓存后端（auto=配置了 Redis URL 才启用；memory=仅进程内；
    # redis=强制 Redis，故障时回退本地内存/DB 并 backoff）。
    oidc_user_cache_backend: str = "auto"
    # 为空时依次回退 revocation_redis_url、redis_url。
    oidc_user_cache_redis_url: str = ""
    oidc_user_cache_key_prefix: str = "ippbx:oidc:user:"
    # 跨实例本地缓存立即失效机制：epoch（每次本地命中校验全局 epoch，默认）/
    # pubsub（后台订阅者清理）/ both（两者同时启用）。
    oidc_user_cache_invalidation: str = "epoch"
    # 全局失效代次 key（INCR 递增）；本地缓存记录 epoch，不匹配即重新查询。
    oidc_user_cache_epoch_key: str = "ippbx:oidc:user:epoch"
    # Redis pub/sub 失效事件频道（负载只含归一化 subject 列表，不含凭据）。
    oidc_user_cache_channel: str = "ippbx:oidc:user:invalidate"

    # R-08: token 吊销存储后端（auto=配置了 Redis URL 即启用；memory=仅进程内；
    # redis=强制 Redis，出错自动回退进程内并 backoff）。
    revocation_backend: str = "auto"
    # 为空时回退 redis_url；二者均为空则 auto 等价于 memory。
    revocation_redis_url: str = ""
    revocation_redis_prefix: str = "ippbx:auth:revoked:"
    revocation_redis_timeout: float = 0.5
    # Redis 故障后跳过尝试的冷却时间（秒），避免每请求等待超时。
    revocation_redis_failure_backoff_seconds: float = 5.0

    # R-07 可观测性：/metrics Prometheus 文本指标
    # metrics_public=True 与 /health 同级，允许 Prometheus 无 token 抓取（标签不含敏感信息）；
    # 设为 False 时，鉴权启用下要求 admin JWT。
    metrics_enabled: bool = True
    metrics_public: bool = True
    # 多进程指标快照目录（如 data/metrics）；空字符串=禁用快照聚合。
    # worker 原子写出 <service>-<pid>.json，API /metrics 合并未过期快照（TTL 120s）。
    metrics_snapshot_dir: str = ""

    # OTel 风格 JSONL span 追踪（标准库实现，默认关闭，不引入新依赖）。
    # 关闭时 trace_span 为安全 no-op；trace_log_path 为空时使用 data_dir/logs/traces.jsonl。
    tracing_enabled: bool = False
    trace_log_path: str = ""
    # OTLP span 导出（默认 OTLP/HTTP JSON，stdlib urllib 实现，可选）。
    # 仅当 tracing_enabled=True 且 otlp_export_enabled=True 时启用；HTTP 模式要求
    # otlp_traces_endpoint 非空（完整 .../v1/traces 或 base URL 自动补 /v1/traces）；
    # otlp_protocol=grpc（默认 http）改用 OTLP/gRPC（4317），使用 otlp_grpc_endpoint
    #（空则默认 http://127.0.0.1:4317）与 otlp_grpc_insecure（默认 true）。
    # otlp_headers 支持 JSON 对象或 key=value,key2=value2，仅随请求头发送，
    # 不会写入日志/指标/span payload。导出失败时保留 JSONL/logger 输出。
    otlp_export_enabled: bool = False
    otlp_traces_endpoint: str = ""
    otlp_service_name: str = "ippbx-worker"
    otlp_export_timeout: float = 3.0
    otlp_headers: str = ""
    otlp_queue_size: int = 1024
    otlp_protocol: str = "http"
    otlp_grpc_endpoint: str = ""
    otlp_grpc_insecure: bool = True
    # OTLP/gRPC TLS/mTLS 加固（R-07）：tls=auto/on/off；CA/cert/key 为 PEM 文件路径，
    # cert/key 必须成对；server_name_override 覆盖证书主机名校验；消息上限默认 4 MiB；
    # keepalive 秒数 <=0 禁用；retries 仅针对 UNAVAILABLE，默认 0 最大 3；
    # retry_deadline_seconds 重试总预算（仅 retries>0 生效）；retry_jitter 退避抖动；
    # partial_split_depth partial success 二分重发深度（0 保持原行为，最大 4）；
    # tls_reload_seconds 证书/私钥/CA 文件变更检查间隔（0=每次导出前检查）。
    otlp_grpc_tls: str = "auto"
    otlp_grpc_ca_file: str = ""
    otlp_grpc_cert_file: str = ""
    otlp_grpc_key_file: str = ""
    otlp_grpc_server_name_override: str = ""
    otlp_grpc_max_message_bytes: int = 4194304
    otlp_grpc_keepalive_seconds: float = 0.0
    otlp_grpc_retries: int = 0
    otlp_grpc_retry_deadline_seconds: float = 10.0
    otlp_grpc_retry_jitter: bool = True
    otlp_grpc_partial_split_depth: int = 0
    otlp_grpc_tls_reload_seconds: float = 300.0

    # FB03: SMTP 邮件发送配置
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""

    # H-D-6: SSH known_hosts 主机密钥验证配置
    # SEC-005 修复：默认启用主机密钥验证，防止 MITM 攻击
    ssh_known_hosts_file: str = str(Path.home() / ".ssh" / "known_hosts")
    ssh_strict_host_key_checking: bool = True

    # M15：被测设备默认凭据（原先硬编码在各模块参数默认值里，默认值保持不变）。
    # 调用方显式传参时以传参为准；未传时使用这里的值。可通过 IPPBX_<字段名大写> 覆盖。
    # 设备 SSH（配置生效验证 ConfigApplier / PBX 网管会话）
    device_ssh_user: str = "root"
    device_ssh_password: str = "ExampleSshPass01"
    # 设备 MySQL（告警 / 话单采集、配置生效验证的数据库层）
    device_db_user: str = "root"
    device_db_password: str = "ExampleDbPass01"
    # 设备管理员账户（安全审计插件 F601-F604 登录设备用）
    device_admin_user: str = "admin"
    device_admin_password: str = "ExampleAdminPass02"
    # Web 网管账户（固件上传 / 恢复出厂 / 端口镜像）
    device_web_user: str = "admin"
    device_web_password: str = "ExampleAdminPass01"
    # 恢复出厂后预期的默认网管账户（F409 校验用）
    device_factory_web_user: str = "admin"
    device_factory_web_password: str = "ExampleAdminPass01"
    # SIP 测试账户兜底密码（未配置 sip_password 且步骤/设备配置都没给时使用）
    sip_default_password: str = "ExampleSipPass01"
    # 网管开户时新号码的默认账户密码
    provision_default_password: str = "ExampleProvisionPass01"

    # 验证策略：strict（严格，缺失/不匹配判失败）或 lenient（宽松，容错回退）
    # 可通过环境变量 IPPBX_VERIFY_POLICY 覆盖
    verify_policy: str = "strict"

    # ---- PBX 设备日志采集与判定（docs/design/pbx-log-module-design.md）----
    # 总开关；关闭后执行期不建会话、不采集，PBX日志验证方式返回 skipped。
    pbx_log_enabled: bool = True
    # 用例未显式声明「PBX日志」时，是否对呼叫类用例自动建采集会话（失败不阻断用例）。
    pbx_log_auto_capture: bool = True
    # 平台内置 UDP 接收端（[Logger] disp=2 直送；与既有 Vector:5514 并存）。
    pbx_log_receiver_host: str = "0.0.0.0"
    pbx_log_receiver_port: int = 5515
    # disp=2 未显式配置 addr 时的平台落点：
    # - 主控 CSU 直送平台接收端（platform_host:receiver_port）；
    # - 接口板不能路由到 30.x，默认送主控背板 relay（backplane_ip:relay_port），
    #   再由 relay→Vector→ES 汇入平台。
    pbx_log_platform_host: str = "198.51.100.3"
    pbx_log_relay_port: int = 5514
    # 线卡 SSH 管理地址覆盖（默认空=按主控槽位动态推导：
    # slot1 -> 198.51.100.4~106，slot2 -> 198.51.100.5~106）
    pbx_log_line_card_hosts: list[str] = []
    # 接收端状态文件（API 健康检查读取）；空= data_dir/pbx_log/receiver_state.json
    pbx_log_receiver_state_file: str = ""
    # 采集 spool 与证据归档目录；空= data_dir/pbx_log
    pbx_log_dir: str = ""
    # 单会话事件上限；超过后停止入库并标记 truncated（原始 spool 仍保留）。
    pbx_log_max_events_per_session: int = 20000
    # 采集窗口前后放宽（秒），吸收设备/平台时钟偏差。
    pbx_log_window_slack_sec: int = 5
    # 既有 Vector→Elasticsearch 管道回查（实时接收为空时兜底，复用开源栈）。
    pbx_log_es_enabled: bool = True
    pbx_log_es_url: str = "http://127.0.0.1:9200"
    pbx_log_es_index: str = "ippbx_logs-*"
    pbx_log_es_timeout_sec: float = 8.0
    pbx_log_es_max_events: int = 20000
    # 日志档位：minimal/normal/diag（默认 normal，不默认开 DEV/DSP/MDM 噪声）。
    pbx_log_default_profile: str = "normal"

    # 未知步骤动作策略（P1 解析显式化）：
    # - lenient（默认）：未识别为可执行动作的步骤记为 SKIPPED 结果后继续执行
    # - strict：存在未识别步骤时该用例直接失败（StepResolutionError），杜绝"步骤被静默跳过仍判通过"
    # 可通过环境变量 IPPBX_STEP_UNKNOWN_ACTION_POLICY 覆盖
    step_unknown_action_policy: str = "lenient"

    # flow-v1 运行期守卫（P1.3，设计 §6.5）：开启后允许含 run_when 的步骤/条件/循环
    # 编译与激活，并在执行器 _run_step 入口按执行期变量求值。
    # 关闭（默认）时编译/激活阻断含 run_when 的图，执行期按 SKIPPED 审计跳过。
    # 可通过环境变量 IPPBX_FLOW_RUN_WHEN 覆盖
    flow_run_when: bool = False

    model_config = {
        "env_prefix": "IPPBX_",
        "env_file": ".env",
        "env_file_encoding": "utf-8",
    }


def load_yaml_config() -> dict:
    """加载 config/settings.yaml 配置文件，并展开 ${VAR} 环境变量占位符。"""
    config_path = BASE_DIR / "config" / "settings.yaml"
    if config_path.exists():
        with open(config_path, "r", encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}
        # SEC-012 修复：展开环境变量占位符
        return _expand_env_placeholders(raw)
    return {}


@lru_cache()
def get_settings() -> Settings:
    """获取应用配置（单例）"""
    yaml_config = load_yaml_config()
    # 方案A：合并 YAML 配置与 .env/环境变量
    # - 先从 YAML 获取值（如果非空）
    # - 再检查 .env 文件与真实环境变量（前缀 IPPBX_），非空则覆盖 YAML 值
    # 说明：yaml 值为显式 kwargs 会覆盖 pydantic 的 env_file，因此必须在这里手动合并。
    env_values: dict[str, str] = {}
    env_path = BASE_DIR / ".env"
    if env_path.exists():
        try:
            from dotenv import dotenv_values
            env_values = {k: v for k, v in dotenv_values(env_path).items() if v is not None}
        except Exception:
            pass
    # 真实环境变量优先级最高
    env_values.update(os.environ)

    merged_config = dict(yaml_config)
    for key in yaml_config:
        env_key = f"IPPBX_{key.upper()}"
        env_val = env_values.get(env_key)
        if env_val is not None and env_val != "":
            merged_config[key] = env_val

    # 过滤掉空字符串值，让环境变量生效
    filtered_config = {k: v for k, v in merged_config.items() if v is not None and v != ""}
    return Settings(**filtered_config)


def setting_or(value, name: str):
    """调用方显式传了值（不是 None）就用它，否则取配置项 name（M15）。

    注意：空字符串 "" 也算显式传值，原样返回，与改动前参数默认值的语义一致。
    测试中 get_settings 常被替换为 MagicMock / SimpleNamespace：取不到字符串时退回字段默认值，
    保证行为与改动前（硬编码默认值）一致。
    """
    if value is not None:
        return value
    configured = getattr(get_settings(), name, None)
    if isinstance(configured, str):
        return configured
    field = Settings.model_fields.get(name)
    if field is None:
        raise AttributeError(f"Unknown setting: {name}")
    return field.default
