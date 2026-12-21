# 基线测试记录：a8cbf32b（2026-11-24）

## 1. 目的与范围

- 目标：在干净 `a8cbf32b` worktree 上记录重构提交的真实基线，供阶段 0A/0B 对照。
- 范围：Python 安全子集；排除 `acceptance`、`integration`、`device`、`real_sip`、`benchmark`。
- 未覆盖：真机、pjsua2、完整覆盖率、前端 Vitest/vue-tsc/build/Playwright、生产部署。
- 结论：本次不能作为“重构已通过”的证据；只能作为代码级基线快照。

## 2. 环境

| 项目 | 值 |
|---|---|
| 代码 | `a8cbf32b`（detached） |
| worktree | `/tmp/opencode/autotest-baseline` |
| OS | Linux |
| Python | 3.12.3 |
| pytest | 9.2.0 |
| pjsua2 | 未安装 |
| asyncssh | 2.24.1 |
| PostgreSQL | 127.0.0.1:5433，`alembic current = e8f9a0b1c2d3 (head)` |
| Redis | `PONG` |
| 运行中的 API | `127.0.0.1:8003`，返回 401（鉴权已开启） |
| 运行中的 SipManager | `/run/sipp/manager.sock` 存在 |

## 3. 工作树与行尾

- `git worktree add` 后，部分文件在工作区显示 CRLF；提交 blob 使用 LF。
- 执行 `git add --renormalize .` 后，`git diff --ignore-space-at-eol` 无功能差异。
- 因此本次基线内容等价于 `a8cbf32b`，但索引有行尾归一化记录，未提交。
- 结论：不影响本次 Python 测试；不能把该 worktree 的索引状态直接提交回仓库。

## 4. 命令与结果

### 4.1 初始安全子集

```bash
cd /tmp/opencode/autotest-baseline
PYTHONPATH=. /opt/AutoTestForIPPBX/venv/bin/python -m pytest -q \
  -m "not acceptance and not integration and not device and not real_sip and not benchmark"
```

结果：

```text
22 failed, 1093 passed, 75 deselected, 1 xfailed in 74.40s
```

这 22 个失败包含 16 个 HTTP 集成测试（打到正在运行且已鉴权的 API）、3 个依赖 live SipManager 的插件测试、1 个缺失 pjsua2、2 个 SSH 插件测试。

### 4.2 隔离 HTTP 集成测试

`tests/test_case_api.py` 通过 `http://localhost:8003/api` 调用正在运行的服务；当前服务要求鉴权，测试登录使用默认管理员凭据未成功，所有请求 401。该文件没有 `integration` 标记，导致它混入单元测试子集。

验证命令：

```bash
IPPBX_API_URL=http://127.0.0.1:9/api PYTHONPATH=. \
  /opt/AutoTestForIPPBX/venv/bin/python -m pytest -q tests/test_case_api.py
```

结果：

```text
16 skipped in 0.08s
```

说明：401 发生在任何写操作之前，未修改运行中服务的数据。

### 4.3 隔离 SipManager 依赖

`tests/capabilities/test_sip_terminal_plugin.py` 默认会尝试连接 live `/run/sipp/manager.sock`；连接成功后，测试假设（“无后端”和“固定错误消息”）不再成立。

验证命令：

```bash
IPPBX_SIP_SOCKET_PATH=/tmp/opencode/no-manager.sock PYTHONPATH=. \
  /opt/AutoTestForIPPBX/venv/bin/python -m pytest -q tests/capabilities/test_sip_terminal_plugin.py
```

结果：

```text
41 passed in 41.81s
```

说明：该隔离路径仅用于测试；默认生产配置仍必须是 `/run/sipp`。用 `/tmp` 覆盖会触发 `test_sec_007_socket_path_not_in_tmp`，这是预期的安全约束，不是基线失败。

### 4.4 最终拆分基线

```bash
IPPBX_API_URL=http://127.0.0.1:9/api PYTHONPATH=. \
  /opt/AutoTestForIPPBX/venv/bin/python -m pytest -q \
  -m "not acceptance and not integration and not device and not real_sip and not benchmark" \
  --ignore=tests/capabilities/test_sip_terminal_plugin.py
```

结果：

```text
3 failed, 1055 passed, 16 skipped, 75 deselected, 1 xfailed in 29.94s
```

加上单独运行的 SIP 插件测试（41 passed）：

| 项目 | 数量 |
|---|---:|
| passed | 1096 |
| failed | 3 |
| skipped | 16 |
| deselected | 75 |
| xfailed | 1 |
| 总计 | 1191 |

## 5. 残余失败分类

### 5.1 缺失 pjsua2（环境/测试缺陷）

`tests/protocol/sip/test_infra002_gc_safety.py::TestSipCallGcSafety::test_gc_on_unregistered_thread_is_safe`

```text
ModuleNotFoundError: No module named 'pjsua2'
```

- 测试在 `pytest.skip` 守卫之后仍直接 `import pjsua2`。
- 当前环境未安装 pjsua2。
- 分类：环境 + 测试缺陷；阶段 0A 记录，阶段 3.4 修测试守卫。
- 不是业务代码失败。

### 5.2 SSH 插件测试与凭据要求不一致（测试漂移）

`tests/test_plugins.py::TestSshPlugin::test_mock_execute`
`tests/test_plugins.py::TestSshPlugin::test_inject_alarm`

```text
ValueError: SSH credentials not configured:
provide username/password explicitly or set IPPBX_IPPBX_WEB_USER / IPPBX_IPPBX_WEB_PASSWORD
```

- 基线代码的 `SshPlugin._resolve_credentials()` 已禁止硬编码默认凭据；缺失即抛错。
- 测试仍假设“无凭据时自动进入 mock 并返回 `[MOCK]`”。
- 当前环境还安装了 asyncssh，即使有凭据也会尝试真实连接，不会自动 mock。
- 分类：测试漂移 + 环境；阶段 0A.4/1.1 需要用 fake connection 或显式 mock 开关重写测试。
- 安全方向正确：不得为了测试通过而恢复默认凭据或静默 mock。

## 6. 本次基线不能证明什么

- 不能证明真实设备呼叫、SIP 信令、补充业务、网管、SSH 采集可用。
- 不能证明 API 层通过：`test_case_api.py` 是 live-service 集成测试，本次只验证了跳过路径。
- 不能证明前端可用：未运行 Vitest/vue-tsc/build/Playwright。
- 不能证明覆盖率达标：未运行 `scripts/ci/backend-checks.sh` 的 coverage 门槛。
- 不能证明“失败不报通过”：故障注入测试尚未建立，`executor.py` 的默认 passed 逻辑仍未修复。

## 7. 复现与后续

复现关键命令：

```bash
git worktree add --detach /tmp/opencode/autotest-baseline a8cbf32b
cd /tmp/opencode/autotest-baseline
git add --renormalize .
git diff --exit-code --ignore-space-at-eol

IPPBX_API_URL=http://127.0.0.1:9/api PYTHONPATH=. \
  /opt/AutoTestForIPPBX/venv/bin/python -m pytest -q \
  -m "not acceptance and not integration and not device and not real_sip and not benchmark" \
  --ignore=tests/capabilities/test_sip_terminal_plugin.py

IPPBX_SIP_SOCKET_PATH=/tmp/opencode/no-manager.sock PYTHONPATH=. \
  /opt/AutoTestForIPPBX/venv/bin/python -m pytest -q \
  tests/capabilities/test_sip_terminal_plugin.py
```

后续：

1. 0A.0 仍不完整：补跑 `scripts/ci/backend-checks.sh`、前端检查、真机冒烟，并在报告中追加。
2. 阶段 0A 先修测试隔离：给 `test_case_api.py` 加 `integration` 标记或改为 TestClient/独立测试库；SSH 测试注入 fake connection；GC 测试加 pjsua2 守卫。
3. 不要用本次基线宣称重构通过；报告中的 3 个残余失败必须在阶段 0A 关闭或转为显式 skip。
