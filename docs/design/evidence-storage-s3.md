# R-06 证据存储与 S3/MinIO 运维说明

> 范围：`app/services/evidence_store.py`、`scripts/evidence_*.py`、`app/api/evidence_api.py`、
> `result_evidence` / `evidence_assets` 元数据。本文覆盖存储架构、配置环境变量、
> 内容寻址规则、流式/分片读写、预签名、GC + 桶生命周期双防线、回填脚本与运维 Runbook。
> 本文不包含任何真实凭据；示例中的所有口令/密钥均来自环境占位符或密钥管理注入。

## 1. 架构总览

```text
执行引擎/证据 API
   │  prepare_payload / read_content / read_payload
   ▼
EvidenceStore (ABC)
   ├─ LocalEvidenceStore   <base>/<sha[:2]>/<sha256>       （默认 local）
   ├─ InMemoryEvidenceStore 仅测试/临时
   └─ S3EvidenceStore      s3://<bucket>/<prefix>/<sha[:2]>/<sha256>
          ├─ AWS SigV4（stdlib hmac/hashlib，path-style 请求）
          ├─ 单 PUT / multipart put_stream / iter_get 流式读
          └─ presigned_get_url / 桶 lifecycle 规则管理
   │
   ▼
PostgreSQL
   ├─ result_evidence: storage/uri/sha256/size_bytes/mime_type/payload
   └─ evidence_assets: 非判据资产登记（截图/PCAP/PBX 归档/SIPp 日志等）
```

- **stdlib-only**：S3 客户端基于 `http.client` + `hmac`/`hashlib` + `xml.etree.ElementTree`
  实现 SigV4，不引入 boto3 等外部依赖；测试使用注入 transport 或 loopback 假 S3 服务。
- **DB 只存元数据/引用**：大 payload 与二进制对象落对象存储；小 payload 可继续内联 DB
  （兼容旧报告页）。
- **内容寻址**：对象 key 由内容 SHA-256 派生，天然幂等/去重；读取时强制校验摘要。

### 1.1 后端选择

| 环境变量 | 默认值 | 说明 |
|---|---|---|
| `IPPBX_EVIDENCE_BACKEND` | `local` | `local` 或 `s3`；未知值抛 `ConfigurationError` |
| `IPPBX_EVIDENCE_DIR` / `IPPBX_EVIDENCE_LOCAL_DIR` | `data/evidence` | 本地存储根目录（优先 `IPPBX_EVIDENCE_DIR`） |
| `IPPBX_EVIDENCE_INLINE_MAX_BYTES` | `8192` | 小 payload 内联阈值（字节）；超阈值出库 |
| `IPPBX_EVIDENCE_MAX_UPLOAD_BYTES` | `104857600` | 流式上传上限（默认 100 MiB），超限抛 `EvidenceTooLargeError` |

`default_store(backend=None)`：显式参数 > `IPPBX_EVIDENCE_BACKEND` > `local`。

### 1.2 URI / 前缀 / 内容寻址

- 本地：`<sha[:2]>/<sha256>`（无前缀，相对本地根目录，严格校验 `^[0-9a-f]{2}/[0-9a-f]{64}$`）。
- S3：`s3://<bucket>/<prefix>/<sha[:2]>/<sha256>`；`prefix` 默认 `evidence`，
  为空时 `s3://<bucket>/<sha[:2]>/<sha256>`。
- key 校验：拒绝绝对路径、`..`、`.`、空段、反斜杠、NUL、查询/片段；
  本地路径解析后必须仍位于根目录内。
- `storage` 取值：`inline`（旧数据可能为 `db_inline`）/`local`/`s3`。

### 1.3 S3 环境变量

| 环境变量 | 默认值 | 说明 |
|---|---|---|
| `IPPBX_EVIDENCE_S3_ENDPOINT` | 必填 | `http(s)://host:port`，禁止 userinfo、路径、查询/片段 |
| `IPPBX_EVIDENCE_S3_BUCKET` | 必填 | 桶名，`[A-Za-z0-9][A-Za-z0-9._-]{0,254}` |
| `IPPBX_EVIDENCE_S3_ACCESS_KEY` | 必填 | Access Key，仅从环境/密钥管理注入，不入库 |
| `IPPBX_EVIDENCE_S3_SECRET_KEY` | 必填 | Secret Key，仅从环境/密钥管理注入，不入库 |
| `IPPBX_EVIDENCE_S3_REGION` | `us-east-1` | SigV4 区域 |
| `IPPBX_EVIDENCE_S3_PREFIX` | `evidence` | 对象前缀（去首尾 `/`，禁止路径逃逸） |
| `IPPBX_EVIDENCE_S3_TIMEOUT` | `5.0` | 单次请求超时（秒，必须 > 0） |
| `IPPBX_EVIDENCE_S3_PRESIGN_TTL` | `300` | 预签名默认 TTL（1..604800 秒） |
| `IPPBX_EVIDENCE_S3_PART_SIZE` | `5242880` | multipart 分片大小（字节，> 0） |
| `IPPBX_EVIDENCE_S3_LIFECYCLE_DAYS` | `90` | 桶生命周期对象过期天数；`0` 表示禁用规则 |
| `IPPBX_EVIDENCE_S3_LIFECYCLE_NONCURRENT_DAYS` | `0` | 非当前版本过期天数；`0` 不配置该项 |
| `IPPBX_EVIDENCE_S3_LIFECYCLE_ABORT_DAYS` | `7` | 未完成分片上传清理天数；`0` 不配置该项 |
| `IPPBX_EVIDENCE_S3_LIFECYCLE_RULE_ID` | `ippbx-evidence-expire` | 生命周期规则 ID（`[A-Za-z0-9._-]{1,255}`） |

凭据安全约定：
- 密钥仅从环境变量或系统凭据注入，**禁止明文写入仓库/文档/命令行/日志**；
- `S3EvidenceStore.__repr__`/异常消息/脚本 JSON 输出均不包含 secret/access key；
- endpoint 含 userinfo 会被配置校验拒绝，脚本输出仅展示去 userinfo 的 host。

### 1.4 流式与 multipart

- `put(key, data)`：单 PUT，`Content-Type` 为 mime_type；失败抛 `EvidenceStoreError`。
- `put_stream(key, chunks, max_bytes=...)`：
  - 逐块校验 bytes 与累计字节上限（超限 `EvidenceTooLargeError`）；
  - 先落临时文件（磁盘 spool，流式计算 sha256），再按 `part_size` 切片走
    `CreateMultipartUpload` → `UploadPart` → `CompleteMultipartUpload`；
  - 任一步失败会 best-effort `AbortMultipartUpload`，不掩盖原始异常；
  - 空流走单 PUT，不产生 multipart；
  - 本地/内存实现流式落盘/内存并保持摘要一致语义。
- `iter_get(uri, chunk_size=64KiB, verify=True)`：流式分块读取并在结束时校验 SHA-256；
  摘要不匹配抛 `EvidenceCorruptError`（`verify=False` 仅供审计/排障）。
- 本地写入为 `tmp + fsync + os.replace` 原子替换；无残留临时文件。

### 1.5 预签名 GET URL

- `S3EvidenceStore.presigned_get_url(uri, expires=None)` 生成 SigV4 query 预签名 URL，
  不发起网络请求；本地/内存后端返回 `None`。
- 仅签名 `host`，`X-Amz-Expires` 范围 `1..604800` 秒；`X-Amz-Signature` 为 64 位十六进制。
- URL 不含 Secret Key；API 列表接口不直接暴露预签名 URL，需鉴权通过后按需获取。

## 2. 失败语义（硬要求：缺失 ≠ 通过）

| 场景 | 存储层异常 | 证据内容 API (`GET /api/evidence/{id}/content`) |
|---|---|---|
| 证据行不存在 | — | `404 Evidence not found` |
| 对象缺失 | `EvidenceNotFoundError` | `404 Evidence content not found` |
| SHA-256 不匹配/内容损坏/非法 JSON | `EvidenceCorruptError` | `409 Evidence integrity check failed` |
| 元数据不一致（uri 尾摘要/记录 sha 不符） | `EvidenceCorruptError` | `409 Evidence integrity check failed` |
| 存储后端未配置/不可达/S3 5xx | `ConfigurationError` / `EvidenceStoreError` | `503 Evidence storage unavailable` / `read failed` |
| 流式上传超限 | `EvidenceTooLargeError` | `413` |

- `read_content`/`read_payload`/`read_bytes` 永远校验摘要；缺失/损坏/摘要不匹配不返回空成功。
- `verify(uri, sha256)` 校验失败返回 `False`（用于冒烟/巡检显式判定）。
- 大对象流式下载在传输末尾校验摘要；若传输中被篡改，连接会在末尾中断并记录告警
  （HTTP 状态已发出，无法回改，需客户端/审计侧识别断流）。
- 写入失败不静默：引擎侧沿用 `_persist_evidence` 隔离原则并保留错误标记/告警语义。

## 3. GC 与桶生命周期：双防线

### 3.1 第一道防线：DB 引用保护的 mark-and-sweep（权威）

脚本：`scripts/evidence_gc.py`（默认 dry-run，不删任何对象）。

- **mark**：读取 `result_evidence` 与 `evidence_assets` 中所有带 `uri` 的引用作为保护集；
- **sweep**：列举对象存储（local/s3），只清理**未被任何 DB 行引用**且
  `last_modified < now - older_than_days*86400` 的对象；
- 引用保护优先于保留期与 `--limit`；时间缺失对象保守跳过；
- `--apply` 才删除；`--older-than-days 0` 清理全部非未来孤儿；`--limit`/`--batch-size` 限流；
- 支持 `--backend all|local|s3`（`all` 时未配置 S3 自动跳过）。

**引用保护不可被替代**：DB mark-sweep 是唯一能理解 `result_evidence`/`evidence_assets`
引用关系的机制，生命周期规则只是兜底。

### 3.2 第二道防线：S3/MinIO 桶生命周期规则

`S3EvidenceStore` 提供（均为 stdlib SigV4 + ElementTree XML）：

- `put_bucket_lifecycle(days=None, prefix=None, noncurrent_days=None, abort_incomplete_days=None, rule_id=None)`
  → `PUT /<bucket>?lifecycle=`，`Content-Type: application/xml`，
  `x-amz-content-sha256` 覆盖请求体摘要；同时带 `Content-MD5`（请求体 MD5 的
  base64，纳入 SigV4 SignedHeaders）。**真实 MinIO 强制要求 Content-MD5/checksum，
  缺失会返回 HTTP 400 `MissingContentMD5`**；`days <= 0` 时直接跳过且不发送请求
  （返回 `skipped=true`）；
- `get_bucket_lifecycle()` → `GET /<bucket>?lifecycle=`，解析规则列表；404 返回 `None`；
- `delete_bucket_lifecycle()` → 先 `GET` 判断规则是否实际存在，再
  `DELETE /<bucket>?lifecycle=`；返回远端规则是否原本存在（`True`/`False`）。
  MinIO 对无规则桶的 `DELETE` 也返回 204，因此不能仅凭 DELETE 状态码判断；
  404 视为幂等成功，其余非 2xx 抛 `EvidenceStoreError`。

规则 XML 结构：

```xml
<LifecycleConfiguration xmlns="http://s3.amazonaws.com/doc/2006-03-01/">
  <Rule>
    <ID>ippbx-evidence-expire</ID>
    <Filter><Prefix>evidence/</Prefix></Filter>
    <Status>Enabled</Status>
    <Expiration><Days>90</Days></Expiration>
    <NoncurrentVersionExpiration><NoncurrentDays>30</NoncurrentDays></NoncurrentVersionExpiration>
    <AbortIncompleteMultipartUpload><DaysAfterInitiation>7</DaysAfterInitiation></AbortIncompleteMultipartUpload>
  </Rule>
</LifecycleConfiguration>
```

- 前缀默认由 store prefix 派生（补尾斜杠，如 `evidence/`），避免误匹配 `evidence2/`；
- `NoncurrentVersionExpiration` 仅在 `noncurrent_days > 0` 时输出；
- `AbortIncompleteMultipartUpload` 默认 7 天（未完成分片上传兜底清理）；
- 解析兼容 `<Filter><Prefix>`、`<Filter><And><Prefix>` 与旧式直接 `<Prefix>`；
  非 XML/非法天数 → `EvidenceStoreError`。
- 生命周期仅适用于 S3 后端；本地后端无桶概念，不适用。

**边界与限制**：生命周期按对象年龄自动清理，不理解 DB 引用。因此：
1. 生产上 `IPPBX_EVIDENCE_S3_LIFECYCLE_DAYS` 应 **大于** 业务最长复看/保留期
   （默认 90 天，短于 `result_evidence` 期望留存期时可调大或设为 `0` 禁用）；
2. 需要长期保留的判据证据应避免对象被生命周期过期，或在 DB 侧保留权威副本/快照；
3. 先用 `--dry-run`/`--get` 核对规则，再 `--apply`；
4. 真实 MinIO（RELEASE.2025-09-07T16-13-09Z 实测）接受含
   `AbortIncompleteMultipartUpload` 的 PUT，但 GET 返回的 XML 不回显该子元素；
   未完成分片清理仍需依赖客户端 best-effort `AbortMultipartUpload` 与孤儿 GC 巡检。

### 3.3 桶初始化

`S3EvidenceStore` 提供 stdlib SigV4 桶管理方法：

- `bucket_exists()` → `HEAD /<bucket>`；200/204 为 True，404 为 False，其余抛错；
- `create_bucket()` → 已存在返回 False；不存在则 `PUT /<bucket>` 创建（非
  `us-east-1` 附带 `CreateBucketConfiguration/LocationConstraint`），成功后返回 True；
  并发 409 时复核 HEAD 并返回 False；
- `ensure_bucket()` → 幂等确保桶存在（返回 True 表示本次创建，False 表示已存在）。

调用前同样通过环境变量注入 `IPPBX_EVIDENCE_S3_*` 配置，凭据不落库/不打印。

## 4. 回填脚本

| 脚本 | 用途 | 默认 | 关键参数 |
|---|---|---|---|
| `scripts/evidence_backfill.py` | 回填 `result_evidence` 元数据（sha256/size/mime/digest）；可选把超阈值内联 payload 出库并清空 payload | dry-run | `--apply --offload [--inline-max-bytes N] [--limit N] [--batch-size N] [--after-id N] [--json]` |
| `scripts/evidence_assets_backfill.py` | 扫描旧路径（`test_results.screenshot_path`、`pbx_log_sessions.archive_path`），可选自动发现本地 PCAP/SIPp 日志；安全解析后写 Store 并登记 `evidence_assets` | dry-run | `--apply [--kinds screenshot,pcap,...] [--discover-local [--execution-id N]] [--backend local\|s3] [--limit N] [--db-url ...] [--json]` |
| `scripts/evidence_gc.py` | 第一道防线：DB 引用保护的孤儿对象 GC | dry-run | `--apply --older-than-days 30 [--backend all\|local\|s3] [--limit N] [--batch-size N]` |
| `scripts/evidence_s3_lifecycle.py` | 第二道防线：桶生命周期规则管理 | dry-run | `--apply\|--get\|--delete [--days N] [--noncurrent-days N] [--abort-days N] [--prefix P] [--rule-id ID]` |
| `scripts/evidence_s3_smoke.py` | S3 端到端冒烟（put/exists/verify/get/multipart/iter_get/list/presign/delete） | dry-run | `--execute [--part-size N] [--chunk-size N] [--keep] [--verify-presigned-fetch]` |

说明：
- 回填/GC 脚本通过 `IPPBX_DATABASE_URL` 或 `IPPBX_ENV_FILE`（默认
  `/etc/sysconfig/ippbx-test`）解析数据库连接；S3 配置只读环境变量。
- 回填幂等、按 id 游标可断点续跑，不删除本地原件；干跑不写对象存储/不改库。
- 所有脚本 import 不连接数据库、不发网络请求。

### 4.1 回填推荐顺序

```bash
# 1) 只读干跑统计
venv/bin/python scripts/evidence_backfill.py --dry-run --json
venv/bin/python scripts/evidence_assets_backfill.py --dry-run --json

# 2) 确认后端为 s3 后执行回填（凭据由运行环境/密钥管理注入）
IPPBX_EVIDENCE_BACKEND=s3 venv/bin/python scripts/evidence_backfill.py --apply --offload --json
IPPBX_EVIDENCE_BACKEND=s3 venv/bin/python scripts/evidence_assets_backfill.py --apply --json

# 3) 观察期后再考虑清理本地已迁移副本（本仓库脚本不删除本地原件）
```

### 4.2 本地 PCAP / SIPp 日志自动发现（显式 opt-in）

旧列扫描不包含运行时落盘的 `data/pcap/*` 与 `data/sipp_logs/*`。回填脚本提供
**显式开启**的本地发现：默认关闭，不改变既有行为；只有加 `--discover-local` 才扫描。

**发现范围（白名单）**

| kind | 根目录 | 允许文件 |
|---|---|---|
| `pcap` | `settings.pcap_dir`（默认 `data/pcap`） | 普通文件且扩展名为 `.pcap` / `.pcapng` |
| `sipp_log` | `<data_dir>/sipp_logs`（默认 `data/sipp_logs`） | 普通文件且名称匹配 `<scenario>_(messages.log\|screen.log\|errors.log\|stats.csv\|injection.csv)` |

安全约束：只接受普通文件；目录、隐藏文件（`.` 开头）与符号链接一律跳过；
根目录不存在/不可读时视为无候选；不跟随符号链接目录；按路径排序保证结果确定。
不读取大文件到内存（沿用分块哈希/流式上传）。

**关联规则（确定性、失败即跳过，不猜测）**

1. 每个候选先取时间戳：文件名中首个合法 `YYYYMMDD_HHMMSS[_ffffff]`（按 UTC，
   `_ffffff` 补零到微秒）；无文件名时间戳时改用文件 mtime（UTC）。
2. 默认查询已关闭执行（`test_executions.start_time` 与 `end_time` 均非空），
   仅当**恰好一个**执行窗口满足 `start_time <= ts <= end_time` 时才关联该
   `execution_id`。
3. 零命中记 `unmatched`，多命中记 `ambiguous`，两者都不入库/不写对象存储，
   摘要保留计数与最多 20 条路径详情供人工复核。
4. `extra_items` 显式给出 `(kind, path, execution_id, ...)` 时优先：同一路径不再
   参与自动发现，避免重复登记与误关联。

**显式覆盖（高风险，仅限人工确认场景）**

`--execution-id N` 会跳过时间窗匹配，把**所有**发现文件关联到同一执行。
仅在确认该批文件确属该执行时使用；会导致错误归属，不建议常规回填使用。
参数校验：必须为正整数且只能与 `--discover-local` 同时出现，否则退出码 3。

**示例**

```bash
# 1) 先干跑：不写对象存储/不改库，只统计发现与关联结果
venv/bin/python scripts/evidence_assets_backfill.py \
  --dry-run --discover-local --kinds pcap,sipp_log --json

# 2) 确认 discovered_matched/ambiguous/unmatched 与人工预期一致后再落库
venv/bin/python scripts/evidence_assets_backfill.py \
  --apply --discover-local --kinds pcap,sipp_log --json

# 3) 仅处理某次人工确认的执行（覆盖时间窗，风险自负）
venv/bin/python scripts/evidence_assets_backfill.py \
  --apply --discover-local --execution-id 123 --kinds pcap --json
```

JSON/文本摘要新增字段：`discover_local`、`discovered`、`discovered_matched`、
`discovered_by_kind`、`ambiguous`、`unmatched`、`ambiguous_details`、
`unmatched_details`；既有字段（`scanned`/`recorded`/`would_record`/`skipped`/
`missing`/`errors`/`bytes_scanned`）含义不变。关联成功的发现文件计入
`scanned`，并继续按 `(kind, sha256, execution_id)` 幂等。

## 5. 运维 Runbook

### 5.1 配置前置检查（不联网）

```bash
venv/bin/python scripts/evidence_s3_lifecycle.py --dry-run --json
venv/bin/python scripts/evidence_s3_smoke.py --dry-run --json
```

- `config_ready=false` 时 `missing_config` 列出缺失变量名，不输出值；
- `lifecycle --dry-run` 仅展示计划（含默认天数/前缀/规则 ID），不发送任何请求；
- `smoke` 默认 dry-run，列出 10 个步骤计划与 payload sha256，不发送请求。

### 5.2 S3/MinIO 端到端冒烟

```bash
# 可选：桶不存在时幂等创建（凭据仅从环境变量读取）
venv/bin/python -c "from app.services.evidence_store import S3EvidenceStore; print(S3EvidenceStore().ensure_bucket())"

# 默认 dry-run；真实执行需运维提供 S3/MinIO endpoint 与只用环境变量注入的凭据
venv/bin/python scripts/evidence_s3_smoke.py --execute --json
# 额外发起一次真实 HTTP GET 预签名 URL，校验 200 与内容一致
venv/bin/python scripts/evidence_s3_smoke.py --execute --verify-presigned-fetch --json
# 小分片验证 multipart 多片路径（本地假服务/小对象桶测试用）
venv/bin/python scripts/evidence_s3_smoke.py --execute --part-size 65536 --json
# 保留对象用于排障（跳过 delete/exists_after_delete，cleanup=kept）
venv/bin/python scripts/evidence_s3_smoke.py --execute --keep --json
```

冒烟步骤与判定：

1. `put`：PUT 小 JSON 对象，核对返回 sha256/size；
2. `exists`：HEAD 返回 True；
3. `verify`：`verify(uri, sha256)` 返回 True；
4. `get`：GET 字节与上传一致；
5. `put_stream`：multipart 上传 `part_size + 1` 字节（默认 5 MiB+1，2 片），核对 sha256/size；
6. `iter_get`：按 `--chunk-size` 流式读取并拼接比对，校验分块大小；
7. `list_objects`：ListObjectsV2 精确前缀包含两个已上传 URI；
8. `presigned_url`：结构校验（scheme/host/path/6 个 X-Amz-* 参数/签名长度 64/不含 userinfo 与密钥）；
   加 `--verify-presigned-fetch` 时实际 HTTP GET 下载并校验状态 200 与字节一致
   （禁用环境代理；输出仅含状态码/字节数/匹配标记，不输出签名 URL）；
9. `delete`：DELETE 两个对象（`--keep` 跳过）；
10. `exists_after_delete`：HEAD 复核两者均为 False（`--keep` 跳过）。

退出码：`0` 全部通过（或 dry-run）/ `1` 步骤失败或清理失败 / `2` 配置缺失/非法或网络不可达 /
`3` 参数非法。步骤失败仍会尽力清理已创建对象；`--keep` 时保留对象供排障。

注意事项：真实 S3/MinIO 对非末片 multipart 分片通常有最小 5 MiB 限制；默认
`part_size=5 MiB`、payload=5 MiB+1 字节（第一片恰好 5 MiB，第二片 1 字节）满足该约束。
若把 `--part-size` 调小，仅建议用于本地假服务/支持小分片的测试环境，否则真实服务可能拒绝。

### 5.3 生命周期规则管理

```bash
# 查看当前规则（404/未配置时 rules_present=false）
venv/bin/python scripts/evidence_s3_lifecycle.py --get --json

# 预演（不联网）与落规则（默认 90 天 + 未完成分片 7 天）
venv/bin/python scripts/evidence_s3_lifecycle.py --dry-run --json
venv/bin/python scripts/evidence_s3_lifecycle.py --apply --json
venv/bin/python scripts/evidence_s3_lifecycle.py --apply --days 90 --noncurrent-days 30 --abort-days 7 --prefix evidence --json

# 禁用/删除规则
venv/bin/python scripts/evidence_s3_lifecycle.py --apply --days 0 --json   # 跳过，不发请求
venv/bin/python scripts/evidence_s3_lifecycle.py --delete --json
```

- `--apply`/`--get`/`--delete` 配置缺失或非法一律 fail-closed（退出 2），不会误发请求；
- `--dry-run` 缺配置时输出 `config_ready=false` 与 `missing_config` 并退出 0（仅计划），
  配置存在但非法（如 endpoint 含凭据/非法 prefix/非法天数）退出 2，参数非法退出 3；
- `--days <= 0` 表示禁用规则，直接跳过且不发送请求；`--days < 0` 或非整数退出 3；
- 输出为 JSON 摘要（`rule`/`rules`/`request_sent`/`deleted` 等），已脱敏。

### 5.4 定时任务建议（由运维在部署侧配置）

- `evidence_gc.py --dry-run` 定期巡检并人工复核；`--apply` 由审批/定时任务执行（保留期默认 30 天）；
- `evidence_s3_lifecycle.py --apply` 在 bucket 初始化时幂等执行一次，变更需走变更流程；
- `evidence_s3_smoke.py --execute` 建议在 S3 切换/升级后及每日巡检执行一次（会产生并清理少量临时对象）；
- 所有真机/生产环境执行需遵守 `AGENTS.md` 与 `docs/testing/TESTING_POLICY.md` 的边界与证据要求。

### 5.5 真实 MinIO 本地联调记录（2026-12-16）

环境：Docker 本地起单节点 MinIO，仅绑定 `127.0.0.1:19000`（S3 API）与
`127.0.0.1:19001`（console）；凭据为每次验证随机生成，只通过容器 env/进程 env
注入，不写入仓库与文档。镜像 `minio/minio:latest` 实际解析为：

```text
minio version RELEASE.2025-09-07T16-13-09Z (commit-id=07c3a429bfed433e49018cb0f78a52145d4bedeb)
Runtime: go1.24.6 linux/amd64
```

最小启动/配置命令（占位符变量由运维密钥注入，禁止记录真实值）：

```bash
# 测试环境示例：随机凭据仅保存在临时环境变量，验证后删除
docker volume create minio-r06-data
docker run -d --name minio-r06 \
  -p 127.0.0.1:19000:9000 -p 127.0.0.1:19001:9001 \
  -e MINIO_ROOT_USER="$MINIO_ROOT_USER" -e MINIO_ROOT_PASSWORD="$MINIO_ROOT_PASSWORD" \
  -v minio-r06-data:/data minio/minio:latest \
  server /data --address ":9000" --console-address ":9001"

# 等待健康检查返回 200
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:19000/minio/health/live

export IPPBX_EVIDENCE_S3_ENDPOINT=http://127.0.0.1:19000
export IPPBX_EVIDENCE_S3_BUCKET=ippbx-evidence-test
export IPPBX_EVIDENCE_S3_ACCESS_KEY="$MINIO_ROOT_USER"
export IPPBX_EVIDENCE_S3_SECRET_KEY="$MINIO_ROOT_PASSWORD"
export IPPBX_EVIDENCE_S3_REGION=us-east-1
export IPPBX_EVIDENCE_S3_PREFIX=evidence
```

实测结果：

| 项目 | 结果 |
|---|---|
| 健康检查 | `GET /minio/health/live` → HTTP 200 |
| 桶初始化 | `bucket_exists=false` → `ensure_bucket()=true`（HEAD 404 + PUT 200）→ 再次 `ensure_bucket()=false`；删除测试桶 HTTP 204 |
| `evidence_s3_smoke.py --execute --verify-presigned-fetch` | rc=0，10/10 步骤 pass；小对象 33B；multipart 5,242,881B / 2 片；iter_get 81 chunks；list_objects 2/2；预签名 URL 实际 GET HTTP 200 / 33B / 内容一致；cleanup=deleted（2 个对象，errors=[]） |
| lifecycle `--apply --days 30 --noncurrent-days 15 --abort-days 7` | rc=0，HTTP 200，`request_sent=true` |
| lifecycle `--get` | rc=0，`rules_present=true`；解析到 `expiration_days=30`、`noncurrent_version_expiration_days=15`、`prefix=evidence/`、`status=Enabled` |
| 原始 GET XML | HTTP 200，无 XML namespace 的 `<LifecycleConfiguration><Rule>...`，`Expiration.Days=30`、`NoncurrentVersionExpiration.NoncurrentDays=15`；**不含 `AbortIncompleteMultipartUpload`**（MinIO 未回显） |
| lifecycle `--delete`（存在时/再次删除） | 第一次 `deleted=true`，第二次 `deleted=false`；随后 `--get` 返回 `rules_present=false`、`rules=[]` |
| 清理 | 删除测试桶 HTTP 204，`objects_before_bucket_delete=0`；`docker rm -f minio-r06`、`docker volume rm minio-r06-data`；`docker ps -a`/`docker volume ls` 无残留；`ss` 确认 19000/19001 无监听，健康检查连接拒绝；临时 env/输出文件删除，仓库无凭据 |

真实 MinIO 暴露并修复的问题：

1. **PutBucketLifecycle 400 `MissingContentMD5`**：MinIO 对
   `PUT /<bucket>?lifecycle=` 强制要求 `Content-MD5` 或 checksum 头；已在
   `_build_signed_request/_request` 增加可选 `content_md5` 并纳入 SigV4
   SignedHeaders，`put_bucket_lifecycle` 启用；回归测试覆盖签名与头值。
2. **DELETE lifecycle 204 语义**：MinIO 对无规则桶的 DELETE 也返回 204，旧实现会把
   幂等删除误报为 `deleted=true`；改为先 GET 判断规则是否存在，再 DELETE 并返回
   existed；回归测试覆盖。
3. **桶创建**：补充 `bucket_exists/create_bucket/ensure_bucket`（HEAD/PUT SigV4，
   非 `us-east-1` 带 LocationConstraint），并在本地 MinIO 实测创建/幂等。
4. **预签名下载验证**：冒烟脚本新增可选 `--verify-presigned-fetch`，真实 MinIO
   预签名 GET 返回 200 且内容匹配（默认仍不发起下载请求）。
5. **MinIO 限制**：接受 `AbortIncompleteMultipartUpload` 写入但不回显；分片清理
   仍需依赖客户端 abort + 孤儿 GC，不应只依赖 MinIO 生命周期配置。

## 6. 局限性与后续

- **离线 CI 未接入真实 MinIO/S3 端点**：自动化测试仍全部离线（注入 transport 或
  loopback 假 S3 服务），覆盖 SigV4 签名、Content-MD5、XML 往返、分片、流式、
  预签名结构/下载校验、桶初始化、脚本退出码与清理语义；真实 MinIO 联调按 §5.5
  手工执行，未纳入自动 CI（避免 CI 依赖 Docker/镜像网络与端口）。
- **真实 MinIO 已知差异**：§5.5 实测版本 GET 生命周期不回显
  `AbortIncompleteMultipartUpload`；未验证多节点/版本化桶/STS IAM 策略；
  换用其他 MinIO/S3 版本或启用桶版本化后需重跑 §5.5 与 lifecycle `--get` 核对。
- 真实端点联调时，凭据只通过环境或密钥管理注入（例如部署系统 secret/env），
  不得写入仓库 `.env`、命令行参数或测试脚本；endpoint 禁止 userinfo。
- `S3EvidenceStore` 使用 path-style 请求（适合 MinIO/私有化 S3）；未实现 virtual-hosted style、
  IAM role 元数据凭据刷新、分片并发上传、断点续传。
- 生命周期规则不理解 DB 引用：长保留证据需配置更长/禁用的生命周期，或配合对象标签/独立桶。
- 本地 PCAP/SIPp 自动发现已实现（§4.2），但为显式 opt-in 且有边界：
  依赖文件名时间戳约定或 mtime（UTC），时间戳落在多个执行窗口时按 ambiguous
  跳过、不自动归属；`--execution-id` 覆盖只能人工确认后使用；白名单之外的
  运行日志/抓包不会自动登记。若执行窗口缺失（end_time 为空）或文件名时区
  非 UTC，自动关联会 unmatched/ambiguous，需要人工以 extra_items 或覆盖方式处理。
- 对象缺失/存储不可达时按失败语义返回 404/409/503，不静默降级为通过；
  本地 spool/outbox 自动重传尚未实现，按后续 R-06 迭代推进。

## 7. 验证命令

```bash
# 生命周期 helper + 存储全量单测
venv/bin/python -m pytest tests/scripts/test_evidence_s3_lifecycle.py \
  tests/scripts/test_evidence_s3_smoke.py tests/services/test_evidence_store.py -q

# 静态检查
venv/bin/python -m ruff check app/services/evidence_store.py \
  scripts/evidence_s3_lifecycle.py scripts/evidence_s3_smoke.py \
  tests/scripts/test_evidence_s3_lifecycle.py tests/scripts/test_evidence_s3_smoke.py \
  tests/services/test_evidence_store.py

# 仓库门禁（ruff 阻断集 + 架构测试）
./scripts/atip check
```

相关设计/计划：`docs/design/risk-remediation-plan-20261215.md`（R-06）。
