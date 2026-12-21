# capacity.sipp_load 容量场景实施说明

> 日期：2026-12-14｜范围：把容量/性能用例从“capacity 门禁 skip”升级为可执行、
> 可机器判定的 SIPp 负载场景。相关：`docs/design/case-authoring-v3.md`、
> `docs/bug_tracker.md` F-14。

## 1. 背景

此前引擎对 `case_type=性能/可靠性` 的 flow 用例直接 skip：
`容量/性能类用例未配置容量场景，禁止按单次呼叫执行；请使用 category=capacity
的场景模板（如 capacity.sipp_load）`。但仓库里并没有 `capacity.sipp_load`
模板/实现，TC-PBXAUX-019/020/031 只能记 N/A。

本实施补齐模板、动作、运行器与断言，并在真机执行受限规模负载。

## 2. 架构

```text
case-spec-v2 (category=capacity)
  capacity.sipp_load / capacity.codec_matrix
        │ compiled.steps: action=capacity_load
        ▼
SippPlugin.run_capacity_load
        │ 调用 scripts/capacity_sipp_load.py
        ▼
sipp-repo S3 权威链路 bin/pbx_relay_test.sh
  UAC@82 --REGISTER--> PBX(198.51.100.6)
       --98 字冠出局--> TGW --81 落地--> UAS@81
  内含 407 鉴权 / 媒体门禁 / PBX+TGW 双 CDR 对账
        │ 解析 PBX|codec|...|VERDICT → metrics
        ▼
AssertionEngine.capacity
  require: min_completed / max_failed / min_success_rate / verdict
```

### 2.1 为什么不重写 SIPp XML

`sipp-repo` 的 S3 是已真机验证的注册中继全编码链路（历史 200/5000 呼 ×
7 编码、并发 120 PASS），包含 PBX 的 407 双向挑战、BYE To-tag、98/81 字冠、
媒体门禁与双 CDR 校验。重写会重复踩坑，也违反 sipp-repo 的复用优先规则。
运行器只做参数编排与结果解析。

## 3. 模板与槽位

### 3.1 `capacity.sipp_load`

| 槽位 | 类型 | 默认 | 说明 |
|---|---|---|---|
| codec | enum | g711a | g711a/g711u/g722/g729/g723/amr/amrwb |
| ncalls | int | 100 | 本次总呼叫数 |
| concurrency | int | 50 | SIPp `-l` 并发（2026-12-14 按用户要求压到 50） |
| rate | int | 10 | SIPp `-r` 每秒呼叫（2026-12-14 按用户要求压低到 10） |
| talk_seconds | int | 10 | 通话时长 |

步骤：单个 `capacity_load`；断言：`type=capacity`，要求
`min_completed=${ncalls}`、`max_failed=0`、`min_success_rate=1.0`、
`verdict=PASS`。

### 3.2 `capacity.codec_matrix`

G711A + G729 + AMR 三段负载（G711 默认 100 呼/并发 50，G729/AMR 各 50 呼/并发 50；rate=10），
用于 TC-PBXAUX-019/031 的“G711≥100 路、G729/GSM/AMR 各≥50 路”验收。
GSM 不在 S3 编码表内，当前用 G729/AMR 覆盖可执行部分，文档中明确未覆盖 GSM。

## 4. 断言与证据

`capacity` 断言消费步骤结果中的 `data.metrics`：

```json
{"attempted":100,"completed":100,"failed":0,"success_rate":1.0,
 "duration_sec":130.2,"cps":0.77,"verdict":"PASS"}
```

- `verdict=PASS` 接受 `PASS_WITH_WARN`（双 CDR 全通、sipp 统计有假象的既有判定）；
- `provided` 缺失时 required 断言返回 inconclusive，不能伪装通过；
- 未知 require 字段返回 unsupported/inconclusive；
- 失败时输出 attempted/completed/failed/success_rate，便于定位。

## 4.1 编码预检（2026-12-14 新增）

`capacity_sipp_load.py` 在发起负载前查询 PBX `ippbx.call_codec`：
`g729 → G.729`、`amr → AMR`、`g711a → G.711A` 等，`enable=0` 直接返回
`success=false / error="DUT 编码未启用"`，不再把“编码未开”误跑成容量失败。
凭据取 `IPPBX_IPPBX_MYSQL_USER/PASSWORD`（worker EnvironmentFile）；缺失时预检
标记 `skipped`，不阻断但会在结果中注明。

## 5. 运行前置与清理

- 真机写/负载必须先 `atip lease 198.51.100.6 acquire --restore-plan ...`；
- 运行器需要 SSH 私钥（默认 `data/keys/capacity_sipp`，`IPPBX_CAPACITY_SIPP_KEY`
  可覆盖），该文件在 `.gitignore` 内，不入库；
- 运行器会清理 UAS 5080 端口上的非 sipp 占用、结束后 kill UAS；不改 PBX/TGW 配置；
- 负载结束后核对 81/82 无残留 sipp，释放 lease。

## 6. 已知边界

1. S3 编码表没有 GSM；需要 GSM 时先在 sipp-repo 补并验证场景。
2. 真机容量验收的完整指标（如 8h/24h、BHSA 36 万、100×100 中继）不在单次会话内；
   本轮执行的是受限负载（如 6000 呼/约 60s），结果只证明该规模下链路/媒体/话单闭环。
3. 设备存在微量竞态（迟到 200 / 481 约 1/5000）；严格 `max_failed=0` 时偶发
   单次失败需重跑，不能把一次 flaky 当容量结论。
4. 运行器是分钟级外部编排，执行器对 `run_capacity_load` 取消 45s 步骤上限，
   只受用例总时限约束。
