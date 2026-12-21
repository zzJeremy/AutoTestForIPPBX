# R-01 / R-03 / R-06 拆分与整改设计（2026-12-15）

> 范围：仅设计，不含代码改动。对应 `docs/bug_tracker.md:55-66` 三个长期架构风险。
> 基线：`master 1a3d604f`；`app/engine/executor.py` 当前 **3,216 行**（评审时为 3,199 行）。
> 原则：行为保持、先观测再加边界、每阶段可独立开关/回滚、不把"证据缺失"当通过、不在仓库保存任何凭据。

## 0. 优先级总览

| 优先级 | 工作包 | 目标 | 估时 | 依赖/阻塞 |
|---|---|---|---|---|
| P0 | R-01-A 指标+软上限+空闲进程回收 | 消除无界增长引发的 24h soak 失败/崩溃风险 | 3–4 人日 | systemd 服务已 `Restart=always`；`SipClient` 已有自动重连；需确认批次边界（worker 不在执行中） |
| P0 | R-03-S0/S1 基线+低风险抽取 | 建立行为金样并先拆纯逻辑，降低后续改动风险 | 3–5 人日 | 现有 `atip unit` 基线全绿（3282 passed/0 failed，见 `docs/handoff/CURRENT.md:8`） |
| P0 | R-06-A 存储抽象+加列+本地实现 | 先收敛接口与元数据（URI/sha256），不改变现有读写 | 4–5 人日 | Alembic 需与模型同步；不引入新外部依赖即可上线 |
| P1 | R-01-B 蓝绿双 cell / 进程代际回收强化 | 回收不打断在途批次，24h/100 路可验收 | 5–8 人日 | 依赖 R-01-A 指标；可选 R-07 `/metrics`；单 socket 路由切换需改 `SipClient`/`SipTerminalPlugin` 接线 |
| P1 | R-03-S2/S3/S4 StepRunner/DefaultChain/VerificationAdapter 拆分 | `executor.py` 降至 ~800–1000 行门面，职责清晰 | 6–9 人日 | 依赖 S1 金样；必须小步合并、每步跑全量 `atip unit` |
| P1 | R-06-B MinIO/S3 实现+流式下载+回填+GC | 大对象出库，本地盘可水平扩展/可迁移 | 7–10 人日 | 需运维提供 S3 兼容端点与 bucket（凭据走环境变量，不入库）；断网时本地降级 |
| P2 | R-01-C 多 cell 分片扩缩容 | 按 UA/DUT 分片并支持横向扩展 | 8–12 人日 | 依赖 B；需路由表与 UI/运维改造；参照 `docs/design/PJSIP并发_进程级隔离_完整设计文档.md` |
| P2 | R-03-S5 收尾/删除兼容壳 | 删除迁移期包装与死代码 | 2–3 人日 | S2–S4 完成且全仓引用清零 |
| P2 | R-06-C 生命周期分层/预签名直连 | 冷数据降本、下载不再占 API 进程 | 3–5 人日 | S3 生命周期规则；预签名需鉴权前置与短 TTL 审计 |

---

## 1. R-01：pjsua2 代理"永生"注册表（无上界）

### 1.1 现状（代码事实）

- `app/protocol/sip/sip_endpoint.py:49-68`：`_PJSUA2_KEEPALIVE: list = []` 与 `pjsua2_keepalive()` 只 append，无长度上限、无淘汰、无指标。
- 注册点覆盖三类 SWIG 代理：`sip_call.py:101-103`（`_PjsipCall`）、`sip_user_agent.py:85-87`（`_MyCall`）、`sip_account.py:377-379`（`_PjsipAccountProxy`）。
- 设计动机正确：SWIG 代理 `thisown=0` 后 C++ 对象由 pjsua 生命周期释放，但 Python GC 回收 director 代理仍可能触碰已释放/存活 C++ 状态，在非 pjsua 线程析构会触发 pjlib assert/segfault（`sip_endpoint.py:49-62`，INFRA-002，见 `docs/design/bugfix-infra-002-sipmanager-crash-2026-07-13.md`）。
- 已有安全基础：专用单线程 executor（`sip_endpoint.py:203-220,421-464`）、线程注册（`:115-157`）、`stop()` 排空 + `libDestroy` + `thisown=0`（`:338-398`）、存活守卫 `endpoint_is_alive`（`:90-99`）。
- SipManager **本来已是独立进程**（`sip_manager.py:1-4,921+`；`scripts/systemd/ippbx-test-sip.service:14 Restart=always`），且 `SipClient._send` 具备断线重连（`sip_client.py:118-165`）。问题不是"单进程"，而是**该进程长期不重启，注册表随调用单调增长**。

### 1.2 为什么不能简单淘汰 / 短 LRU

1. **`thisown=0` 只阻止 C++ `delete`，不阻止 Python 代理析构**：GC 在任意线程执行代理的 `__del__`/SWIG director 清理仍会进入 pjlib 或访问 C++ 状态 → `os_core_unix.c:975` / `pjsua_call.c:2739` 断言或 segfault（`sip_endpoint.py:53-62`、INFRA-002）。
2. **存活对象被淘汰 = 破坏 C++→Python director 绑定**：`_PjsipCall`/`_MyCall`/`_PjsipAccountProxy` 正被 C++ 回调持有；提前丢弃 Python 引用会让迟到回调（`onCallState`/`onRegState`）访问失效代理。
3. **"已挂断/已删除"不等于回调静默**：pjsua 内部 worker 线程可能仍在回发迟到事件，现有 `stop()` 也必须"排空 executor + 等 0.2s"才清线程表（`sip_endpoint.py:370-373,400-419`）。短 LRU 无法给出这个静默屏障。
4. **不确定性无法靠容量数字解决**：只有在**整个 Endpoint 代际结束**（所有 UA/呼叫销毁 + executor 排空 + `libDestroy`）或**进程退出**时，全部 C++ 对象与 director 才确定消亡。前者可做受控"代际回收"，后者是 OS 级 100% 兜底。

### 1.3 目标设计

**推荐主路径：按代际回收的独立 SipManager 进程（已有进程模型上补生命周期管理）**

- **阶段 A（P0，低风险）— 观测 + 软上限 + 空闲回收**
  - 在 `sip_endpoint` 增加只读快照 `keepalive_stats()`：`count`、按代理类型计数、当前 generation、`rss_bytes`（`/proc/self/status` VmRSS）、活跃 UA/呼叫数（由 SipManager 提供）、uptime。指标先写结构化日志/状态文件，R-07 落地后接 `/metrics`（避免本项被 R-07 阻塞）。
  - 阈值（环境变量，默认保守）：`IPPBX_PJSUA2_MAX_KEEPALIVE=50000`、`IPPBX_PJSUA2_MAX_RSS_MB=1536`、`IPPBX_PJSUA2_RECYCLE_AFTER_CALLS=20000`、`IPPBX_PJSUA2_IDLE_RECYCLE_SECONDS=300`、`IPPBX_PJSUA2_RECYCLE_ENABLED=true`。
  - 超过软阈值时**不淘汰对象**，只置位 `recycle_requested` 并告警；`SipManager` 在**空闲且无活动批次**时执行受控重启：排空命令队列 → `stop()` 现有销毁路径（`sip_manager.py:890`、`sip_endpoint.py:338-398`）→ 关闭 socket → 以退出码 0 退出，由 systemd `Restart=always` 拉起新进程（新进程内存与 `_PJSUA2_KEEPALIVE` 全归零）。`SipClient` 自动重连现有逻辑覆盖短暂窗口（`sip_client.py:118-165`）。
  - 增加"批次占用"信号：worker/SipTerminal 在批次开始/结束发轻量 `busy/release` 命令（或由 SipManager 以"存在活跃 UA/通话 或最近 5s 有 CMD"判定空闲），保证不在用例执行中退出；正在执行时只延后重启。
- **阶段 B（P1，零中断）— 蓝绿双 cell**
  - 启动新 generation 的 SipManager（独立 socket `manager.<gen>.sock`），就绪后原子切换 `current` 符号链接/指针；旧 cell 仅排空在途批次后退出。适用于不允许出现 1–5s 重连窗口的场景；默认仍用 A 的进程内空闲退出，B 作为可选开关。
- **显式保留的"代际清理"（可选，默认关）**
  - `IPPBX_PJSUA2_RECLAIM_MODE=off|generation`。组级维护 `generation -> proxies`；仅当该代际所有 UA/呼叫已销毁且 Endpoint 已 `stop()` 排空后，才在 pjsip worker 线程上整体释放该代际列表。
  - 因 SWIG director 生命周期依赖无法仅靠静态代码证明，默认 `off`，必须通过 §1.5 的长稳/压测才允许开启；**任何单对象 LRU/定时逐条淘汰都不实现**。

### 1.4 配置与回滚

- 全部行为由上述环境变量控制；`IPPBX_PJSUA2_RECYCLE_ENABLED=false` 即退回当前常驻行为（仅保留只读指标）。
- 无数据库 schema 变更；回滚 = 关开关 + `systemctl restart ippbx-test-sip`。
- 不在文档/仓库写任何凭据。

### 1.5 测试与验收

- **单测**：快照计数随创建增长；`recycle_requested` 只告警不删对象；有活动 UA/呼叫时拒绝/延后退出；空闲时触发退出请求；generation 回收仅在关闭/排空后执行（mock 代理析构不得发生在 asyncio 线程）。
- **100 呼内存检查**：脚本驱动 100 次建 UA/呼叫/挂断（真实 SipManager，非 mock），采集进程 RSS 起点/峰值/结束与 `keepalive_stats().count`；断言无 SIGABRT、RSS 增量不超过配置上限，超过阈值触发回收后新进程 RSS 回到基线 ±10%。
- **长稳/24h soak**：沿用现有 soak 工具，记录每 5 min RSS/keepalive 曲线；验收：24h 无崩溃、无 `pj_thread_this`/`pjsua_call` 断言、内存无单调上升（允许平台期，回收次数可观测）。
- **回归**：现有 `tests/protocol`（648 用例）与 `atip unit` 全绿；回收窗口内 `_wait_for_sip_manager` 能等待重连。

### 1.6 Definition of Done

1. 指标可查（count/RSS/generation/触发原因），超阈值有告警日志；
2. 默认开启空闲进程回收，批次不中断，100 呼 RSS 检查与 24h soak 通过并留证据；
3. 关闭开关可完全回退；`bug_tracker.md` R-01 状态更新并附证据路径。

---

## 2. R-03：执行器巨石（`app/engine/executor.py`）

### 2.1 现状（代码事实）

`app/engine/executor.py` 3,216 行，核心路径集中在 `TestExecutor`（`:215`）：

| 区域 | 行号 | 职责 |
|---|---|---|
| 常量/插件返回契约 | `:120-174` | `_plugin_result_failed/_error` |
| `TestContext` / `_StepRunState` | `:67-128` / `:177-213` | 结果持久化、跨步骤状态 |
| 执行入口 | `:755-874` | `execute_test_case`、重试/心跳、SIP 等待 |
| `_execute_single` | `:875-1076` | 预检→抓包/PBX日志→解析→步骤循环→收尾异常/finally |
| 步骤执行 | `:1101-1230`, `:1716-1951` | `_run_step`、`_run_plugin_step`、跳过/告警/UA 解析 |
| 运行时采集 | `:309-714`, `:1324-1715`, `:2314-2368` | capture/PBX 日志/RTP/话机状态/Web 上下文/信令 |
| 验证收尾与证据 | `:1952-2407` | `_finish_with_verification`、`_inspect_verify_result`、SIPP 证据、`_persist_evidence` |
| 默认链 | `:2478-3037` | `_execute_default`、`_run_default_chain`、CDR 与默认验证 |
| 内置动作 | `:3038-3216` | `_execute_builtin` + `_builtin_*` |
| 批处理 | `:2407-2477` | `execute_batch` |

已拆出一部分：`step_resolver.py`、`step_flow.py`、`verification.py`（`VerificationRunner:392`）、`ua_lifecycle.py`、`progress.py`、`capture.py`、`preflight.py`。**四种格式（text/structured/flow/case-spec）最终都经 `_resolve_steps`（`:715-727` → `step_resolver.resolve_steps_reported`）归一为 step dict，再由同一 `_run_step` 执行**，因此不应按格式复制四套执行器；"格式 runner"只应存在于"解析/归一"边界。

### 2.2 目标模块边界（行为保持）

| 新模块 | 从 `executor.py` 迁出的内容 | 接口/约束 |
|---|---|---|
| `app/engine/executor.py`（门面） | `TestContext`、`TestExecutor` 构造/依赖注入、`execute_test_case`、`execute_batch`、`_execute_single` 编排（预检/生命周期/异常映射/广播）、`_wait_for_sip_manager` | 只做编排与兼容委托；保留现有公开方法签名供测试/worker 调用 |
| `app/engine/step_runner.py` | `_StepRunState`（或 `StepRunState`）、`_run_step`、`_run_plugin_step`、`_run_builtin_step`、`_auto_register`、`_resolve_step_ua_id`、`_record_skipped/_append_skipped/_skip_run_when_step`、`_track_after_success`、`_is_skippable_ua_not_found`、`_consume_capture` | `StepRunner.run(index, step, test_case, context, state)`；依赖浅注入 `repos/registry/progress/capture/collectors`，不捕获 `TestExecutor` |
| `app/engine/builtin_actions.py` | `_execute_builtin`、`_BUILTIN_HANDLERS`、`_builtin_*`（wait/off_hook/noop/analog_case/expect） | 以显式 runtime 对象接收 heartbeat/log/device_config；行为与现有 dispatch 完全一致 |
| `app/engine/runtime_evidence.py` | 抓包启停（`:648-714`）、PBX 日志（`:360-647`）、RTP/话机/Web 上下文（`:1407-1715`）、信令回读（`:2314-2368`）、SIPP 证据（`:2214-2313`）、`_persist_evidence`（`:2369-2405`） | `EvidenceCollector` 负责采集与持久化；验证器仍只消费现有 `verify_context`/`step_results` 结构 |
| `app/engine/default_chain.py` | `_execute_default`、`_default_status_check`、`_run_default_chain`、`_collect_default_cdr`、`_verify_default_*`、`_domain_of` | `DefaultChainRunner.run(test_case, context, device_config)` 返回 `TestResult`；复用 `StepRunner` 与同一验证/收尾适配器 |
| `app/engine/verification_adapter.py` | `_verify` 包装、`_inspect_verify_result`、`_merge_verify_results`、`_verify_sipp_assertions_only`、`_finish_with_verification` 的状态映射+落库 | `ResultFinalizer.finalize(verify_result, step_results, context, test_case)`：`VerificationRunner` 继续在 `verification.py`，本模块只做适配/状态判定/证据落库，避免循环依赖 |
| 解析边界（沿用+轻封装） | `step_resolver` 保持唯一归一入口；如需显式格式适配，新增 `app/engine/format_adapters.py` 仅包一层 `TextAdapter/StructuredAdapter/FlowAdapter/CaseSpecAdapter` → `resolve_steps_reported` | 不复制执行/验证逻辑；flow 的 `FLOW_FORMAT`/断言编译仍走现有 `flow_graph`、`verification` |

依赖方向：`executor → step_runner/default_chain/runtime_evidence/verification_adapter → verification/verifiers/step_resolver`；禁止新模块反向 import `executor`（`TestContext` 可下沉到 `app/engine/context.py` 或 `TYPE_CHECKING` 引用，拆分时优先下沉避免循环）。

### 2.3 实施顺序与门禁

1. **S0 基线**：记录 `atip unit` 结果、代表性用例 golden 输出（每格式至少 1 条 + 失败/跳过/证据缺失路径），统计当前函数行数；不改行为。
2. **S1 纯逻辑先行**：迁 `builtin_actions.py` 与 `runtime_evidence.py` 中无状态 helper；跑全量单测。
3. **S2 StepRunner**：迁步骤执行与 UA/跳过/告警逻辑；`executor._run_step` 保留一行委托，`StepRunner` 通过构造注入依赖。
4. **S3 DefaultChainRunner**：迁默认链与 CDR/默认验证辅助；保持返回类型 `TestResult` 与错误分支一致。
5. **S4 ResultFinalizer/VerificationAdapter**：迁验证收尾与状态映射；确保 `_persist_evidence` 语义（失败不影响结论但留存错误标记，见 §3.5）在适配层唯一实现。
6. **S5 收尾**：删除兼容包装（仅当全仓引用清零）、补架构测试（如 `executor.py` 行数上限、禁止新模块反向 import）。每步独立提交可回滚。

### 2.4 测试与可量化验收

- **回归**：每一步 `atip check` 全绿 + `atip unit` 与基线一致（当前 3313 total/3282 passed/0 failed/31 skipped，`docs/handoff/CURRENT.md:8`）；`tests/engine` 全量通过。
- **黄金路径测试**：新增/固化测试矩阵覆盖 text/structured/flow/case-spec、builtin+plugin 步骤、`run_when` 跳过、插件失败契约（注册失败不 mark_registered）、SIPP 用例、默认链、验证状态 passed/failed/skipped/inconclusive/missing 证据；拆分前后对同一组输入断言 `TestResult` 状态/`step_name`/error 摘要与 `verify_result.details` 一致（仅允许等价结构）。
- **可量化验收**：`executor.py` ≤ 1,000 行；单函数 ≤ 120 行（现状 `_execute_single` 约 200 行、`_execute_default` 约 176 行）；无循环 import（import-linter/architecture 测试）；`TestExecutor` 公开入口不变；行为差异 0。
- **风险**：主要是调用 `self._xxx` 隐式共享状态（`device_config`、`state.variables`、`context.device_config` 双写如 `:2361-2365`）。拆分时用显式 `runtime` 对象持有同一 dict 引用，禁止复制/重建，避免破坏 evidence 链。

### 2.5 Definition of Done

模块边界按表落地且无反向依赖；`executor.py` 行数与函数长度达标；全量门禁与黄金路径一致；`docs/bug_tracker.md` R-03 标已修复并附提交/证据。

---

## 3. R-06：证据存储（DB/本地盘 → 对象存储抽象）

### 3.1 现状（代码事实）

- **判据证据**：`result_evidence`（`app/models/result_evidence.py:15-36`）把完整 `payload` 存 JSON 列（`:34`），`digest` 列存在（`:35`）但 `executor._persist_evidence`（`executor.py:2369-2405`）未填 digest/摘要；写入失败只 warning 且不影响用例结论（`:2404-2405`）。
- **二进制/大文本证据分散本地盘**：截图（`config.py:103`, `web_page_plugin.py:347-361`, `web/page_base.py:413-430`, `TestResult.screenshot_path` `test_result.py:51`）、PCAP（`config.py:102`, `signaling_trace_plugin.py:69,97-114`）、SIPp 日志（`data/sipp_logs/`）、PBX 日志归档（`pbx_log_dir/evidence/<session_key>.jsonl.gz`，`pbx_log/session.py:222-230,497-504`；DB 仅 `archive_path/archive_sha256`，`models/pbx_log.py:144-148`；同时 `pbx_log_events` 存原始事件，可能撑大 DB）。
- **服务/兼容面**：`GET /api/report/evidence/{execution_id}` 返回 `ResultEvidenceResponse`（`report_api.py:130-154`, `schemas.py:241-256`）；PCAP 下载 `GET /api/signaling/pcap/{filename}`（`signaling_api.py`）；PBX 归档 `GET /api/pbx-log/sessions/{session_key}/export`（`pbx_log_api.py:547-565`）。目前无证据内容流式统一入口。

### 3.2 目标架构

**存储抽象（`app/services/evidence/storage.py`，新模块）**

```text
EvidenceStore(ABC)
  put(key, data: bytes | BinaryIO, *, content_type) -> StoredObject(uri, sha256, size_bytes)
  open_stream(key) -> AsyncIterator[bytes] / Iterator[bytes]
  stat(key) -> ObjectMeta | None
  delete(key) -> None
  presign_get(key, ttl_seconds) -> str | None   # 仅 S3 实现；本地返回 None
LocalEvidenceStore(root=settings.evidence_local_dir)  # URI: local://evidence/<key>
S3EvidenceStore(endpoint, bucket, prefix, access_key_env, secret_key_env, secure)  # URI: s3://<bucket>/<key>
```

- **Key 规范**（不可由用户输入直接拼路径）：`executions/{execution_id}/cases/{test_case_id}/results/{result_id}/evidence/{sha256}.{ext}`；二进制资产另加 `kind`（`screenshot|pcap|pbx_log_archive|sipp_log`）。对象内容寻址可去重；所有 key 仅含数字/十六进制/白名单字符，服务端校验。
- **选择与环境**：`IPPBX_EVIDENCE_BACKEND=local|s3`（默认 `local`）；`IPPBX_EVIDENCE_LOCAL_DIR`（默认 `data/evidence`）；`IPPBX_EVIDENCE_S3_ENDPOINT/BUCKET/PREFIX/REGION`；访问密钥只从环境变量或系统凭据注入，**文档/仓库禁止明文**。`IPPBX_EVIDENCE_INLINE_MAX_BYTES`（默认 16 KiB）：小 payload 可继续内联 DB 以兼容报告页，大 payload 与所有二进制走对象存储；所有行都写 `sha256`。
- **DB 变更（仅加列，兼容旧数据）**：
  - `result_evidence` 新增可空：`storage`（`db_inline`/`local`/`s3`）、`uri`（String 500）、`sha256`（String 64）、`size_bytes`（Integer）、`mime_type`（String 100）、`payload_digest`（可选，复用/补齐现有 `digest`）；旧 `payload` 保留可空。
  - 新增轻量 `evidence_assets`（`id, execution_id, result_id, test_case_id, kind, storage, uri, sha256, size_bytes, mime_type, created_at`）统一登记 screenshot/pcap/pbx_log archive/sipp log；`TestResult.screenshot_path`、`UgLogSession.archive_path` 保留为兼容展示字段（新值写 URI 或迁移后仍可解析）。
  - 迁移采用 additive Alembic + 模型同步，遵守 `alembic check` 门禁；不删除旧列。
- **读写路径**：`EvidenceService` 封装 `store + repos`。写：算 sha256 → 写对象存储（失败可按策略落本地 spool 重试）→ 写 DB 元数据（保存点隔离，沿用 `begin_nested`）；读：有 `uri/sha256` 走 `store` 流式读并校验（或流式透传+摘要审计），无则回退旧 `payload`/旧本地路径（双读期）。上传顺序保证"先对象成功再提交引用"，避免悬空引用。

### 3.3 API 与报告兼容

- 现有 `GET /api/report/evidence/{execution_id}` **保持字段与分页/过滤行为不变**；`ResultEvidenceResponse` 增量返回 `storage/uri/sha256/size_bytes/mime_type`（未迁移旧行可为 null），`payload` 小对象仍返回，大对象返回 `payload=null` + 元数据，前端按需拉内容。
- 新增统一内容端点（鉴权/权限沿用报告接口）：`GET /api/report/evidence/{execution_id}/items/{evidence_id}/content`（`StreamingResponse` 或短 TTL 重定向），落实 `Content-Type`/`Content-Disposition`/`ETag=sha256`；鉴权在发预签名之前完成，**列表接口不直接暴露预签名 URL**。
- PCAP/PBX 归档下载改为解析 URI 后由 `EvidenceStore.open_stream` 输出；保留原有 URL 与 media type，旧本地文件仍可读；路径逃逸校验继续保留（现 `pbx_log_api.py:553-559`、`signaling_api.py:16-25`）。
- 摘要校验：下载/恢复时可校验 sha256；篡改或不匹配返回明确错误并审计，不静默降级。

### 3.4 迁移/回填与 GC/保留

1. **M0 准备**：新增配置/接口/加列（nullable，无行为变化）+ LocalEvidenceStore；新写入可选 dual-write（新字段+旧 payload/旧文件继续写，保证回滚可读）。
2. **M1 回填脚本**（`scripts/evidence_backfill.py`）：按 execution/id 分批、可断点续跑、idempotent；干跑统计行数/字节/阈值；将大 payload 与 `data/screenshots`、`data/pcap`、`data/pbx_log/evidence`、`data/sipp_logs` 中**被 DB 引用**的对象上传并写入 URI/sha256/size；逐对象校验 sha256；不删除本地原件（保留只读副本直到观察期结束）。
3. **M2 切换读**：读路径优先对象存储，失败回退旧位置并记录告警；运行对比抽检（行数、sha 一致率 100%）。
4. **M3 切默认**：`IPPBX_EVIDENCE_BACKEND=s3`，`INLINE_MAX_BYTES` 生效；观察期后经审批再清理本地已迁移副本（脚本默认 dry-run，需显式 `--apply`）。
5. **GC/保留**：按 DB 引用做 mark-and-sweep（引用中的对象绝不删）；按 kind 设保留期（如 PCAP/SIPp 原始日志 30–90 天、PBX 归档按配置、判据摘要长期保留），删除前 dry-run 报告、宽限期（对象创建时间 > grace period，排除运行中 execution）、审计日志；S3 侧可配 lifecycle 作为第二道防线但不得替代 DB 引用保护。

### 3.5 失败语义（硬要求）

- **证据缺失 ≠ 通过**：验证器/收尾遇到必需证据不存在、读取失败、sha256 不匹配或对象存储不可用且无本地副本时，结果必须是 `inconclusive`/`failed`/`blocked`（遵循 strict 策略），禁止按 `passed` 处理；现有 `_finish_with_verification` 的"无证据不得 PASS"逻辑（`executor.py:2145-2195`）保持并补"读取失败"分类。
- **写入失败可见**：仍尽量不影响业务执行（沿用 `_persist_evidence` 隔离原则），但必须在结果/证据表记录 `evidence_write_error`（或 `evidence_status=incomplete`），并触发告警/重试队列；不得出现"执行显示通过但证据静默丢失且无标记"。可对必需证据启用强一致重试（有限次）后降级为 `inconclusive`。
- **降级**：S3 不可达时按开关允许本地 spool 暂存 + outbox 后台重传（记录 `storage=pending_local`），恢复后迁移并更新 URI；禁止在未校验前删除本地副本。
- **下载错误区分**：404（记录存在但对象缺失 → 503/410 语义可配置并告警）与 403/5xx 分离，前端/报告明确显示"证据缺失"而非空白。

### 3.6 测试与验收

- 单测：Local/S3（注入 fake S3 客户端或 moto）put/open/sha 校验、key 白名单与路径逃逸拒绝、inline 阈值边界、旧行无 uri 回退读。
- 失败语义：模拟对象缺失/读失败/sha 不一致 → 用例结果不为 passed；写失败记录标记并可重试；下载 404/503 映射。
- 回填：幂等重跑、断点续跑、干跑不写入、dry-run GC 不删被引用对象、保留期边界；迁移前后 `GET /api/report/evidence/{execution_id}` 对旧数据响应字段兼容（快照断言）。
- 鉴权/流式：未授权不可拿内容/预签名；大对象分块流式不一次性读入内存；`Content-Disposition` 非 ASCII 文件名沿用安全转义。
- 集成（可选/有 MinIO 环境时）：真实 MinIO 上传/下载/删除；不可达降级 spool；`alembic check` 无差异；`atip unit` 全绿。

### 3.7 Definition of Done

1. `EvidenceStore` 抽象 + Local/S3 实现落地，DB 存 URI+sha256+size/mime，旧数据双读兼容；
2. 新写入按阈值出库，回填工具完成生产数据演练（干跑+执行报告，sha 一致率 100%）；
3. 报告/PCAP/PBX 下载兼容或提供流式端点，缺失/校验失败不判通过；
4. GC 默认 dry-run、引用保护与保留期可配置；相关测试与 `bug_tracker.md` R-06 证据更新。

---

## 4. 跨项依赖与推进建议

- **建议顺序**：R-01-A（可观测+回收）→ R-03-S0/S1（黄金基线与低风险拆分）→ R-06-A（存储抽象）→ R-01-B / R-03-S2–S4 / R-06-B 并行（各自独立模块与测试域）→ P2 收尾。R-07 指标落地后可把三者指标统一暴露到 `/metrics`，但不作为前置阻塞。
- **共性门禁**：每阶段 `atip check`、相关单测 + `atip unit` 全绿；真实 SipManager/soak 需先 `scripts/atip lease`（按 `AGENTS.md` 真机边界）；证据落 `docs/testing/sessions/` 并过 `atip evidence`；不触及 `app/api/routers/case_crud.py` 与 `tests/api/test_case_spec_api.py`。
