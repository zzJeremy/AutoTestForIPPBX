# 用例执行前环境预检（preflight）

> 日期：2026-12-14｜范围：所有用例执行前的前置条件检查；与
> `docs/design/capacity-sipp-load.md` 的容量编码预检同源。

## 1. 目标

把“环境没准备好”从“用例失败”中分离：设备离线、Web/SSH 不可达、设备库不可用、
编码未启用等，统一在执行步骤前判定为 **SKIPPED + 明确原因**，不再跑到一半
才暴露，也不把环境问题算产品失败。

## 2. 模块与接线

- 模块：`app/services/preflight_service.py`
- 接线：`TestExecutor._execute_single` 在解析/执行步骤之前调用
  `run_case_preflight(test_case, context.repos, device_config)`；
  失败时写一条 `step_name=preflight` 的 SKIPPED 结果并终止该用例。
- 缓存：设备 Web/SSH/DB 检查 30s、`call_codec` 60s；TCP/SSH/DB 检查键包含
  `(检查项, device_id, host, port)`，目标地址/端口变化会立即重新探测；
  设备快照与已解密凭据按 `device_id` 缓存 30s（只存普通标量快照，不缓存 ORM
  对象），一批 49 条用例只做 1 次设备读取与 1 次凭据解密。
  成功的完整 `PreflightResult` 也按 `(device_id, checks, codecs)` 缓存 30s
  （返回深拷贝防止调用方污染）；失败结果不缓存，下次预检重新评估。
- 失效：设备 create/update/delete/testbed create 成功后调用
  `preflight_service.invalidate_device(device_id)`，清理该设备全部快照/凭据/
  TCP/DB/编码/成功结果缓存，避免 30s 内继续使用旧设备配置。
- 生产环境必须使用真实 `Device` 记录；单测/桩上下文无 Repository 时跳过预检，
  避免把桩环境误判为设备故障。

## 3. 检查项与自动推导

| 检查 | 触发条件 | 判定 |
|---|---|---|
| device | 所有绑定 device_id 的用例 | `Device.status == online` |
| web | 步骤含 `web/web_sub` 或验证方式含 Web网管 | Web 凭据存在 + `web_url` TCP 可达 |
| ssh | 步骤含 `ssh/execute` 或验证方式含 SSH命令 | SSH 凭据存在 + SSH 端口可达 |
| db | 验证方式含 CDR话单/告警日志/设备配置，或含 alarm 动作 | 设备 MySQL `SELECT 1` 成功 |
| codec | 用例文本/步骤/参数/预期结果中出现 G.711A/G.711U/G.729/G.722/G.723/AMR/AMR-WB/GSM/Opus | PBX `ippbx.call_codec` 对应 `enable=1` |

- 编码名从 `steps`（flow/case-spec/structured）、`parameters`、`test_steps`、
  `verify_points`、`expected_result` 中递归/正则提取；AMR-WB 优先于 AMR。
- 编码检查同时覆盖容量模板（`capacity_load` 的 codec 参数）和普通 SIP/编码用例。

## 4. 结果

- 通过：日志 `preflight passed: 预检通过：device=passed、web=passed...`，
  `device_config["preflight"]` 写入明细。
- 不通过：用例结果 `SKIPPED`，`step_name="preflight"`，`error_message` 以
  `预检失败：...` 开头；执行汇总计入 skipped，不计 failed。
- 预检自身异常同样按失败阻断，避免“检查器坏了但继续跑”。

## 5. 边界与后续

- 当前未做 SIP OPTIONS/中继链路/模拟线路硬件探活；这些需要按设备类型扩展
  checker（建议下一阶段加 `sip_probe`/`trunk_state`）。
- 未检查 lease 占用（由 `atip lease` 与 live/e2e 环境门控负责）。
- `call_codec` 检查依赖设备 DB 凭据；缺失时返回失败而非静默跳过（编码用例）。
