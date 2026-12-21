# R-08 真实 Redis 验证记录：OIDC 缓存 Lua CAS / 原子读 / 吊销 / pub-sub

> 范围：`app/security/revocation_store.py`、`app/security/oidc.py`、`app/security/auth.py`
> 的真实 Redis 路径；新增验证脚本与集成测试。本文不含任何真实凭据。

## 1. 验证环境与安全边界

- 时间：2026-12-16
- Redis：本地 `127.0.0.1:6379`，`redis_version=7.0.15`
- 客户端：`redis-py 8.2.0`（同步客户端，支持 `EVAL`）
- 逻辑库：默认 DB 15（隔离库）；`IPPBX_TEST_REDIS_URL` 可覆盖，但只接受显式非 0 DB，
  DB 0/未指定 DB 直接返回 `3 invalid`，拒绝误触生产库
- Key 隔离：每次运行/每个测试使用唯一前缀 `ippbx:test:<pid>:<random>:`，不执行
  `FLUSHDB/FLUSHALL`，只按该前缀 `SCAN/DELETE` 清理
- 输出脱敏：仅输出 host/port/db/version，不输出 URL 凭据、JWT 或 secret

## 2. 新增验证资产

- `scripts/ci/verify_redis_oidc_cache.py`：真实 Redis 端到端验证 CLI，输出 JSON 摘要；
  退出码 `0` pass / `1` fail / `2` blocked（Redis 不可用）/ `3` invalid（参数/URL）
- `tests/security/test_oidc_cache_real_redis.py`：`pytest.mark.integration` 集成测试；
  Redis 不可用/URL 不安全自动 skip，普通 `atip unit` 不依赖本地 Redis

## 3. 真实场景结果

### 3.1 验证脚本

命令：

```bash
venv/bin/python scripts/ci/verify_redis_oidc_cache.py
# exit 0
redis-cli -n 15 DBSIZE   # 0
```

结果：`status=pass`，`4/4` 场景通过，`cleanup.removed_keys=3`，
`remaining_prefixed_keys=0`，DB15 验证前后 `DBSIZE=0`。

| 场景 | 验证内容 | 真实结果 |
|---|---|---|
| `revocation_cross_process` | `revoke_token` 写入 Redis（带前缀、PX TTL）；`clear_revocations()` 只清内存，`decode_token` 仍经 Redis 拒绝；显式 `clear_redis=True` 清理 | pass；TTL `60000ms`（>0），跨进程拒绝成立，key 清理后不存在 |
| `oidc_cas_epoch_guard` | Lua epoch CAS 初始写；invalidate 删除 key + `INCR` epoch；陈旧 `expected_epoch` 被拒且不落 key；新值写入后陈旧写不覆盖；损坏 epoch 触发 `INCR` 报错后回退 `SET "1"` | pass；`epoch_mismatch` 生效、新值保留、损坏 epoch 复位为 `1` |
| `oidc_atomic_read_lua` | 原子读匹配（含 epoch 缺失哨兵 `0`）；invalidate 后 miss；匹配 epoch 命中；旧版缺 `epoch` 条目拒绝；损坏 JSON / 损坏 epoch 字段拒绝 | pass；全部按预期命中/未命中，无异常 |
| `oidc_pubsub_invalidation` | 独立真实订阅者订阅唯一频道；`oidc_user_cache_invalidate` 删除 key、递增 epoch、发布事件 | pass；收到 `{"version":1,"subjects":["pubsub-alice"]}`，频道匹配，epoch 为 `1` |

边界验证（真实 Redis 不可用/非法路径）：

- `IPPBX_TEST_REDIS_URL=redis://127.0.0.1:6379/0` → exit `3`（`status=invalid`）
- `IPPBX_TEST_REDIS_URL=redis://127.0.0.1:6399/15` → exit `2`（`status=blocked`）
- 含口令的不可达 URL → exit `2`，输出不含口令

### 3.2 集成测试

```bash
venv/bin/python -m pytest tests/security/test_oidc_cache_real_redis.py -q
# 6 passed in 1.03s
redis-cli -n 15 DBSIZE   # 0
```

覆盖：真实 Redis 吊销跨进程/TTL/清理、CAS 与损坏 epoch 复位、原子读 Lua 匹配/未命中/
旧版/损坏条目、pub/sub 事件投递、真实 `oidc.start_oidc_cache_invalidator` 订阅线程清理本地内存，
以及**隐藏 EVAL 的真实客户端包装**（真实 `WATCH/MULTI/EXEC` 事务回退：CAS 写入/拒绝、
事务原子读匹配、旧版缺 epoch 条目拒绝）。

### 3.3 回归与门禁

```bash
venv/bin/python -m pytest tests/security/test_oidc.py \
  tests/security/test_revocation_store.py tests/security/test_oidc_cache_pubsub.py \
  tests/security/test_oidc_cache_real_redis.py -q
# 147 passed（含 ACL/TLS 单测、事务回退单测与真实 Redis 6 条）

venv/bin/python -m ruff check app/security/revocation_store.py \
  tests/security/test_revocation_store.py tests/security/test_oidc_cache_real_redis.py
# All checks passed!

./scripts/atip check
# pass (exit 0): ruff_violations=0, architecture 8/8

./scripts/atip unit
# pass (exit 0): total=4138, passed=4107, failed=0, skipped=31

IPPBX_TEST_REDIS_URL=redis://127.0.0.1:6399/15 \
  venv/bin/python -m pytest tests/security/test_oidc_cache_real_redis.py -q
# 6 skipped（Redis 不可用自动跳过，不阻断）
```

### 3.4 真实 ACL + TLS（`rediss://`）验证（2026-12-16）

隔离环境（全部临时，验证后已删除）：

- 镜像：本地已有 `redis:8.10.0`，容器 `r08-redis-tls`，逻辑库 DB 14；
  配置 `port 0` + `tls-port 16380`，Docker 仅发布 `127.0.0.1:16380:16380`
  （容器内需监听非 loopback 才能被端口映射访问；宿主机仅回环可达，
  未使用默认 6379）。
- TLS：`openssl` 临时生成自签 CA 与服务器证书
  （`CN=localhost`，`subjectAltName=DNS:localhost,IP:127.0.0.1`），
  `tls-auth-clients no`（仅验证服务器证书，未启用客户端证书 mTLS）；
  临时目录 `/tmp/opencode/r08-tls` 权限 `700`，验证后已删除。
- ACL：`user default off`；专用用户
  `user testuser on >*** ~ippbx:* &ippbx:* +@all`
  （key 模式覆盖 `ippbx:*`，频道模式覆盖 `&ippbx:*`，未记录真实口令）。
- 连接 URL（口令与查询参数值均 percent-encode；示例不包含真实密码）：

```bash
IPPBX_TEST_REDIS_URL='rediss://testuser:<urlencoded-password>@127.0.0.1:16380/14?ssl_ca_certs=%2Ftmp%2Fopencode%2Fr08-tls%2Fca.crt&ssl_cert_reqs=required' \
  venv/bin/python scripts/ci/verify_redis_oidc_cache.py
```

验证结果：

- `verify_redis_oidc_cache.py`：exit `0`，`status=pass`，`4/4` 场景通过
  （`revocation_cross_process`、`oidc_cas_epoch_guard`、`oidc_atomic_read_lua`、
  `oidc_pubsub_invalidation`），`redis_version=8.10.0`，
  `cleanup.removed_keys=3`、`remaining_prefixed_keys=0`、DB14 前后 `DBSIZE=0`。
- 主机名验证：同一证书用 `localhost` 连接（`rediss://...@localhost:16380/14`）
  同样 `4/4` pass；缺少 CA 或 CA 不匹配时报
  `CERTIFICATE_VERIFY_FAILED`；独立错误证书（SAN 仅 `other.invalid`，同一 CA 签发）
  服务在 16381 时，连接 `127.0.0.1` 报
  `IP address mismatch, certificate is not valid for '127.0.0.1'`，
  证明默认开启了 hostname 校验。
- 应用层端到端：
  - 同一 `IPPBX_TEST_REDIS_URL` 跑
    `tests/security/test_oidc_cache_real_redis.py`：`5 passed in 1.20s`
    （吊销跨进程/TTL/清理、CAS 与损坏 epoch 复位、原子读、pub/sub 事件、
    invalidator 线程清理本地缓存）。
  - 额外临时脚本使用真实 `app.config.Settings` + `app.security` 客户端工厂：
    吊销后清内存仍拒绝 `decode_token`；OIDC `check_oidc_user_active`
    正确拒绝 disabled 用户，共享缓存写入/原子读命中，失效后 `deleted=1`、
    共享缓存 miss、本地缓存回源重查，`cleanup_remaining=0`。
- 鉴权/TLS 边界（全部返回退出码 `2` `blocked`，输出仅 host/port/db/version，
  无口令/证书路径/原始 URL 泄漏）：

| 场景 | 结果 |
|---|---|
| 错误口令 | `2 blocked`，`AuthenticationError: invalid username-password pair...` |
| 未提供凭据（`user default off`） | `2 blocked`，`AuthenticationError` NOAUTH |
| `redis://` 非 TLS 连接 TLS-only 端口 | `2 blocked`，`ConnectionError: Connection closed by server.` |
| `rediss://` 省略 `ssl_ca_certs` / 提供错误 CA | `2 blocked`，`SSL: CERTIFICATE_VERIFY_FAILED` |
| 证书主机名不匹配 | `2 blocked`，`IP address mismatch` |
| 非法 URL（DB0、路径/query db 不一致、端口非数字、非法 scheme、db 非整数） | `3 invalid`，JSON 输出、无 traceback、无口令泄漏 |

- 脚本加固（本次改动）：`_redact` 额外脱敏 URL 查询中的
  `password/ssl_password/ssl_ca_certs/ssl_ca_path/ssl_certfile/ssl_keyfile`
  原值与解码值；`_base_summary` 使用安全端点解析，畸形端口 URL 返回
  `3 invalid` 而不是 traceback。对应单测见 `tests/security/test_revocation_store.py`。
- 清理证明：删除临时 DB14 全部 `ippbx:test:*` 后 `DBSIZE=0`；
  `docker rm -f r08-redis-tls`（及错误证书容器）后无 `r08-*` 容器，
  `16379/16380/16381` 无监听，`/tmp/opencode/r08-tls` 已删除；
  宿主机既有 Redis（6379）`redis-cli -n 15 DBSIZE` 前后均为 `0`，DB0 未触碰。

## 4. 配置建议（ACL / TLS）与残余风险

- **无需修改生产代码**：redis-py 8.2.0 的 `Redis.from_url("rediss://...")`
  已自动选择 `SSLConnection` 并使用 `ssl.create_default_context()`
  （默认 `ssl_cert_reqs=required`、`ssl_check_hostname=true`）；
  URL 查询参数原生传递 `ssl_ca_certs`、`ssl_cert_reqs`、`ssl_certfile`、
  `ssl_keyfile`、`ssl_password`、`ssl_check_hostname` 等选项。
  因此本轮**未新增** `IPPBX_REDIS_SSL_*` 环境变量，也未改 `app/config.py`；
  CA/证书路径通过 URL 查询参数提供（值需 percent-encode，例如 `/` → `%2F`；
  用户名/密码中的 `@`/`:` 等也需编码）。redis-py 对 query 值只解码一次。
- 现有 URL 环境变量：吊销后端 `IPPBX_REVOCATION_REDIS_URL`（回退
  `IPPBX_REDIS_URL`）；OIDC 缓存 `IPPBX_OIDC_USER_CACHE_REDIS_URL`（回退
  `IPPBX_REVOCATION_REDIS_URL` → `IPPBX_REDIS_URL`）。
- ACL 配置至少需覆盖：吊销 key 前缀、OIDC 缓存 key 前缀与 epoch key
  （使用 `~ippbx:*` 可覆盖默认前缀；自定义前缀/epoch key 时同步调整 key 模式）、
  `oidc_user_cache_channel` 频道（`&ippbx:*` 或精确频道），以及应用/脚本使用的
  命令（`GET/SET/DEL/INCR/PUBLISH/SUBSCRIBE/PING/INFO/SCAN/PTTL/DBSIZE`，
  以及以下二选一：`EVAL` 原子路径，或事务回退路径的 `WATCH/MULTI/EXEC`
  与 `GET/SET`；本次实测为 `+@all`）。生产应保持 `user default off`，
  不要为排障关闭 TLS 校验（不建议 `ssl_cert_reqs=none`）。
- **旧客户端回退链（R-08 residual）**：`app/security/revocation_store.py`
  的 CAS 写入与原子读均为三级回退：
  1. **Lua EVAL**（首选）：`eval` 存在且调用成功；
  2. **WATCH/MULTI/EXEC 事务**（无 `eval`，或 `eval` 抛
     `NotImplementedError`/`AttributeError`，且客户端支持 `pipeline`/`watch`）：
     - 写：`WATCH epoch_key` → 立即 `GET epoch_key` 比较 expected token（缺失/
       损坏/十进制同口径）→ 匹配则 `MULTI` + `SET cache_key payload PX ttl` +
       `EXEC`；epoch 不匹配、`WatchError` 或 `EXEC` 返回 `None`/空均返回
       `epoch_mismatch` 且不写入；`finally` 中 `UNWATCH`/`reset` 释放连接；
     - 读：`WATCH cache_key epoch_key` → `MULTI` + `GET entry` + `GET epoch` +
       `EXEC` 获取一致快照；`WatchError` 或空结果有限重试，仍失败按安全
       miss（`state=None, epoch_read=False`），不返回不一致/陈旧值；
  3. **GET/compare/SET 最后兜底**：仅当客户端既无 EVAL 也无事务能力
     （legacy/minimal 客户端）时使用，仍保留该非原子极小窗口。
  - ACL 注意：若希望无 EVAL 时走事务回退，需授予 `WATCH/MULTI/EXEC`
    与 key 的 `GET/SET`；但当前实现只在客户端缺少 `eval` 方法或抛
    `NotImplementedError`/`AttributeError` 时回退，**ACL 拒绝 EVAL 抛出的
    `NOPERM` 按 Redis 故障进入 backoff**，因此真实部署要么授予 `EVAL` 权限
    （推荐），要么使用明确无 EVAL 能力的客户端/包装。
- **3.4 ACL+TLS 轮次未发现生产代码缺陷**（该轮未改生产代码；本轮 R-08
  residual 仅补无 EVAL 客户端的事务回退链）：真实 Lua EVAL、损坏 epoch
  回退、原子读哨兵与 pub/sub 行为均符合现有设计。
- 残余风险：
  - 真实验证仅覆盖本机隔离 Docker 回环（Redis 8.10.0）；远程 Redis 的网络
    延迟/防火墙/中间代理、其他 Redis 版本、Redis Cluster/Sentinel 未实测。
  - 未实测客户端证书 mTLS（`ssl_certfile`/`ssl_keyfile` 已通过单测确认
    redis-py 解析传递，但未真实握手）；证书轮换、OCSP、系统 CA 库路径未实测。
  - 无 EVAL 客户端已优先走 WATCH/MULTI 事务（单测覆盖提交/epoch 失配/
    WatchError/EXEC 中止/读重试，真实 Redis DB15 已验证无 EVAL 包装的
    WATCH/MULTI 写读）；残余非原子窗口仅剩既无 EVAL 也无事务能力的
    legacy/minimal 客户端（文档已标注，真实 redis-py 不会落入该分支）。
  - 若真实客户端有 `eval` 方法但 ACL 抛 `NOPERM`（ResponseError），当前不自动
    降级事务而是按后端故障 backoff；需按上节 ACL 说明授权 EVAL 或使用无 EVAL
    客户端包装。
  - pub/sub 断线重连/退避仍由既有 fake 单元测试覆盖；真实 Redis 验证覆盖订阅、
    消息投递与本地缓存清理正常路径。
