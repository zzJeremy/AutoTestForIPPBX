# R-01-B 蓝绿 SipManager cell / 零中断 socket 切换（离线实现）

> 状态：离线代码/CLI/单测已落地（未在 24h soak 期间做真机切换）。
> 对应整改项：`docs/design/risk-remediation-plan-20261215.md` §1.3 阶段 B。
> 代码：`app/protocol/sip/bluegreen.py`、`scripts/sip_bluegreen.py`；测试：`tests/protocol/sip/test_bluegreen.py`。
> 前置：R-01-A（keepalive 观测 + 软上限 + 空闲受控回收），见 `docs/design` 与 `tests/protocol/sip/test_keepalive_recycle.py`。

## 1. 架构

```text
/run/sipp/
  manager.sock -> manager.2.sock      # current（symlink；不支持 symlink 时为指针文件）
  manager.1.sock                      # 旧 generation（draining，等排空后退出/清理）
  manager.2.sock                      # 新 generation（active）
  bluegreen-state.json                # generation 元数据（last_generation / cells / pid / state）
  .bluegreen.lock                     # generation 分配互斥锁（fcntl.flock）
```

- **generation 独占 socket**：第 N 代 SipManager 监听 `<socket_dir>/manager.<N>.sock`，不共享 socket 文件。
- **current 原子切换**：客户端仍连接 configured `IPPBX_SIP_SOCKET_PATH`（默认 `<socket_dir>/manager.sock`）。
  切换时在 current 同目录创建临时 symlink，再用 `os.replace` 原子替换 current；文件系统不支持
  symlink 时自动回退为“同目录临时文件 + `os.replace`”的指针文件（内容为目标 cell socket 绝对路径）。
- **客户端行为**：已建立的旧连接继续由旧 cell 服务；切换后的新连接经 current 解析到新 cell。
  `SipClient` 自带断线重连（`sip_client.py:118-165`），新连接会解析到新 generation。
- **健康校验先于切换**：默认探测使用 `SipClient(socket_path)` → `connect` → `ping` →
  `disconnect`（带超时）；`ping` 返回 `running=false` 或 `exit_requested=true` 视为不健康。
  可通过构造参数注入 `probe(socket_path)`，单测全部使用 fake probe，不创建真实 socket。
- **旧 cell 不立即强杀**：切换成功后调用注入的 `drain_old(old_gen)`（best-effort）；默认仅把状态
  标记为 `draining`，由 R-01-A 空闲回收/显式停止/排空后退出，避免打断旧 cell 上的在途呼叫。
- **不调用 systemctl**：控制器/CLI 均不执行任何 systemctl 命令，也不触碰正在运行的 soak/lease 文件。

## 2. 流程

### 2.1 启动新 cell（provision）

1. `next_generation()` 在 `.bluegreen.lock` 的 `fcntl.flock(LOCK_EX)` 下扫描现有 socket/state/current，
   取 max+1，并将 `last_generation` 原子写回 state（失败/超时也不复用已分配 generation）。
2. 调用 `launcher(generation, socket_path)`（默认可用 `subprocess_launcher` 启动
   `python -m app.protocol.sip.sip_manager`，并注入环境变量 `IPPBX_SIP_SOCKET_PATH=<cell socket>`；
   `app/config.py` 的 `IPPBX_` 前缀环境覆盖会将其映射到 `settings.sip_socket_path`）。
   launcher 可返回进程句柄（含 `terminate/kill/wait/poll`）或命令列表/字符串（由控制器 Popen）。
3. 轮询等待就绪（`ready_timeout` / `poll_interval`）：要求 socket 文件出现，且（`require_health=true` 时）
   `probe(socket_path)` 返回真；若句柄提前退出立即失败。
4. 失败清理：停止新 cell 句柄（terminate → wait → kill）、删除新 cell socket 文件与 state 条目；
   **current 指针完全不动**；`last_generation` 保持单调不回退。
5. 成功返回 `{generation, socket_path, healthy: true, state: "ready", switched: false}`；
   只有显式 `switch=True` 或后续 `switch_current()` 才切换。

### 2.2 切换（switch）

1. 校验 generation 为正整数，目标 socket 存在（非目录）。
2. `require_health=true` 时执行 probe；缺失/不健康/探测异常 → `SwitchError`，旧 current 保持不变。
3. 记录旧 generation；原子替换 current 指针（临时 symlink + `os.replace`，失败回退指针文件）。
4. 更新 state：新 cell `active`，旧 cell `draining`（state 失败仅告警，不影响指针——指针是权威）。
5. 调用 `drain_old(old_gen)`（注入优先；异常被捕获并记录 `drain_error`，不会把已完成的切换回滚）。
6. 返回旧 generation（无旧指针返回 `None`）。

### 2.3 回滚（rollback）

`rollback(previous_generation)` 复用 `switch_current` 的校验/原子替换/旧 cell drain 逻辑，回滚目标
同样必须是存在且健康的旧 generation；切换失败保持当前 current 不变。

### 2.4 清理（cleanup / drain_and_stop）

- `cleanup_generation(N)`：拒绝清理当前 generation；停止本进程内已知句柄（若有），删除其 socket
  文件与 state 条目；不触碰 current 指针。
- `drain_and_stop(N, drain=..., remove_socket=...)`：显式排空/停止非当前 generation 的辅助方法，
  供运维脚本或后续 systemd 集成调用；拒绝停止当前 generation。

## 3. 环境变量（全部可选，无凭据）

| 变量 | 默认 | 说明 |
|---|---|---|
| `IPPBX_SIP_SOCKET_DIR` | `/run/sipp` | cell socket 与 state/lock 所在目录 |
| `IPPBX_SIP_SOCKET_PATH` | `<socket_dir>/manager.sock` | current 符号链接/指针路径 |
| `IPPBX_SIP_BG_READY_TIMEOUT` | `15.0` | provision 等待新 cell 就绪秒数 |
| `IPPBX_SIP_BG_POLL_INTERVAL` | `0.2` | readiness 轮询间隔秒数 |
| `IPPBX_SIP_BG_REQUIRE_HEALTH` | `true` | 是否要求 probe 健康（false 时仅要求 socket 存在，安全降级需谨慎） |
| `IPPBX_SIP_BG_PROBE_TIMEOUT` | `2.0` | 单次默认 probe（connect/ping）超时秒数 |
| `IPPBX_SIP_BG_STOP_TIMEOUT` | `3.0` | 失败清理时 terminate 后等待秒数，超时再 kill |
| `IPPBX_SIP_BG_LAUNCHER_CMD` | 空 | CLI 默认 launcher 命令模板；支持 `{generation}`、`{socket_path}` 占位符，未设置时用 `python -m app.protocol.sip.sip_manager` |

非法数字/布尔值会记录告警并回退默认值。日志只输出 generation、socket 路径与异常类型，不打印环境变量/凭据。

## 4. CLI 与运维 Runbook

所有命令输出 JSON；退出码：`0` pass / `1` fail / `2` blocked（环境/socket/未就绪）/ `3` invalid-input。

```bash
# 只读状态（不创建目录/不探测真实 socket）
venv/bin/python scripts/sip_bluegreen.py status --socket-dir /run/sipp --current-socket /run/sipp/manager.sock

# 预演（默认即 dry-run；不启动进程、不写 state/current）
venv/bin/python scripts/sip_bluegreen.py provision --dry-run
venv/bin/python scripts/sip_bluegreen.py switch --generation 2 --dry-run
venv/bin/python scripts/sip_bluegreen.py rollback --to 1 --dry-run

# 实际执行（必须显式 --apply 或 --execute）
venv/bin/python scripts/sip_bluegreen.py provision --apply            # 仅拉起并等健康
venv/bin/python scripts/sip_bluegreen.py provision --apply --switch   # 健康后立即切换
venv/bin/python scripts/sip_bluegreen.py switch --generation 2 --apply
venv/bin/python scripts/sip_bluegreen.py rollback --to 1 --apply
venv/bin/python scripts/sip_bluegreen.py cleanup --generation 1 --apply
```

参数校验：generation 必须为 `>=1` 整数；`--socket-dir` / `--current-socket` 拒绝包含 `..` 的路径穿越，
current 不能命名为 `manager.<gen>.sock`；`--apply` 与 `--dry-run` 互斥。

### 4.1 生产 systemd template 建议（本次不改生产 unit）

当前生产 `scripts/systemd/ippbx-test-sip.service` 直接监听 `/run/sipp/manager.sock`，不在本次改动范围。
后续蓝绿启用时建议新增 独立 template（由运维评审后落地），例如：

```ini
# 建议示例（未创建/未修改现有 unit）
[Unit]
Description=IPPBX SipManager cell %i (blue-green)
After=network.target

[Service]
Type=simple
Environment=IPPBX_SIP_SOCKET_PATH=/run/sipp/manager.%i.sock
ExecStart=/opt/AutoTestForIPPBX/venv/bin/python -m app.protocol.sip.sip_manager
Restart=on-failure
# 注意：template 实例不使用 Restart=always 自动回到旧 socket；由切换/清理流程控制生命周期

[Install]
WantedBy=multi-user.target
```

切换流程建议（ soak 结束、拿到 lease/维护窗口后）：
1. 用 systemd template 启动新实例（或 CLI `provision --apply` 的默认 launcher）；等待健康；
2. CLI `switch --generation N --apply` 原子切换 current；
3. 旧 generation 等待在途批次完成（R-01-A 空闲回收/停止），状态变为 stopped 后 `cleanup --generation old --apply`；
4. 回滚：`rollback --to <old> --apply`（目标 socket 仍需存在且健康）。
5. **禁止在 24h soak 运行期间执行切换/停止**；真机操作前按 `AGENTS.md` 申请 lease，
   不直接操作 `/run/sipp/manager.sock` 做压测。

## 5. 失败模式

| 场景 | 行为 |
|---|---|
| 新 cell launcher 失败/提前退出/超时/不健康 | 清理新进程句柄 + 新 socket + state 条目；current 不变；CLI exit 2 |
| 切换到缺失 socket | 抛 `SwitchError`（CLI exit 2），旧 current 不变 |
| 切换到不健康 socket / probe 异常 | 抛 `SwitchError`（CLI exit 2），旧 current 不变 |
| symlink 创建不支持 | 自动回退原子指针文件（current 为普通文件，内容为目标 socket 路径） |
| current 指针替换失败 | 抛 `SwitchError`（CLI exit 2），旧 current 保持不变 |
| `drain_old` 回调异常 | 记录 `drain_error` 告警，不影响已完成切换；运维可用 `cleanup`/R-01-A 处理旧 cell |
| 清理当前 generation | 拒绝并返回 invalid（exit 3），不触碰 current |
| state 文件损坏/丢失 | 读取告警并按空状态处理；仍扫描 socket/current 保证 generation 单调不回退 |
| 路径穿越/非法 generation/参数 | CLI exit 3，不执行任何写入 |

## 6. 与 R-01-A 的关系

- R-01-A 提供进程内观测（keepalive/RSS/代际 generation）、软上限与空闲受控退出；
  蓝绿 B 复用其“空闲退出/停止”语义作为旧 cell 排空出口，无需单对象 LRU。
- 默认 `drain_old=None` 时控制器只标记 `draining`，不强制终止旧 cell；可通过注入回调或在旧 socket 上
  执行 `set_busy(False)`/空闲等待/系统化停止实现排空。
- B 是可选零中断路径：没有切换需求时仍可仅依赖 A 的空闲回收 + systemd `Restart=always`。

## 7. 测试计划

- **离线（已跑）**：`tests/protocol/sip/test_bluegreen.py` 覆盖 generation 单调/并发锁、symlink 原子切换、
  指针回退、provision 健康等待成功/超时清理、不健康不切换、切换缺失/不健康保持旧 current、
  rollback、drain 回调、cleanup 拒绝当前、status/list_cells、路径/generation 校验、CLI dry-run/status/
  退出码/apply（fake launcher，不启动真实进程/socket/不调用 systemctl），并回归
  `tests/protocol/sip/test_keepalive_recycle.py`。
- **后续真机（soak 结束并取得 lease 后）**：
  1. 在 181 真实 SipManager 上拉起新 generation cell，确认 `ping` 健康与控制面通信；
  2. 执行一次真实 `switch` 并观察现有调用不中断、新连接落到新 generation；
  3. 旧 cell 排空/退出后确认 socket 清理与 `rollback`（目标健康时）可用；
  4. 记录证据到 `docs/testing/sessions/`（遵循 `docs/testing/TESTING_POLICY.md`）。
