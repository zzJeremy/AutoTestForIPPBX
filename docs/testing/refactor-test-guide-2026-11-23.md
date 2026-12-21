# 重构测试说明（R0 ~ M9，2026-11-23）

> 适用范围：第一批（R0-1 ~ R0-4、R1-1、R1-2、F-1、M1、M14、M2，第 1~8 节）、第二批（M3、M16、M17、M4、M5，第 9 节）、第三批（M15、M6、M7、M9，第 10 节）。第三批完成后即到计划中的 **G1 门禁**（第 10.5 节），M8 必须在 G1 通过后开始。
> 测试环境：Linux（与 `scripts/systemd/*.service` 一致，部署目录 `/opt/AutoTestForIPPBX`）。
> 计划与背景：`docs/design/refactor-plan-2026-11-23.md`

---

## 0. 先看这里

| 项 | 说明 |
|----|------|
| 验证状态 | 本次改动**没有在真实环境运行过**。开发机（Windows）只能做语法检查与部分纯逻辑验证，结果见第 3.1 节"开发机已验证"列 |
| 必须先处理 | ① 检查 bcrypt 版本（第 1.2 节）；② 执行数据库迁移（第 1.4 节）；③ 用例默认是「草稿」，**不激活就不会被执行**（第 6 节） |
| 会看到的数字变化 | 通过率口径改为「通过数 ÷ (总数 − 跳过数)」，历史批次的通过率会与之前显示的不同，这是预期行为 |
| 反馈方式 | 按第 8 节模板把结果贴回 |

---

## 1. 环境准备

### 1.1 代码与依赖

```bash
cd /opt/AutoTestForIPPBX
git pull origin master

python3.12 -m venv venv && source venv/bin/activate   # 已有 venv 可跳过
pip install -r requirements.txt -r requirements-dev.txt   # 第二批新增 requirements-dev.txt
```

### 1.2 bcrypt 版本检查（必做）

> 第二批已在 `requirements.txt` 加入 `bcrypt>=4.0,<5.0`。已有环境若之前装了 5.x，
> `pip install -r requirements.txt` 会自动降级；下面的检查用于确认。

```bash
pip show bcrypt | grep Version
```

- 若为 **5.x**：passlib 与 bcrypt 5 不兼容，即使密码很短，哈希时也会报 `ValueError: password cannot be longer than 72 bytes`。影响：M1 的密码相关测试失败，**线上「新建设备」接口返回 500**（这是已有问题，不是本次引入的）。
- 处理：`pip install "bcrypt<5"`，然后把 `bcrypt<5.0` 加进 `requirements.txt`（本次提交**未**修改该文件，需要确认后再加）。

### 1.3 前端依赖

```bash
cd web
npm ci
npm i -D vitest@^2.1.9     # M14 引入的单测框架；会更新 package.json 与 package-lock.json
cd ..
```

> 本次提交只在 `package.json` 里加了 `test:unit` 脚本，**没有**把 vitest 写进 devDependencies（避免与 lock 文件不一致导致 `npm ci` 失败）。上面这条命令执行后，请把更新后的 `web/package.json`、`web/package-lock.json` 一并提交。

### 1.4 数据库迁移（必做）

```bash
# alembic.ini 被 .gitignore 忽略，请使用部署环境自己的 alembic.ini
alembic current
alembic upgrade head
alembic current        # 期望：e8f9a0b1c2d3 (head)
```

验证新增的设备型号枚举值：

```sql
SELECT unnest(enum_range(NULL::devicemodel));
-- 期望包含：IPPBX100 IPPBX200 IPPBX600 IPPBX1200 ALL PBX_2U PBX_3U PBX_4U OTHER
```

> 迁移的 downgrade 为空操作（PostgreSQL 不支持删除枚举值）。回退代码后新枚举值留在库里不影响运行。

---

## 2. 静态检查

```bash
ruff check app tests
```

- 本次新增规则 `TID251`：`app/` 内导入 `app.main` 会报错（`tests/`、`scripts/` 不受限）。
- 若报错，请区分是本次改动的文件还是历史遗留问题（历史问题记录下来即可，M3 会统一处理）。

---

## 3. 单元测试

### 3.1 本次新增/修改的测试

```bash
pytest -v \
  tests/architecture/test_layering.py \
  tests/capabilities/test_plugin_lookup.py \
  tests/workers/test_active_case_filter.py \
  tests/security/test_device_credentials.py \
  tests/repositories/test_device_repo.py \
  tests/services/test_report_stats.py \
  tests/api/test_report_api.py \
  tests/protocol/sip/test_sip_validators.py \
  tests/web/test_login_flow.py \
  tests/security/test_security_regression.py
```

期望：**140 passed，0 failed，0 skipped**。

| 测试文件 | 用例数 | 覆盖模块 | 测什么 | 开发机已验证 |
|----------|-------:|----------|--------|--------------|
| `tests/architecture/test_layering.py` | 7 | M1、M2 | 包之间的依赖方向；禁止导入 `app.main`；**运行时无导入环**；检测器自检 | 7/7 ✅ |
| `tests/capabilities/test_plugin_lookup.py` | 16 | R1-2 | 插件通过注入的查找器协作；未注册不回退全局；ConfigApplier / PBXWebPlugin / page_base 的 SSH 插件注入链 | — |
| `tests/workers/test_active_case_filter.py` | 8 | F-1 | 仅「已激活」执行；跳过写 SKIPPED+原因；计数；全部跳过判 FAILED；开关关闭 | — |
| `tests/security/test_device_credentials.py` | 15 | M1 | 设备密码哈希、校验、旧明文兼容；模型上不再有密码方法 | — |
| `tests/repositories/test_device_repo.py` | 9 | M1 | 仓储层 create/update 自动哈希、不重复哈希 | — |
| `tests/services/test_report_stats.py` | 21 | M14 | 通过率口径、模块归类（含旧 domain 兼容）、各状态计数与排序 | 19 项核心断言 ✅ |
| `tests/api/test_report_api.py` | 10 | M14 | summary/detail/history/trend/domain-stats 返回内容；旧 domain 不再导致 500 | — |
| `tests/protocol/sip/test_sip_validators.py` | 27 | M2 | registrar/目标白名单；sip_manager 旧导入路径仍可用；注册表委托 | 24/27 ✅（其余 3 项需真实包导入） |
| `tests/web/test_login_flow.py` | 14 | M2 | 登录流程（成功、重定向、验证码、失败提示、无 page）；LoginPage 与自动重登录都走新流程 | 11/14 ✅（其余 3 项需真实包导入） |
| `tests/security/test_security_regression.py` | 13 | R0-1、M1、M2 | SEC-003 改用新密码函数；SEC-004 改从新路径导入 SippRunner；SEC-011 指向 routers | — |

**注意**：如果看到 `async def functions are not natively supported` 或大量 `skipped`，说明 pytest-asyncio 没装好，异步用例没有真正执行，不能算通过。

### 3.2 全量回归（与 CI 一致）

```bash
pytest tests/ \
  --strict-markers \
  --ignore=tests/acceptance \
  --ignore=tests/integration \
  --ignore=tests/test_closed_loop.py \
  --ignore=tests/minimal_closed_loop.py \
  --ignore=tests/e2e_full_flow.py \
  --ignore=tests/benchmark_real_device.py \
  --ignore=tests/benchmark_batch_register.py \
  -q
```

重点关注以下已有测试（被本次改动间接影响）：

| 测试 | 关联改动 |
|------|----------|
| `tests/test_plugins.py` | R1-2 插件注册注入 |
| `tests/protocol/sip/test_sip_manager.py`、`test_sip_ua_registry.py`、`test_concurrent_registration.py` | M2 校验函数迁移 |
| `tests/capabilities/test_sip_terminal_plugin.py` | M2 校验函数导入路径 |
| `tests/workers/test_reaper.py` | F-1 worker 改动 |
| `tests/test_case_api.py` | R0-1（需要后端运行在 8003，否则自动跳过） |

全量结果请与上一次 CI 结果对比：**新增的失败**才需要定位；历史就失败的用例单独列出即可。

### 3.3 前端

```bash
cd web
npm run test:unit        # 期望：32 passed（web/unit/reportView.spec.ts）
npx vue-tsc --noEmit     # 期望：无输出（无类型错误）
npm run build            # 期望：构建成功
```

### 3.4 前端 E2E（可选，需要前后端都在运行）

```bash
cd web && npx playwright test --reporter=list
```

- `web/tests/execution-monitor.spec.ts` 已按 M14 更新：统计卡片从 4 张变为 5 张（「错误」「跳过」拆开）。
- `playwright.config.ts` 的 `baseURL` 是 `http://localhost:8888`，请按实际前端地址调整。

---

## 4. 部署

```bash
sudo systemctl restart ippbx-test-api ippbx-test-worker ippbx-test-scheduler ippbx-test-sip
sudo systemctl status  ippbx-test-api ippbx-test-worker ippbx-test-scheduler ippbx-test-sip --no-pager
journalctl -u ippbx-test-api -u ippbx-test-sip -u ippbx-test-worker --since "10 min ago" | grep -iE "error|traceback|circular|ImportError"
```

期望：4 个服务都是 `active (running)`；日志中**没有** `ImportError`、`circular import`、`partially initialized module`。

> `ippbx-test-sip.service` 以 `python -m app.protocol.sip.sip_manager` 启动。M2 给 `app/protocol/sip/` 加了 `__init__.py`，启动方式不变，但请重点确认这个服务能正常起来。

---

## 5. 部署后功能验证

先取 token（鉴权默认开启）：

```bash
BASE=http://localhost:8003
TOKEN=$(curl -s -X POST $BASE/api/auth/login -H 'Content-Type: application/json' \
  -d '{"username":"<用户名>","password":"<密码>"}' | python -c 'import sys,json;print(json.load(sys.stdin)["access_token"])')
H="Authorization: Bearer $TOKEN"
```

### 5.1 R0-1 用例接口（删除重复的 case_api.py）

| # | 步骤 | 期望 |
|---|------|------|
| 1 | `curl -s -H "$H" "$BASE/api/case/list?page=1&page_size=5"` | 正常返回列表 |
| 2 | `curl -s -H "$H" $BASE/api/case/dropdowns` | 返回 12 组下拉 |
| 3 | `curl -s -H "$H" -o tpl.xlsx $BASE/api/case/template` | 下载到 Excel 模板 |
| 4 | 上传一个 >10MB 的文件到 `POST /api/case/import` | 返回 **413** |
| 5 | 前端「用例管理」新建、编辑、删除、批量改状态、导入、导出各一次 | 全部成功 |

### 5.2 R0-2 用例模板与设备型号

| # | 步骤 | 期望 |
|---|------|------|
| 1 | `curl -s -H "$H" $BASE/api/case/dropdowns`，看 `device_model` 组 | 包含 `IPPBX-2U统一网关`、`IPPBX-3U统一网关`、`IPPBX-4U统一网关`、`其他` |
| 2 | 新建一条用例，被测设备型号选「IPPBX-3U统一网关」 | 保存成功（迁移未执行时这里会报数据库错误） |
| 3 | `python testcase_template/build_cases.py` | 输出 `testcase_io 校验通过（102 个用例，0 错误）`，生成 `testcase_template/cases_generated.json`，**不覆盖** `cases.json` |
| 4 | 导入 `testcase_template/cases.json` | 202 条全部导入成功 |
| 5 | 下载模板，验证方式一列填 `SIP信令;CDR话单、RTP媒体` 后导入 | 校验通过（分号、顿号、斜杠都能分隔） |

### 5.3 R0-4 / M14 前端下拉

| # | 步骤 | 期望 |
|---|------|------|
| 1 | 执行监控、报告中心的「模块」筛选 | 选项为 13 个模块，含「中继对接」「路由呼叫」「结果报告」「增值功能」；选任一模块能筛出数据 |
| 2 | 用例编辑页「中继方向」「协议类型」 | 分别有「汇接」「PRI(DSS1)」，没有「转接」「PRI(QSIG/EuroISDN)」 |

### 5.4 R1-1 数据库会话迁移

| # | 步骤 | 期望 |
|---|------|------|
| 1 | `curl -s $BASE/health` | `{"status":"ok",...}` |
| 2 | 任意需要数据库的接口（如 5.1-1） | 正常 |
| 3 | 发起一次执行后打开执行监控页刷新 | WebSocket 连上后立即收到当前状态（`/ws/execution/{batch_id}` 的 `current_status`） |
| 4 | 制造一个会出错的写操作（如创建重复 case_id 的用例） | 返回错误，且之后的请求不受影响（事务正确回滚） |

### 5.5 R1-2 插件依赖注入

| # | 步骤 | 期望 |
|---|------|------|
| 1 | 执行一条 IVR 用例（自动总机） | 正常执行；日志中**没有** `SipTerminalPlugin not available` |
| 2 | 执行一条安全配置核查用例 | 正常执行；没有 `SshPlugin not available` |
| 3 | 执行一条带「应用并验证配置生效」的 Web 网管用例 | 三层验证有结果；日志中**没有** `SshPlugin not provided to ConfigApplier` |

### 5.6 F-1 仅「已激活」用例参与执行

| # | 步骤 | 期望 |
|---|------|------|
| 1 | 选 1 条「已激活」+ 1 条「草稿」用例一起执行 | 已激活的正常执行；草稿的结果为 **跳过**，原因「用例状态为「草稿」，仅「已激活」用例参与执行」 |
| 2 | 只选「草稿」用例执行 | 全部跳过，批次状态为 **失败**（不是通过） |
| 3 | 执行完成后查看批次 | `skipped_count` 等于跳过数；执行监控「跳过」卡片数字一致 |
| 4 | 设置 `IPPBX_EXECUTE_ONLY_ACTIVE_CASES=false`（写入 `/etc/sysconfig/ippbx-test`），重启 worker，重做第 1 步 | 两条都执行，没有跳过 |
| 5 | 恢复该开关（删除或设为 true），重启 worker | — |

### 5.7 M1 设备密码处理

| # | 步骤 | 期望 |
|---|------|------|
| 1 | `POST /api/device/create`，带 `sip_password` 和 `web_password` | 创建成功（若返回 500 且日志是 72 bytes 错误，见 1.2） |
| 2 | 查库：`SELECT sip_password, password_hash, web_password FROM devices ORDER BY id DESC LIMIT 1;` | `sip_password` 为 NULL；`password_hash` 以 `$2b$` 开头；`web_password` 以 `$2b$` 开头 |

### 5.8 M14 报告与首页

| # | 步骤 | 期望 |
|---|------|------|
| 1 | 首页 | 4 张卡片为真实数字（无数据显示「—」）；「功能域统计」为真实模块；「最近执行」为真实批次；不再出现 1250、94.2、EXEC-20260624 等写死的数据 |
| 2 | 报告中心总览 | 「功能域统计」图有数据，四种颜色：通过/失败/错误/跳过 |
| 3 | 报告中心切换「近 7 / 30 / 90 天」 | 功能域统计随之变化 |
| 4 | 打开一个包含跳过用例的批次报告 | 通过率 = 通过 ÷ (总数 − 跳过)；历史表有「跳过」列；结果表列名「错误/跳过原因」 |
| 5 | `curl -s -H "$H" $BASE/api/report/detail/<execution_id>` | 不返回 500；`domain_stats` 每项有 `errors`、`skipped` |
| 6 | 执行监控页 | 5 张统计卡片；批次列表有「跳过」列 |
| 7 | 导出 HTML 报告（`POST /api/report/export/<id>?format=html`） | 生成成功，域统计表正常 |

### 5.9 M2 循环依赖拆除（重点：真实设备）

| # | 步骤 | 期望 |
|---|------|------|
| 1 | 第 4 节服务启动检查 | `ippbx-test-sip` 正常运行 |
| 2 | 用白名单内的 registrar 注册一个 SIP 终端（执行一条基本呼叫用例） | 注册成功，呼叫正常 |
| 3 | 用白名单外的 registrar 或目标号码 | 被拒绝，错误信息含 `not in whitelist`（行为与改动前一致） |
| 4 | SIPp：`curl -s -X POST -H "$H" -H 'Content-Type: application/json' $BASE/api/test/sipp/run -d '{"scenario_id":"m2-smoke","scenario_file":"simple_uac.xml","target_ip":"<设备IP>","max_calls":1}'`，再查 `GET /api/test/sipp/status/m2-smoke` | 场景执行，`data/sipp_logs/` 生成 `m2-smoke_*` 日志（验证 sipp_runner 迁移） |
| 5 | Web 网管：执行一条 PBX 网管用例（会先登录） | 登录成功 |
| 6 | 自动重登录：在网管页面上让会话失效（设备上踢掉该会话或等超时），再执行一条网管用例 | 自动重新登录并继续执行，日志有 `Session expired (redirected to login), re-logging in` 和 `PBX login success` |
| 7 | 用错误的网管密码执行 | 报 `Login failed: ...`（错误信息与改动前一致） |

---

## 6. 已知问题与注意事项

| 问题 | 影响 | 处理 |
|------|------|------|
| bcrypt 5.x 与 passlib 不兼容 | 设备创建 500；M1 测试失败 | 见 1.2 |
| `testcase_template/cases.json` 202 条全是「草稿」 | F-1 之后执行会全部跳过 | 在用例列表批量改为「已激活」，或临时设 `IPPBX_EXECUTE_ONLY_ACTIVE_CASES=false` |
| 通过率口径变化 | 历史批次通过率与之前不同 | 预期行为 |
| `Device.set_password()` / `verify_password()` 已删除 | 外部脚本若调用会报 AttributeError | 改用 `app.security.device_credentials.set_device_password()` / `verify_device_password()` |
| `app.engine.sipp_runner` 已移到 `app.protocol.sipp_runner` | 外部脚本若用旧路径会 ImportError | 改导入路径 |
| `app.main` 中的数据库函数改为重新导出 | `from app.main import get_db_session` 仍可用 | 新代码请从 `app.db.session` 导入 |
| 首页「今日执行」改为「24 小时内执行」 | 文案变化 | 接口只支持按天数筛选 |
| 设备 SIP/Web 密码是单向哈希 | 平台无法取回明文去登录设备（目前没有代码读取，暂未出错） | 计划 M15 改为可逆加密 |
| `alembic.ini` 被 git 忽略 | 新环境需自备 | — |

---

## 7. 回滚

```bash
git log --oneline -3              # 找到本次提交
git revert <commit>               # 生成反向提交
git push origin master
sudo systemctl restart ippbx-test-api ippbx-test-worker ippbx-test-scheduler ippbx-test-sip
```

数据库无需回滚（新增的枚举值保留不影响旧代码）。

---

## 8. 结果反馈模板

```text
环境：<OS / Python / Node / PostgreSQL 版本>，bcrypt=<版本>
迁移：alembic current = <...>

[2 静态检查] ruff：通过 / 失败（粘贴输出）
[3.1 新增测试] passed=__ failed=__ skipped=__（失败项粘贴完整 traceback）
[3.2 全量回归] passed=__ failed=__ skipped=__；新增失败：<列表>
[3.3 前端] test:unit=__/32  vue-tsc=通过/失败  build=通过/失败
[4 部署] 4 个服务状态：<...>；日志异常：<无/粘贴>
[5 功能验证] 5.1 ✅/❌ … 5.9 ✅/❌（失败项写明步骤号、现象、日志）
[9 第二批] 9.1 CI 脚本 ✅/❌  9.2 新增测试 passed=__/46  9.3 功能验证 ✅/❌
[10 第三批] 10.2 新增测试 passed=__  10.3 功能验证 ✅/❌  10.5 G1 全量 passed=__ failed=__
```

---

## 9. 第二批：M3、M16、M17、M4、M5

### 9.1 CI 脚本（M3/M16/M17）

GitHub Actions 与 CNB 流水线调用同一组脚本，先在 Linux 上直接运行：

```bash
bash scripts/ci/backend-checks.sh
bash scripts/ci/frontend-checks.sh
```

| 检查项 | 期望 |
|--------|------|
| ruff 阻断检查（`E9,F63,F7,F82,TID251`：语法错误、未定义名称、导入 `app.main`） | 无输出、退出码 0 |
| ruff 完整规则 / B·BLE·C901 | 仅打印统计，**不会**使脚本失败。请把统计结果贴回，作为 M3 第二阶段（改为阻断）的基线 |
| pytest + 覆盖率 | 全部通过；末尾打印覆盖率表 |
| 重构模块覆盖率门槛 | `report_stats`、`sip_validators`、`login_flow`、`device_credentials`、`core/errors` 每个 ≥ 90%，否则脚本失败 |
| 前端 | 已提交 vitest 时跑 32 项单测；未提交时打印警告并跳过；随后 `npm run build`（含 vue-tsc）必须成功 |

收尾两步：

1. 把覆盖率表 `TOTAL` 行的百分比（向下取整）填到 `.coveragerc` 的 `fail_under`，提交。之后覆盖率只能升不能降。
2. 推送后在 CNB「云原生构建」页面确认 `backend-checks`、`frontend-checks` 两条流水线被触发并通过。`.cnb.yml` 按 CNB 常见语法编写，**未在 CNB 上实际跑过**；若语法报错，以 docs.github.com 为准调整该文件，脚本无需改动。

### 9.2 新增测试

```bash
pytest -v tests/core/test_errors.py tests/engine/test_plugin_registry.py tests/architecture/test_layering.py
```

期望：**53 passed**（27 + 19 + 7）。

| 测试文件 | 用例数 | 测什么 | 开发机已验证 |
|----------|-------:|--------|--------------|
| `tests/core/test_errors.py` | 27 | 12 类异常的 HTTP 状态码 / 结果状态；内置异常映射；5xx 不泄露内部消息；`app.web.exceptions` 类名、参数、消息不变；API 处理器输出与注册 | 32 项核心断言 ✅ |
| `tests/engine/test_plugin_registry.py` | 19 | 内置插件声明表；必需插件失败即抛出；可选插件失败跳过；PBXWeb→WebPage 回退；域绑定保护；`auto_discover` 幂等；单例不留半初始化状态 | 注册与绑定逻辑用真实插件名模拟 ✅ |
| `tests/architecture/test_layering.py` | 7 | 新增 `core` 包后的分层规则 | 7/7 ✅ |

另外请重点回归 `tests/test_plugins.py`、`tests/capabilities/test_sip_terminal_plugin.py`（插件注册与域绑定）以及所有引用 `app.web.exceptions` 的测试。

### 9.3 部署后功能验证

| # | 模块 | 步骤 | 期望 |
|---|------|------|------|
| 1 | M5 | 重启 worker 后连续执行两批用例，查看 worker 日志 | 第二批**不再**出现整组 `Plugin registered: ...` 刷屏（只在进程首次初始化时出现一次）；可能出现一次 `Plugin registered: WebPage`（自动发现的基础插件，正常） |
| 2 | M5 | 执行基本呼叫、补充业务、中继、告警、设备管理、安全配置各一条用例 | 分别由 SipTerminal / SipTerminal / SipTerminal / E1Trunk（无 E1 时 SshPlugin）/ PBXWeb / SshPlugin 执行，与改动前一致 |
| 3 | M5 | 卸载 playwright 或使其导入失败后启动 worker（可选） | 日志 `PBXWebPlugin not available: ..., fallback to WebPagePlugin`，服务正常启动 |
| 4 | M4 | 调用一个会触发网管自动化异常的接口（如对离线设备执行网管操作） | 返回对应状态码（502/504 等）与 `{"code":…, "message":"网管页面操作失败", "error":"…"}`，**不包含**内部细节；日志里有完整堆栈和 request_id |
| 5 | M4 | 普通 404 / 422 接口（如查询不存在的用例） | 与改动前一致 |
| 6 | M16 | 在一个分支故意引入语法错误并推送 | CI 失败（改动前 lint 步骤永远通过） |

### 9.4 行为变化（第二批）

| 变化 | 说明 |
|------|------|
| CI 会真正失败 | 改动前 flake8/black/isort 均以 `\|\| echo` 结尾，永不失败 |
| 路由中未捕获的领域异常 | 由统一的 500「internal error」改为按类型的状态码；5xx 仍只返回通用提示 |
| 插件注册 | `auto_discover()` 幂等；显式绑定的功能域不被覆盖；`_register_builtin_plugins` 保留为 `register_builtin_plugins` 的别名 |
| bcrypt | 锁定 `<5.0` |

---

## 10. 第三批：M15、M6、M7、M9

### 10.1 改动与开发机验证方式

M6、M7、M9 是大函数拆分，开发机无法运行 pytest，改用**新旧实现对比**验证（同一输入分别喂给旧代码与新代码，比较返回值和全部日志 / 外部调用）：

| 模块 | 拆分对象 | 对比规模 | 结果 |
|------|----------|----------|------|
| M6 | `VerificationRunner.verify`（264 行 → 51 行 + 12 个步骤） | 3000 组随机场景（验证方式组合、步骤结果、CDR/告警采集成功/失败、抓包数据、UA 回读、服务异常） | 一致；仅 389 组 `device_config=None` 不同（修复，见 10.4） |
| M7 | `step_parser._extract_params`（161 行 → 14 个提取器的表） | 304 条真实用例全文；859 个真实步骤 × 26 种动作；20000 条随机描述 | 零差异 |
| M7 | `StepResolver.build_step_params`（178 行 → 分发表）、`inject_missing_params`（106 行 → 补参表）、`resolve_steps` | 4760 次构参（真实步骤 × 随机主被叫/动作/配置）；304 条用例完整解析；3000 次补参 | 零差异（含日志） |
| M9 | worker `_execute_test_suite_async`（拆为 8 个函数/类） | 4000 组场景（用例缺失、状态、并发、执行异常、断点续跑、checkpoint 失败、teardown 失败） | 一致；仅 657 组"部分用例找不到且有可执行用例"不同（修复，见 10.4） |

M15：默认凭据移到配置，**默认值与原硬编码完全一致**。新增配置项（均可用 `IPPBX_<大写名>` 覆盖）：
`device_ssh_user/password`、`device_db_user/password`、`device_admin_user/password`、`device_web_user/password`、`device_factory_web_user/password`、`sip_default_password`、`provision_default_password`。

### 10.2 新增测试

```bash
pytest -v \
  tests/security/test_default_credentials.py \
  tests/services/test_verify_methods.py \
  tests/engine/test_verification_steps.py \
  tests/services/test_step_parser_extractors.py \
  tests/workers/test_suite_execution.py
```

期望：全部通过，另有 **1 项 xfailed**（`test_call_with_caller_in_parens_expected_behavior`，记录已知问题 K-1，属正常）。若它显示为 XPASS 并失败，说明 K-1 已被修复，按用例注释删除 xfail。

| 测试文件 | 测什么 |
|----------|--------|
| `tests/security/test_default_credentials.py` | 12 个默认值不变；`setting_or` 显式值/空字符串/None/被 mock 时的行为；环境变量覆盖；ConfigApplier、page_base、SIP 兜底密码读配置；静态守护：`app/` 不再有凭据硬编码默认值 |
| `tests/services/test_verify_methods.py` | 各种分隔符拆分；`VerifyService` 对分号分隔的方式逐个执行；导入校验与执行侧使用同一函数 |
| `tests/engine/test_verification_steps.py` | 拆出的 12 个步骤逐个测试；分号分隔方式的裁剪；`device_config=None` |
| `tests/services/test_step_parser_extractors.py` | 提取表顺序；27 种描述的参数提取；提取器只对对应动作生效；K-1 现状与期望（xfail） |
| `tests/workers/test_suite_execution.py` | 计数、断点、续跑；缺失用例计数修复；顺序/并发执行顺序；执行异常；完成事件 |

同时回归：`tests/engine/test_verification.py`、`test_verification_policy.py`、`test_step_resolver.py`、`test_credentials.py`、`test_ua_lifecycle.py`、`tests/test_step_parser.py`、`tests/test_verify_service.py`、`tests/workers/test_active_case_filter.py`、`test_reaper.py`、`tests/test_executor_template_compat.py`。

### 10.3 部署后功能验证

| # | 模块 | 步骤 | 期望 |
|---|------|------|------|
| 1 | M6 | 新建一条用例，验证方式填 `SIP信令;话机状态`（分号），激活后执行 | 两种验证都执行，结果里能看到两个验证器的结论；**不再出现**「未知的验证方法: SIP信令;话机状态」 |
| 2 | M6 | 执行基本呼叫、补充业务（前转）、告警、SSH 类用例各一条，与改动前的结果对比 | 通过/失败结论与改动前一致 |
| 3 | M7 | 执行 `cases.json` 中任意 10 条用例，对比执行日志中每步的 plugin/action/params | 与改动前一致 |
| 4 | M9 | 提交 3 个用例 ID，其中 1 个不存在（如 999999） | 批次 total=3、错误=1；改动前 total=2 |
| 5 | M9 | 执行过程中重启 worker，等待 `resume_stale_executions` 续跑 | 从断点继续，不重复执行已完成用例 |
| 6 | M15 | 在 `/etc/sysconfig/ippbx-test` 设置 `IPPBX_DEVICE_SSH_PASSWORD=<设备实际 SSH 密码>`，重启服务，执行一条带「应用并验证配置生效」的网管用例 | 三层验证使用新密码登录 SSH；未设置时行为与改动前一致（ExampleUser/ExampleSshPass01） |

### 10.4 行为变化（第三批）

| 变化 | 说明 |
|------|------|
| 验证方式分隔符 | 执行侧与导入校验一致，支持 `, ; 、 / ，；`；原先只认逗号 |
| `device_config` 为 None | 验证不再报「验证异常: 'NoneType' object has no attribute 'get'」 |
| 部分用例 ID 不存在 | 计为 error、计入批次总数并推进断点；原先被静默丢弃 |
| 默认凭据 | 值不变，改为可配置 |

### 10.5 G1 门禁（M8 开始前必须通过）

按计划，M8（执行器拆分，高风险）开始前需要在 Linux 环境确认此前全部改动正常：

```bash
bash scripts/ci/backend-checks.sh          # 全量单测 + 覆盖率
bash scripts/ci/frontend-checks.sh
pytest tests/test_executor_template_compat.py -v   # M8 的特征测试基础，必须全绿
```

并完成第 5、9.3、10.3 节的功能验证。

> **更新**：用户决定跳过 G1，M8、M10、M12 已完成（见第 11 节）。G1～G4 合并为第 11.5 节的一次性验证。

### 10.6 已知问题（未修改行为，待决策）

| ID | 问题 |
|----|------|
| K-1 | 「第三方C(631000)呼叫A(634997)」解析成被叫=631000（C 自己），执行时变成 A 呼叫 C，方向相反。当前 `cases.json` 有 29 个呼叫步骤命中，集中在补充业务（前转、呼叫等待等）。这些用例目前的通过/失败结论可能不可信，建议优先确认 |

## 11. 第四批：M8、M10、M12（高风险）

> 本批原计划在 G1/G2/G3 门禁之间逐个进行，按用户决定跳过中间门禁，**请把第 11.5 节当作 G1～G4 的合并门禁**，任何一项不通过先不要上线。

### 11.1 改动与开发机验证方式

| 模块 | 拆分对象 | 对比规模 | 结果 |
|------|----------|----------|------|
| M8 | `TestExecutor._execute_single`（288 行 → 74 行 + 9 个步骤方法）、`_execute_default`（251 行 → 95 行 + 6 个方法） | 4000 组随机场景：0～5 个步骤的随机组合（SIP/内置/WebPage/SSH/不存在的插件）、UA 解析的全部回退分支、自动注册成功/失败、插件成功/抛错/"UA not found"、默认链、CDR 采集成功/失败/异常、SIP/CDR 验证、抓包、重试 | 返回值、全部结果记录、进度广播、操作日志、插件调用、日志一致；69 组差异全部是 11.4 的修复 |
| M10 | `case_crud` / `case_import_export` 中的用例校验、转换、序列化 → `app/services/case_service.py`；`test_api` 中的提交/重试 → `app/services/execution_service.py` | 函数体由脚本逐字迁移（仅把错误类型换成 `FieldError`） | 架构分层测试 7/7 |
| M12 | `sip_terminal_plugin`（`execute`、`_register`、`_execute_udp`）、`ssh_plugin`、`web_page_plugin` | SIP 20000 组（SipManager 各类错误、重连、UA 缓存重注册、幂等注册各分支、FXS 凭据、UDP 回退与白名单）；SSH 8000 组；Web 8000 组 | 全部一致（SIP 首轮发现 1 处"重建失败后再重建一次"的行为差异，已改回与原实现一致） |

### 11.2 新增测试

| 文件 | 内容 |
|------|------|
| `tests/engine/test_executor_steps.py` | UA 解析 6 级优先级；可跳过的 "UA not found"；成功后的状态跟踪；domain 修复回归；依赖不可用 → SKIPPED 不重试 |
| `tests/services/test_execution_service.py` | 提交、默认值、投递失败标记 ERROR、重试的 404/400/成功、K-2 现状 |
| `tests/services/test_case_service.py` | 字段校验、枚举/整数/日期转换、更新时枚举转换、序列化；路由确实使用服务层 |
| `tests/api/test_test_api.py` | run/retry 与服务层衔接；503 / 400 状态码修复；SIPp 插件惰性初始化 |
| `tests/capabilities/test_plugin_split.py` | 三个插件的 dispatch 表；SIP 凭据解析、幂等创建、注册轮询、UA 恢复、UDP 回退；ntpq/ping 解析；备份检查两条路径；Web 登录与健康检查 |

同时回归（特征测试，**必须全绿**）：`tests/test_executor_template_compat.py`、`tests/capabilities/test_sip_terminal_plugin.py`、`tests/capabilities/test_sip_udp_fallback_boundary.py`、`tests/test_plugins.py`、`tests/test_case_api.py`、`tests/api/`、`tests/security/`。

### 11.3 部署后功能验证

| # | 模块 | 步骤 | 期望 |
|---|------|------|------|
| 1 | M8 | 执行基本呼叫、补充业务、中继入局（如"外部经SIP中继入局呼叫(631000)"）、闹钟提醒、Web 网管各 2 条用例，与改动前的执行记录对比 | 每步的结果记录（步骤名/状态/错误）与改动前一致 |
| 2 | M8 | 执行一条没有测试步骤的基本呼叫用例（走默认链） | 出现 `default_complete` 或 `default_verify_failed`，与改动前一致 |
| 3 | M8 | 执行时停掉 SipManager | 用例记为 SKIPPED（`sip_manager_unavailable`），不是 FAILED |
| 4 | M10 | 停掉 Redis 后调用 `POST /api/test/run` | 返回 **503** "Failed to enqueue test execution task"（原先 500）；执行记录状态为 ERROR |
| 5 | M10 | 在没有 SIPp 插件的环境调用 `GET /api/test/sipp/list` | 返回 **400** "SIPp plugin not available"（原先 500） |
| 6 | M10 | 前端新建、编辑用例；导入 Excel/JSON 用例 | 校验提示、保存结果与改动前一致 |
| 7 | M10 | 对已完成批次点「重试」 | 生成新批次并执行原用例 |
| 8 | M12 | 注册一个 FXS 分机（如 631000）和一个 SIP 分机（如 634997），互相呼叫、挂机 | 注册与呼叫正常；日志有 "FXS extension 631000 -> SIP account ..." |
| 9 | M12 | 执行过程中重启 SipManager | 日志出现 "Re-registering UA ... after SipManager restart"，后续步骤继续 |
| 10 | M12 | 执行 NTP 校验、Ping、备份检查用例各一条 | 结论与改动前一致 |

### 11.4 行为变化（第四批）

| 变化 | 说明 |
|------|------|
| 只有旧 `domain` 字段、无步骤的用例 | 原先 `'str' object has no attribute 'value'` 崩溃记 test_error；现在按 domain 选插件执行默认链 |
| 依赖不可用 | 抛 `DependencyUnavailableError` 的故障与 SipManager 不可用一样记为 SKIPPED、不重试 |
| `POST /api/test/run` 投递失败 | 500 → 503 |
| `/api/test/sipp/*` 插件不可用 | 500 → 400 |

### 11.5 合并门禁（G1～G4）

```bash
bash scripts/ci/backend-checks.sh          # 全量单测 + 覆盖率（含重构模块 90% 门槛）
bash scripts/ci/frontend-checks.sh
pytest tests/test_executor_template_compat.py tests/capabilities -v
pytest tests/acceptance -v                 # 真机冒烟（需 IPPBX 可达）
```

并完成第 5、9.3、10.3、11.3 节的功能验证。

### 11.6 新发现的已知问题（未修改行为，待决策）

| ID | 问题 |
|----|------|
| K-2 | 重试批次时投递给 worker 的 `device_config` 是 `None`（新执行记录上保存了原配置），重试实际按全局配置执行 |
| K-3 | `SshPlugin.supported_actions` 缺少已实现的 `capture_packets`、`configure_auto_backup`、`verify_backup_exists` |
| K-4 | 网管运维流程（升级固件、恢复出厂、端口镜像）打开的页面不关闭 |

## 12. 第五批：M11 精简版（SIP 协议层）

### 12.1 改动与开发机验证方式

| 文件 | 改动 | 对比 |
|------|------|------|
| `app/protocol/sip/sip_udp_client.py` | 同一个类内拆分：`invite` → `_invite_route` / `_resend_invite_with_auth` / `_complete_invite` / `_invite_failure`；`register` → `_build_register` / `_register_with_auth`；`_uas_handle_invite` → `_uas_dialog_loop` / `_uas_reply_reinvite` / `_uas_reply_bye`；6 份手写响应合为 `_build_response`；原因短语改为模块常量 `_REASON_PHRASES`。**私有方法全部保留**，原有协议层测试不用改 | 模拟 UDP 收发、按脚本回放随机响应序列（100/180/183/200/401/407/3xx/4xx/5xx/6xx/乱码/超时），15000 组：发出的报文、返回值、对话状态、鉴权缓存、日志一致 |
| `app/protocol/sip/sip_manager.py` | `create_ua` 与 `create_ua_batch` 共用 `_is_valid_ua_id` / `_ua_settings` / `_confirm_registered`；批量拆出 `_batch_account_configs` / `_create_uas_one_by_one` | 10000 组：返回值、异常、创建的 UA 配置、日志一致 |
| `app/protocol/sip/sip_user_agent.py` | 通话结束时保存信令事件失败改为 warning 日志 | — |

### 12.2 新增测试

`tests/protocol/sip/test_sip_layer_split.py`（33 例，已在开发机按新代码跑通）：原因短语表、registrar 解析、PBX/P2P 目标、各类最终失败消息、完整 INVITE 流程（407 鉴权后接通、5xx 重试一次、二次质询失败、P2P 的 401）、响应构造、来电应答、UAS 对话循环、两处异常日志、SipManager 共用方法。

同时回归（特征测试，**必须全绿**）：`tests/protocol/sip/`（尤其 `test_sip_field_anomalies.py`、`test_sip_message_anomalies.py`、`test_sip_protocol_compliance.py`、`test_sip_reinvite_handling.py`、`test_sip_manager.py`、`test_sip_user_agent.py`）、`tests/capabilities/test_sip_udp_fallback_boundary.py`、`tests/security/test_security_regression.py`。

### 12.3 部署后功能验证

新旧对比覆盖不到**重传时序和真实网络**，以下必须真机做：

| # | 步骤 | 期望 |
|---|------|------|
| 1 | 停掉 SipManager（强制走 UDP 回退），执行基本呼叫用例：注册 → 呼叫 → 应答 → 挂机 | 与改动前一致；日志有 "SipUdpClient fallback invoked"、"Resent INVITE with auth"（PBX 要求鉴权时）、"Sent ACK - Call established!" |
| 2 | UDP 回退下呼叫一个忙线/不存在的号码 | CallEvent 消息分别为 "Callee busy: 486 ..." / "INVITE failed: 404 ..."，与改动前一致 |
| 3 | 恢复 SipManager，批量注册 50 个分机（`create_ua_batch`） | 成功/失败数与改动前一致；非法 ua_id、不在白名单的 registrar 仍被跳过并记 warning |
| 4 | `pytest tests/acceptance -k "basic_call or forwarding" -v` | 通过 |

### 12.4 行为变化（第五批）

| 变化 | 说明 |
|------|------|
| 3 处静默吞掉的异常改为 warning 日志 | 收包回调（`SipUdpClient._handle_message`）、挂机后清理残留消息、保存已结束呼叫的信令事件。流程与返回值不变；如果 Linux 上出现这些 warning，说明原先就有被隐藏的错误，请把日志贴回 |

### 12.5 新发现的已知问题

| ID | 问题 |
|----|------|
| K-5 | `SipUdpClient.invite` 的 P2P 模式下，Request-URI 用的是 registrar 地址而不是 `p2p_target`（只有发送地址是被叫）。当前没有调用方使用 P2P 模式 |
