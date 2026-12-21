# 可执行用例回归测试方案（2026-11-30）

- 设备：PBX-6U `198.51.100.6`（平台 devices.id=1），FXS/FXO 环回测试台 board6 口 0-9
- 目标：把当前“已激活且具备可执行判据”的用例整合为一轮真机回归，覆盖正常呼叫、异常呼叫、SIP 协议、补充业务、中继出局，并对并发用例跑满固定轮次、记录呼损
- 判据：用例 PASS 需有平台报告/断言证据；BLOCKED 只用于外部条件不满足；并发按“接通数/总呼叫数”计算呼损率
- 边界：不修改路由/中继/CIC/Logger；只产生临时注册与呼叫，结束后清场并核对无残留

## 1. 用例分层

### A. 平台执行（API 执行管线，device_id=1）

| 组 | 用例 | 覆盖 |
|---|---|---|
| 基本呼叫 | TC-SCN-001、TC-SCN-002、TC-SCN-003 | IP↔IP 正常通话（5s/10s/反向） |
| 补充业务 | TC-SCN-004、TC-SCN-005、TC-SCN-006、TC-SCN-007 | 无条件前转登记/触发/撤销 |
| 中继出局 | TC-SCN-008、TC-SCN-009、TC-SCN-010 | SIP 中继出局与号码变换 |
| SIP 协议 | TC-SIP-001、002、003、004、005、006、007、008、009、013、016、017 | 注册/鉴权/注销/重注册/错误密码/基本呼叫序列/PRACK/Session Timer/CANCEL/OPTIONS/SDP-PCMA/DTMF |

共 22 条，全部为 `status=ACTIVE` 且有结构化步骤或已审批 case-spec。

### B. 模拟线路环回（Analog Rig CLI）

| 用例 | 场景 |
|---|---|
| TC-FXS-001 | FXS 被叫-应答-通话-主叫挂机 |
| TC-FXS-002 | FXS 被叫-被叫先挂机 |
| TC-FXS-003 | FXS 主叫-摘机拨号-通话 |
| TC-FXS-004 | FXS 被叫振铃中主叫取消 |
| TC-FXS-005 | FXS 久叫无应答释放 |
| TC-FXS-007 | 前置快检（逻辑 + 内置用户线连续性） |

`TC-FXS-008`（通话中 DTMF）为已知能力缺口，执行后按 BLOCKED 记录，不计产品失败。

### C. 并发用例（固定轮次）

| 用例 | 规定 | 本轮执行 |
|---|---|---|
| TC-FXS-006 | 10 路并发通话 + 串音 | **10 轮 × 10 路 = 100 呼**，逐轮记录成功/失败与呼损率 |

判据：每轮 10 路同时通话、串音比 < 0.15、全部释放；10 轮累计呼损率单独统计，任一轮失败保留原始证据并计入呼损。

## 2. 执行顺序

1. 只读基线：`analog_rig.py selfcheck`，确认 10 口空闲、应答 UA 注册、无活动通道。
2. 预约：`atip lease 198.51.100.6 acquire --restore-plan <本文件>`。
3. 平台执行 A 组：`verify_assertion_engine_live.py --device-id 1 --case-ids ...`。
4. 环回 B 组：`analog_rig.py suite --ports 0..9 --evidence-dir ...`。
5. 并发 C 组：10 轮 `analog_rig.py concurrent --ports 0..9`，逐轮落 JSON。
6. 清理：`analog_rig.py cleanup`，核对 10 口回空闲、无残留通道、无临时 UA。
7. 汇总：生成会话记录（逐用例结果 + 并发呼损表），释放预约。

## 3. 恢复方案

- 只产生临时呼叫与注册，不写设备配置；
- 结束后执行 `analog_rig.py cleanup`（hupall + resetUserLine + 轮询回空闲）；
- 核对 `fs_cli -x "show channels"` 为空、10 口状态为 0、应答 UA 489980-489989 无残留注册；
- 如中断，按同一清理步骤执行并释放 lease，不 `--force` 抢他人锁。

## 4. 证据

- 平台报告：`/tmp/opencode/executable-plan-<ts>/`（run/status/report/evidence JSON）
- 环回证据：`docs/testing/sessions/executable-plan-evidence/`
- 并发逐轮证据：同目录 `concurrent-round-XX.json`
- 会话记录：`docs/testing/sessions/2026-11-30-executable-regression-live.md`
