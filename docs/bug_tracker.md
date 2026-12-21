---
last_updated: 2026-12-16
schema_version: 3
---

# 缺陷跟踪（开放项）

> 本文件**只保留仍未关闭的缺陷/风险**。2026-12-05 之前的完整历史台账（已修复、已确认非问题、重复行）
> 已归档到 [bug_tracker_archive.md](bug_tracker_archive.md)，只增不改。
>
> 编号口径：
> - `F-xx` / `R-xx` 来自 2026-12-04 全项目评审（`docs/reports/2026-12-04-project-review.md` §2.2 / §4.2），
>   位置均给出 `文件:行号`。
> - `BUG-CALL-*` / `BUG-FUNC-*` 为此前遗留、本次确认仍未关闭的条目。
> - 用例有效性欠账单列（数量随数据库变化，复核命令见 §3）。

## 状态说明

| 状态 | 含义 |
|------|------|
| **开放** | 已确认，尚未修复 |
| **实施中** | 2026-12-05 修复批次内正在处理，**以提交为准** |
| **阻塞** | 依赖设备/硬件/外部环境，平台侧无法单独关闭 |
| **已确认非问题** | 经复核不属于缺陷（保留在归档） |

> 严重性：High / Medium / Low；类别：一致性、证据完整性、安全、API 契约、技术债、仓库卫生、数据库、文档、用例有效性。

---

## 1. 跨层缺陷（F-01 ~ F-13）

| ID | 严重性 | 类别 | 问题与影响 | 位置 | 状态 / 处置 |
|----|--------|------|-----------|------|-------------|
| F-01 | High | 一致性 | 验证方式前后端词表不一致：后端白名单 10 项，前端静态选项仅 8 项（缺「PBX日志」「模拟线路」）；`/dropdowns` 无 `verify_method` 分组。DB 中 73 条 ACTIVE 用例使用「模拟线路」，编辑页可能显示/保存丢失 | `app/services/testcase_io.py:189`；`app/services/verify_service.py:28-49`；`web/src/constants/caseOptions.ts:114-123`；`app/api/routers/case_dropdowns.py:26-44` | 实施中（修复批次：统一验证方式单一来源 + 契约测试） |
| F-02 | High | 一致性 | 动作词表两份副本已漂移：`step_resolver` 缺 `capacity`，`step_flow` 缺 `unregister/register_forward/send_feature_code/web/alarm/restore/disconnect/cancel`；flow 白名单由 `step_flow` 派生，导致执行器支持的动作进不了流程图 | `app/engine/step_resolver.py:92-125`；`app/engine/step_flow.py:26-67`；`app/services/flow_graph/model.py:43-46` | 实施中（修复批次：动作表下沉单一来源 + 相等性测试） |
| F-03 | Medium | 一致性 | 流程图调色板缺 2 个后端允许动作：`expect_4xx`、`analog_case`（19/21）；导入含这两类节点的 flow 时属性面板无参数说明 | `web/src/utils/flow.ts:49-195`；`app/services/flow_graph/model.py:43-46` | 实施中（随 F-02 由单一动作表生成） |
| F-04 | High | 证据完整性 | 注册失败被记 PASSED：`SipTerminalPlugin._register` 失败返回 `{"status":"failed","registered":False}` 而不抛异常，默认链执行器不检查返回值直接 PASSED，并无条件 `mark_registered`；自动注册 3 次失败返回 `warning` 又被映射为 SKIPPED | `app/capabilities/sip_terminal_plugin.py:538-545`；`app/engine/executor.py:2580-2594`；`app/engine/executor.py:1247-1255`；`app/engine/ua_lifecycle.py:292-322` | 实施中（修复批次：失败→FAILED、`mark_registered` 仅在 `registered=True`、补单测） |
| F-05 | Medium | 证据完整性 | `_default_status_check` 只要插件不抛异常就 PASSED，不检查返回的 `registered/status`；当前无测试覆盖 | `app/engine/executor.py:2523-2541` | 实施中（与 F-04 合并为统一结果判定层） |
| F-06 | Medium | 数据库 | `alembic check` 不干净：模型未声明索引/注释，autogenerate 会提议 `remove_index` 12 个真实索引 + 大量 `modify_comment`；下次 autogenerate 有误删性能索引风险 | `alembic/versions/`；`app/models/*.py`（`grep "Index("` 为 0） | 实施中（另一 Agent 补 `__table_args__`/`comment`；当前 head `d0e1f2a3c4b5`，**修好前不得宣称 `alembic check` 干净**） |
| F-07 | Medium | 安全 | RBAC 写接口授权：鉴权开启时业务写接口需 admin，鉴权关闭保持测试兼容 | 各 `app/api/**` 写路由；`app/security/deps.py` | 已修复（2026-12-15：plan/case_flow/case_spec/import-export/authoring/pbx_log/notification/device/test_api/case_crud 全部业务写接口已加 `require_admin_when_enabled` + 静态/运行期契约测试；只读干跑 POST 显式豁免；按角色/scope 细粒度与 OIDC 归 R-08 后续） |
| F-08 | Medium | API 契约 | 75/103 个操作 200 响应统一为 `ApiResponse{data: Any}`，仅 5 个有具体模型；前端类型全手写，OpenAPI 无法生成可用类型 | `app/api/schemas.py`；`web/src/types/generated-api.ts` | 已修复（2026-12-15：80 个 envelope 全部 typed、裸 `ApiResponse`=0；确定性 OpenAPI→TS 生成物 2093 行 + `check-openapi-types.sh` CI 校验；动态扩展字段用 extra=allow；真实 `openapi-typescript` 包未引入，使用等价本地生成器） |
| F-09 | Medium | 技术债 | 生产死代码：5 个场景类约 2,000 行（`basic_call/e1_alarm/sip_trunk/sip_trunk_outbound/transit_call`）在 `app/` 零引用，仅测试引用；`app/web/layui/lay_page.py` 亦零引用 | `app/scenarios/*_scenario.py`；`app/web/layui/lay_page.py` | 实施中（2026-12-05 批次并行清理，以提交为准） |
| F-10 | Low | 半交付 | 后端已有用户 CRUD（`/api/auth/users` 5 端点）与邮件通知（`/api/notification/email`），前端零调用、无入口 | `web/src/api/`（无调用）；`app/api/auth_api.py` | 开放（补页面，或在手册标明"仅 API"） |
| F-11 | Medium | 仓库卫生 | 构建/运行产物入库：`coverage.xml`、`cases_imported_from_cm.json`、`data/backups/*.dump`、`data/soak/*.jsonl`、`data/sipp_logs/*.csv`；另有 268 个未跟踪 sipp 运行 CSV 随时可能被 `git add -A` 带入 | `coverage.xml`；`cases_imported_from_cm.json`；`data/backups/`；`data/soak/`；`data/sipp_logs/` | 实施中（2026-12-05 批次并行处理 `.gitignore`/清理，以提交为准） |
| F-12 | Medium | 用例源 | 用例 JSON 多副本：552 个唯一 case_id 中 168 个出现在 >1 个文件；DB 是执行事实源（617 条），仓库仍有 268/167/93/75… 多套快照 | `testcase_template/*.json` | 开放（P1：声明 DB 唯一事实源，历史分组库入 `legacy/` 并加 README） |
| F-13 | Medium | 文档 | 文档把"部分实现"写成"已实现"（F106 T.38、F401–F411 信令）；本批次正在收敛 | `docs/project_status.md`；`需求文档.md` §4 | 实施中（本批文档事实源修复；F106 改"部分实现"，F401–F411 拆"路由/配置已实现、数字信令未在平台仿真"） |
| F-14 | Medium | 用例有效性 | 容量场景已修复：`capacity.sipp_load`/`capacity.codec_matrix` + `capacity_load` + `capacity` 断言 + S3 runner + 全用例预检；2026-12-14 12:00 复测 TC-PBXAUX-019/020/031 **3/3 passed**（rate=10、concurrency=50，G729 开启，020 为 2000 呼 bounded）。高并发 G711A 500 呼@100cps 的 sipp REJ 与 CDR 全通分歧仍独立观察 | `app/scenario_templates/capacity_*.yaml`；`scripts/capacity_sipp_load.py`；`docs/testing/sessions/2026-12-14-capacity-sipp-load.md` | 已修复（容量场景/三案）；仅完整 BHSA/24h 与高 cps 判定口径未覆盖 |
| F-15 | Medium | 性能/并发 | `is_concurrent` 并发用例在接入 SipTerminal 时被全局 `sip_lock` 串行化，并发吞吐不生效 | `app/workers/test_tasks.py:683,709` | 已修复（2026-12-15：移除整用例锁，依赖插件 ContextVar 用例作用域与 UA owner 隔离；新增并发重叠/异常清理/同 UA 隔离测试；同 UA 争用会显式报错） |
| F-16 | Medium | 进度语义 | WS 进度事件的 passed/failed 由 `context.results`（含步骤结果）汇总；状态接口有 `current_case` 字段但恒为空 | `app/engine/progress.py:41`；`app/api/test_api.py:142`；`app/api/schemas.py:182` | 已修复（2026-12-15：`TestContext.case_statuses` 按用例计数；状态接口/WS current_status 返回 `current_case`；新增单测） |
| F-17 | Medium | 可用性 | 用例工作台前端每桶只取 50 条（API 上限 200），大桶无服务端搜索/翻页，超出部分静默不可见 | `web/src/views/CaseWorkbench.vue:254`；`app/api/routers/case_authoring.py:28` | 已修复（2026-12-15：`summary` 支持 bucket+keyword+page/page_size，前端搜索/分页/命中计数；向后兼容；新增 API+vitest 用例） |
| F-18 | Low | 缓存时效 | 预检设备快照/凭据缓存 30s；设备状态或凭据在 30s 内变更可能延迟生效（与既有 TCP 30s 缓存同级） | `app/services/preflight_service.py:32` | 已修复（2026-12-15：新增完整成功结果缓存与 `invalidate_device`，设备增删改/测试台创建后清缓存；失败不缓存） |

---

## 2. 架构风险（R-01 ~ R-10）

> 与缺陷不同，这些是演进风险；处置排期见 `docs/reports/2026-12-04-project-review.md` §5。

| ID | 风险 | 证据 | 影响 | 状态 / 建议 |
|----|------|------|------|-------------|
| R-01 | pjsua2 代理"永生"注册表无上界 | `app/protocol/sip/sip_endpoint.py:63-68`；`sip_manager.py`；`bluegreen.py` | 24h/10 万呼叫后内存单调增长，与 N005 冲突 | 已修复（R-01-A 2026-12-17 24h 真机 soak PASS：86400.1s/289 采样/无错误；keepalive 201→5042，RSS 63.02→84.055 MiB(+21.035 MiB，远低于 1536 MiB 软阈值)，generation 1 无回收/崩溃/断言；周期负载 24 批 2400/2400 成功；lease 已释放；journalctl 命中 0；核验器 pass；证据 `docs/testing/sessions/2026-12-17-r01-24h-soak-result.md`。残余：受控回收阈值未真机自然触发仅单测；R-01-B 蓝绿 cell 离线实现 `bluegreen.py`+`sip_bluegreen.py`+44 tests，真机切换待后续 lease 验收；`docs/design/bluegreen-sip-cell.md`） |
| R-02 | Celery 每任务新建 event loop + NullPool | `app/workers/test_tasks.py:22-30,47-70` | 高并发下连接建立/销毁开销与 DB 抖动 | 部分修复（2026-12-05，worker 复用长生命周期 loop；NullPool 保留连接预算） |
| R-03 | 执行器巨石 | `app/engine/executor.py` 3,216 行；`_execute_single`、`_execute_default` 均超长 | 改动风险高、review/定位难 | 已修复（2026-12-15：拆分为 executor 644 行门面 + 6 模块且全部函数 ≤120 行（AST 守护）；行为保持 648 tests + 分层/兼容守护） |
| R-04 | 文本 NL 解析仍是主要入口 | ACTIVE text 60 条、307 warn（`unknown_action` 262） | "看起来有、实际跑不全" | 部分修复（2026-12-05，动作词表统一；60 条 text 待治理） |
| R-05 | flow 无断言自动派生 | `app/services/flow_graph/importer.py:31-80`；61 条 flow 全部 REVIEW，49 条无断言 | 图形化投入被卡住，flow 无法激活 | 已修复（2026-12-05，49 条补 126 断言；4 条激活、53 条待批） |
| R-06 | 证据只存 DB/本地盘 | `result_evidence`/`evidence_assets` 表 + `data/` | 大报文/截图/PCAP 撑大 DB，备份迁移困难 | 已实现并完成真实 MinIO 验证（2026-12-15/16：Local/InMemory/S3 SigV4、迁移已应用、record/backfill/read、GC+定时任务+evidence_assets 引用保护、流式上传/下载、预签名、evidence_assets、S3 lifecycle + smoke；修 Content-MD5/delete 误报/ensure_bucket；真实 MinIO smoke 10/10 + lifecycle apply/get/delete 通过并清理；PCAP/SIPp `--discover-local` 自动发现按文件名/mtime 与已关闭执行窗口唯一匹配，歧义/未匹配 fail-safe 跳过，显式 execution-id 覆盖，实测 sipp_logs 736 文件识别；残余：运行中执行不关联、时间戳/文件名约定风险、版本化桶/多节点/STS IAM、lifecycle 天数与 DB 保留期运维确认） |
| R-07 | 无可观测性 | 无 OTel/Prometheus/`/metrics`，仅 logging | 真机失败只能翻日志，无法量化慢步骤/不稳设备 | 部分修复（2026-12-15/16：`/metrics`+执行/进程指标、worker 快照聚合、JSONL span、OTLP HTTP/gRPC 4317（TLS/mTLS 热重载、-bin、partial split、重试 deadline/jitter）、真实四容器验证（targets/dashboard/Loki traces+worker 快照/回环绑定实证并清理）、systemd/compose api+worker 默认注入快照与 trace 环境并已安装宿主 api/worker unit、Promtail traces JSON pipeline 仅提升有界标签（span_name/span_status）且真实 `-check-syntax`/`-dry-run` 验证、真实本地 TLS/mTLS 证书轮换 E2E 通过（同一 exporter 自动 reload CA/客户端 cert+key，tls_reloads=1）、宿主 `ippbx` 用户同环境 worker 函数实跑写出快照+worker trace 且真实 API `/metrics` 合并输出 passed 计数（已清理）；残余：未执行真实业务测试任务、partial split at-least-once 默认关闭、热加载指纹依赖 mtime/size 且失败恢复仅 fake 测试/并发轮换未压测、span_name 流基数依赖 span 名称、compose/其他主机需重启生效） |
| R-08 | 认证强、授权弱 | 同 F-07 | 越权/误操作风险 | 部分修复（2026-12-15/16：细粒度 scopes 全写路由；OIDC discovery/JWKS/introspection/claims；Redis 共享吊销+`logout/revoke`；OIDC disabled 联动+共享缓存+epoch 失效+Lua CAS 原子写+Lua 原子读（entry+epoch 校验、旧条目/失配回源）+main lifespan pubsub/both 启停；无 EVAL 客户端 WATCH/MULTI/EXEC 事务回退（CAS 与一致读，WatchError 重试/安全 miss），仅无 EVAL 且无事务的 legacy 客户端保留 GET/compare/SET；本机 Redis 7.0.15 DB15、Docker Redis 8.10.0 TLS-only+ACL+DB14、真实 Redis 隐藏 EVAL 包装事务路径验证并清理；残余：legacy/minimal 非原子、ACL eval NOPERM 不降级、远程/Cluster/Sentinel/mTLS 轮换未测、Redis 故障窗口） |
| R-09 | 双部署路径漂移 | `docker-compose.yaml` + systemd + `scripts/deploy.sh`/`install.sh` | 服务名/环境变量/迁移步骤可能不一致 | 已修复（2026-12-15：以 scripts/systemd 为单一事实源，compose 补 pbx-log-receiver/migrate，deploy/install 动态派生，新增离线一致性测试与 CI 检查） |
| R-10 | 依赖不可复现 | `requirements.txt` 全 `>=`；`web/` 同时有 `package-lock.json` 与 `pnpm-lock.yaml` | 不同时间安装得到不同版本 | 已修复（2026-12-15/16：Schema v2 4 环境 cp312-linux-x86_64/aarch64/macosx_11_0_arm64/win_amd64；win lock=116−uvloop+colorama+tzdata=117 pins/117 sha256，pip --require-hashes --platform win_amd64 dry-run 117 包通过；无 blocked env；4 个 hashed lock 校验/生成器逐字节一致/CI+CNB --require-hashes/探测脚本 marker-aware；Linux aarch64 qemu 容器真机级验收 116 pin 离线安装成功、41 模块导入/功能冒烟通过、单测子集 89 passed+1 测试可移植性断言已修复；残余：macOS arm64/Windows x64 真机运行、Playwright 浏览器、全量测试/SIP 栈、pip-api 依赖未 pin pip） |

---

## 3. 用例有效性欠账（按 2026-12-04 只读核对）

> 复核方法见评审报告 §6.2。以下数量随修复批次变化，**以数据库与门禁实跑为准**。

| 项目 | 现状 | 影响 | 状态 |
|------|------|------|------|
| ACTIVE 总量 | 151 条（structured 73 / text 60 / case-spec 18 / flow 0） | 151 ≠ 151 条有效可执行 | 事实基线 |
| flow 断言缺口 | 61 条 flow 全部 REVIEW；49 条无任何断言节点；4 条零阻断（TC-FLOW-001/002/003/011） | 49 条不能激活，C8 门禁阻断 | 实施中（修复批次：从 `verify_method`+`expected_result` 批量派生断言，工作台机器检查/审批） |
| ACTIVE text 步骤告警 | 60 条全部有 warn，合计 307 条：`unknown_action` 262、`param_build_error` 45 | 文本用例执行覆盖不全，可能假绿/漏测 | 实施中（修复批次：统一动作词表；未收敛前不新增 text ACTIVE） |
| 模块 ACTIVE 覆盖为 0 | 告警验证 0/11、安全配置 0/8、系统工具 0/6、路由呼叫 0/4、自动总机 0/3 | 代码已实现 F501–F504/F601–F604/F701–F704/F901–F902，但无 ACTIVE 可执行证据 | 开放（补 ACTIVE 用例，优先 flow/structured） |
| 验证方式漂移 | 73 条 ACTIVE 使用「模拟线路」，前端下拉缺该项 | 编辑保存可能丢判据（同 F-01） | 实施中（同 F-01） |

---

## 4. 已知功能边界（非缺陷，需场景/硬件）

| 项目 | 现状 | 证据/说明 | 状态 |
|------|------|-----------|------|
| T.38 传真数据 | 仅完成 SDP 协商；非空传真数据抛 `NotImplementedError` | `app/protocol/sip/sip_media.py:618-641` | 阻塞（需真实 T.38 终端/网关与端到端场景） |
| 数字中继信令 | 平台不仿真 SS7/PRI/R2/FXO；`SipTrunkPlugin`/`E1TrunkPlugin` 为纯内存模拟。真实数字信令只能经外部 PEERGW 矩阵验证 | `app/capabilities/sip_trunk_plugin.py`；`app/capabilities/e1_trunk_plugin.py` | 阻塞（需硬件/外部矩阵；不得作为平台内真信令证据） |
| 三方通话/通话中 DTMF | FXS 环回台受能力/拓扑限制，三方拍叉与通话中 DTMF 仍 blocked | `app/services/analog_loop/`；评审 §1 模块 10 | 阻塞（需补充拓扑或话机侧能力） |
| F104 汇接 | 仅有部分场景，未端到端闭合 | 评审 §1 模块 1/10 | 开放（需专用汇接场景） |
| 24 小时稳定性 / 100 路真实并发 | 24h SIP soak 曾 PASS（2878/2878，见归档）；100 路历史上限 85/100，本轮未重跑；pjsua2 无上界（R-01） | 归档 `bug_tracker_archive.md`；`docs/protocol` 相关 | 开放/阻塞（先做 R-01，再重跑 24h + 100 路） |
| 完整视频 | 只有媒体协商/控制，未做端到端真机验收 | 评审 §1 模块 1 | 开放（需视频终端） |

---

## 5. 遗留开放项（沿用旧编号）

| ID | 严重性 | 问题 | 位置 | 状态 |
|----|--------|------|------|------|
| BUG-CALL-006 | Medium | TC-CALL-002/004 数据库 `test_steps` 与 `case_name` 语义错位（名为久叫无应答/遇忙，步骤为普通互拨） | `test_cases`（TC-CALL-002/004） | 开放（需按 `testcase_template/build_cases.py` 恢复场景） |
| BUG-CALL-007 | Medium | TC-CALL-015 被叫拒接（480）：平台无 `reject` 动作，实测为主叫等待后 CANCEL | `app/capabilities/sip_terminal_plugin.py`；`app/protocol/sip/sip_call.py` | 开放（需新增拒接动作并支持呼叫中触发） |
| BUG-FUNC-001 | High（产品侧） | PBX 呼出限制（call_barring）单行删除：UI 流程正常但服务器返回"删除呼出限制表失败"，行仍存在；level 1/2/3 均复现 | PBX 设备侧 | 阻塞（产品缺陷；临时用"清空所有"规避） |
| 设备 24 凭据 | Medium | 设备 24（198.51.100.21）SIP 账号/密码未配置，相关批次 10 例无法真正通过；平台白名单问题已修 | 设备侧 | 阻塞（需设备侧补登 489999/489995） |

---

## 6. 处置约定

- 新关闭缺陷必须完成门禁评估（`gate_backlog.yaml` 的 `sources` 或 `not-convertible` 理由），规则见 `docs/design/workbench-design-autotest-for-ippbx.md` §4.10。
- 归档文件只增不改；本文件关闭条目时，在归档中追加一行结论（日期 + 修复提交 + 验证证据），不要删除原行。
- 2026-12-05 修复批次（证据完整性、动作/验证契约统一、用例编写 v3/工作台）完成前，相关行保持"实施中"，**不得提前标已修复**。

---

## 7. Loop 实测问题（DSH 外环）

> 由 `scripts/loop` 自动维护：DSH 外环实测问题 → opencode 修复 → 门禁/部署 → DSH 复测；状态只由 loopctl 写（人工可用 `scripts/loop close/retry`）。

| ID | 严重性 | 类别 | 问题与影响 | 位置 | 状态 / 处置 |
|----|--------|------|-----------|------|-------------|
| LOOP-001 | minor | ui | 所有页面首屏请求 /favicon.ico 返回 404，浏览器控制台报错；页面：/ | `web/index.html:4` | 已修复（DSH 复测 pass，release `2c8aa0d920b0a692789d9fd8a628663392acf551`，L20261216-02） |
| LOOP-002 | major | regression | 系统设置 E2E 回归：3 条用例断言已移除的「测试连接/测试注册」按钮，system-settings.spec 失败；页面：/settings | `web/tests/system-settings.spec.ts:27`；`web/tests/system-settings.spec.ts:43`；`web/tests/system-settings.spec.ts:59` | 已修复（DSH 复测 pass，release `2c8aa0d920b0a692789d9fd8a628663392acf551`，L20261216-02） |
