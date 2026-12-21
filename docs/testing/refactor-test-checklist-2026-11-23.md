# 重构待测试清单（Linux，2026-11-23）

> 逐项勾选；每项的详细命令与期望结果见 `docs/testing/refactor-test-guide-2026-11-23.md` 对应章节（「§」号）。改动内容见 `refactor-changelist-2026-11-23.md`。
>
> 按用户决定，原计划的 G1～G4 门禁合并到这一次测试。**标 ⚠️ 的是高风险项，失败先不要上线。**

## A. 准备（必做）

- [ ] A1 拉取代码：`git pull origin master`，确认 HEAD 为本次重构提交（§1.1）
- [ ] A2 安装依赖：`pip install -r requirements.txt -r requirements-dev.txt`（§1.1）
- [ ] A3 bcrypt 版本为 4.x：`python -c "import bcrypt; print(bcrypt.__version__)"`（§1.2）
- [ ] A4 前端：`cd web && npm ci && npm i -D vitest@^2.1.9`，并把更新后的 `web/package.json`、`web/package-lock.json` 提交（§1.3）
- [ ] A5 数据库迁移：`alembic upgrade head`，`alembic current` 为 `e8f9a0b1c2d3 (head)`；`devicemodel` 枚举含 PBX_2U/PBX_3U/PBX_4U/OTHER（§1.4）
- [ ] A6 ⚠️ **用例状态**：`cases.json` 202 条都是「草稿」。上线 F-1 后不激活就全部跳过——先批量激活要测的用例，或设 `IPPBX_EXECUTE_ONLY_ACTIVE_CASES=false`（§5.6）

## B. 静态检查与单元测试

- [ ] B1 `bash scripts/ci/backend-checks.sh`：ruff 阻断检查 + pytest 全量 + 覆盖率 + 重构模块 90% 门槛（§2、§3.2、§9.1）
- [ ] B2 `bash scripts/ci/frontend-checks.sh`：Vitest 32 例 + vue-tsc + build（§3.3）
- [ ] B3 首次 CI 后，把覆盖率实际值填进 `.coveragerc` 的 `fail_under`（M17）
- [ ] B4 新增测试单独跑一遍（失败时贴完整 traceback）：
  ```bash
  pytest -v tests/architecture tests/core tests/repositories tests/web tests/workers \
    tests/api/test_report_api.py tests/api/test_test_api.py \
    tests/capabilities/test_plugin_lookup.py tests/capabilities/test_plugin_split.py \
    tests/engine/test_plugin_registry.py tests/engine/test_verification_steps.py tests/engine/test_executor_steps.py \
    tests/protocol/sip/test_sip_validators.py tests/protocol/sip/test_sip_layer_split.py \
    tests/security/test_default_credentials.py tests/security/test_device_credentials.py \
    tests/services/
  ```
- [ ] B5 ⚠️ 特征测试（M8 / M12 / M11 的回归基准，**必须全绿**）：
  ```bash
  pytest -v tests/test_executor_template_compat.py tests/capabilities tests/test_plugins.py \
    tests/protocol/sip tests/security/test_security_regression.py tests/test_case_api.py
  ```
- [ ] B6 已知 xfail：`test_step_parser_extractors.py` 中 K-1 的 1 例应显示 XFAIL（不是 XPASS）

## C. 部署

- [ ] C1 重启 4 个服务：`ippbx-test-api`、`ippbx-test-worker`、`ippbx-test-scheduler`、`ippbx-test-sip`，状态均为 active，启动日志无 ImportError（§4）

## D. 功能验证（真机）

第一批（§5）
- [ ] D1 用例增删改查、Excel/JSON 导入导出正常（§5.1、§5.2）
- [ ] D2 前端设备型号等下拉与后端一致（§5.3）
- [ ] D3 非「已激活」用例显示 SKIPPED 及原因（§5.6）
- [ ] D4 报告页 / 首页：跳过数、错误数、通过率、功能域图（§5.8）
- [ ] D5 网管登录与配置下发（导入环拆除后，§5.9）

第二批（§9.3）
- [ ] D6 网管失败等领域异常返回对应状态码（502/504），5xx 不暴露内部信息
- [ ] D7 插件注册不重复、功能域归属正确

第三批（§10.3）
- [ ] D8 验证方式用分号分隔的用例正常执行（M6）
- [ ] D9 任选 10 条用例对比改动前的每步 plugin/action/params（M7）
- [ ] D10 提交含不存在 ID 的批次：total=3、错误=1（M9）
- [ ] D11 执行中重启 worker，续跑不重复（M9）
- [ ] D12 设置 `IPPBX_DEVICE_SSH_PASSWORD` 后三层验证用新密码（M15）

第四批（§11.3）⚠️
- [ ] D13 基本呼叫、补充业务、中继入局、闹钟提醒、网管各 2 条，每步结果与改动前一致（M8）
- [ ] D14 无步骤用例走默认链（M8）
- [ ] D15 执行中停掉 SipManager → SKIPPED（M8）
- [ ] D16 停 Redis 后 `POST /api/test/run` 返回 503（M10）
- [ ] D17 无 SIPp 插件时 `/api/test/sipp/list` 返回 400（M10）
- [ ] D18 批次「重试」正常（M10）
- [ ] D19 FXS 分机（631000）与 SIP 分机（634997）注册、互呼、挂机（M12）
- [ ] D20 执行中重启 SipManager，日志有重新注册并继续（M12）
- [ ] D21 NTP、Ping、备份检查用例结论不变（M12）

第五批（§12.3）⚠️
- [ ] D22 停掉 SipManager 走 UDP 回退：注册 → 呼叫 → 应答 → 挂机（M11）
- [ ] D23 UDP 回退下呼叫忙线/空号，失败消息与改动前一致（M11）
- [ ] D24 批量注册 50 个分机，成功/失败数一致（M11）
- [ ] D25 全程留意日志里新增的 3 种 warning（"failed to handle incoming SIP message"、"Draining stale messages after BYE failed"、"failed to keep signal events"），出现请贴回

## E. 真机冒烟

- [ ] E1 `pytest tests/acceptance -v`（需 IPPBX 可达）

## F. 回退

任何 ⚠️ 项失败且无法快速定位：`git revert <本次提交>` 后重启服务（§7）；数据库无需回退。基线也打了标签 `pre-refactor-2026-11-23`，可直接对比：`git diff pre-refactor-2026-11-23 -- <文件>`。

## G. 结果反馈（复制填写后贴回）

```text
环境：OS / Python / Node / PostgreSQL 版本；bcrypt=
A 准备：A1～A6 ✅/❌（A5 alembic current = ）
B1 后端：ruff ✅/❌；pytest passed= failed= skipped= xfailed=；覆盖率 总= %，重构模块门槛 ✅/❌
B2 前端：vitest  /32；vue-tsc ✅/❌；build ✅/❌
B4 新增测试：passed= failed=
B5 特征测试：passed= failed=（失败必须贴完整 traceback）
C 部署：4 个服务 ✅/❌；启动日志异常：
D 功能：D1～D25 逐项 ✅/❌（失败写步骤号、现象、相关日志）
E 冒烟：passed= failed=
D25 新 warning：无 / 有（贴日志）
```
