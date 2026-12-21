# 全量验证记录（2026-11-24）

> 运行环境：`198.51.100.8` Linux。Windows 仅作为共享目录访问入口，未部署项目。
> 本文记录本次“探索、实测、修复、回归”的过程与证据；最终结论以文末状态为准。

## 1. 环境

| 项目 | 值 |
|---|---|
| 项目目录 | `/opt/AutoTestForIPPBX` |
| OS | Linux 6.8.0-146-generic x86_64 |
| Python | 3.12.3 |
| pytest | 9.2.0 |
| Node / npm | v22.23.1 / 10.9.8 |
| bcrypt | 4.3.0 |
| Alembic | `b4c5d6e7f8a9 (head)` |
| PostgreSQL / Redis | active |
| API / Worker / Scheduler / SipManager | active（验证开始时） |
| 本地 SIP 服务器 | `autotest-asterisk`，Asterisk 22.9.0，`198.51.100.8:15082` |

## 2. 初始基线

- 隔离 live API 与 live SipManager 后运行 `scripts/test-unit.sh`：
  - `1200 passed, 16 skipped, 1 xfailed`
  - 唯一失败来自测试时把 `IPPBX_SIP_SOCKET_PATH` 覆盖到 `/tmp`，触发 SEC-007 安全断言；这是测试隔离方式问题，不是生产路径失败。
- `tests/test_case_api.py` 原先是 live-service 写操作测试，却混在单元测试中，且默认使用硬编码密码：
  - 已改为 `integration` 标记 + 显式 `IPPBX_RUN_LIVE_API_TESTS=1` 才运行。
  - 只创建唯一临时用例，并在模块结束时清理，不再修改任意现有用例状态。
- Ruff 阻断规则通过；完整 `ruff check app tests` 的存量问题已逐项清理。

## 3. 运行时安全修复

- 发现 API 进程启动时间早于当前认证源码约 2 小时，且 `/etc/sysconfig/ippbx-test` 中 `IPPBX_AUTH_ENABLED=false`。
- 旧进程表现为错误密码/未知用户登录仍返回 200 并签发 JWT；HTTP/WebSocket 未认证可访问。
- 当前源码离线验证会拒绝错误凭据；启动校验也会拒绝关闭鉴权且未显式 opt-in 的配置。
- 已在 181 完成：
  - 备份 `/etc/sysconfig/ippbx-test`。
  - 文件权限收紧为 `600`。
  - `IPPBX_AUTH_ENABLED=true`。
  - 轮换 JWT secret。
  - 轮换原 4 位弱登录密码；新密码仅保存在 181 的 `/etc/sysconfig/ippbx-test`，不写入本文或版本控制。
  - `scripts/check-env.sh` 增加 fail-closed 鉴权、JWT secret 长度、登录密码长度和文件权限门禁。
  - 应用启动校验增加登录凭据存在性与最小 16 位密码要求。

## 4. 已修复并验证的问题

### 4.1 API 与设置

- `/api/settings` 不再返回 `databaseUrl`、SIP/设备密码或带密码的 Redis URL 明文；返回掩码/`None` 与 `has_secret`。
- 敏感设置使用 Fernet 静态加密，密文前缀 `enc:v1:`；缺密钥/错误密钥 fail-closed。
- 181 已配置 `IPPBX_SETTINGS_ENCRYPTION_KEY`，完成历史明文迁移；二次 dry-run 显示 `migrated=[]`、`already_encrypted=[databaseUrl,sipPassword,ippbxPassword]`。
- PUT 忽略掩码占位，避免把 `********` 写回真实 secret。
- 设置接口端口改为运行时实际值 `8003`。
- device/test/report 列表非法枚举筛选由 500 改为 400。
- `/api/test/results/{id}` 增加分页与状态筛选；不存在的执行返回 404。
- `/api/report/results/{id}` 与 compare 对不存在执行返回 404。
- AuthMiddleware 错误响应统一为 `{code,message,data}`，保留 `WWW-Authenticate`。
- OpenAPI 增加 BearerAuth scheme。

### 4.2 执行与步骤

- K-1：呼叫步骤支持 INVITE、A/B 角色、跨步骤角色与未编号文本；真实数据原 29 个错误被叫全部消除。
- StepResolver 默认阻止意外自呼叫，支持显式 `allow_self_call=true`。
- `web_sub` 不再静默跳过，动态映射到 PBXWeb；缺失插件明确报错。
- K-2：重试 payload 保留原 `device_config`。
- K-3：SSH 插件动作清单补齐抓包/自动备份/备份校验。
- K-4：固件升级、恢复出厂、端口镜像流程在 finally 关闭页面。
- K-5：P2P INVITE/ACK Request-URI 使用 `p2p_target`。

### 4.3 SIP 与 SIPp

- F210 闹钟撤销码由错误的 `*56#` 修正为 `#55#`；新增周期闹钟构造与边界校验。
- DD 语义在需求/数据库设计/用例中存在冲突，本次只校验两位数字 `00–99` 并透传，不猜测星期/日期含义。
- SIPp `fieldN` 参数改为生成安全注入 CSV；普通泛型参数使用 `-key`。
- SIPp 统计解析改为按 CSV 表头读取累计列；正常退出后清理活动进程登记。

### 4.4 本地真实 SIP / SIPp 冒烟

新增两个 opt-in 集成测试，不使用 mock：

```bash
IPPBX_LOCAL_ASTERISK=198.51.100.8:15082 \
  venv/bin/python -m pytest \
  tests/integration/test_local_asterisk.py \
  tests/integration/test_local_sipp.py -v -s
```

结果：`2 passed`。覆盖：

- `SipUdpClient` 对 Asterisk 真实 INVITE → 200 → ACK → BYE。
- SIPp内建 UAC 对 Asterisk 真实呼叫，1/1 成功。

## 5. 已完成的治理

- 验证器缺失数据 fail-open、CDR/告警时间隔离、默认链 CDR 已修复。
- F011 暂停/继续、F012 单例重试、N007 混合顺序/并发断点恢复已实现。
- 抓包/信令、IVR、安全核查、路由配置、运维操作的假成功已改为 fail-closed/partial。
- 前端 WebSocket token、报告导出、Playwright 登录态、系统日志页、用户管理页已完成。
- 数据库迁移已应用，四服务已重启，线上鉴权/API/RBAC/日志冒烟复测通过。

## 6. 已完成回归证据

- SIP 协议 + SIPp 单测：`618 passed`。
- 架构 + core + security：`149 passed`。
- API + execution + worker：`151 passed`。
- 验证器/采集器/默认链：`203 passed`。
- 本地真实 SIP/SIPp：`2 passed`。
- 集成套件（真实 PBX 测试显式门禁后）：`21 passed, 15 skipped`。
- 报告导出：PDF/HTML/CSV 均生成真实对应格式文件。
- 后端 CI：`1730 passed, 22 skipped`；总覆盖率 `54.18%`，重构模块覆盖率 `95%`；Ruff 阻断与完整 `app tests` 检查通过。
- 前端 CI：`61/61` Vitest、`vue-tsc`、Vite build 通过；只读安全 Playwright `68/68` 通过。
- 线上只读/临时数据冒烟：错误密码 401、管理员登录/RBAC 列表/日志 200、WebSocket token 鉴权、用例 CRUD/导入、设备 CRUD、PDF/HTML/CSV 导出、真实 PCAP 下载均通过。
- 线上暂停/继续：wait-only 临时用例 pause→paused→resume→terminal 通过，临时用例/执行/结果已清理。
- 线上 RBAC：临时 operator 创建/登录/403/禁用/改密/删除、最后管理员 409 均通过，临时用户已清理。
- SipManager 停止时 UDP fallback 对 Asterisk 的真实 INVITE/ACK/BYE 通过（`1 passed`）；重启后 SipManager active、API `/health` 200；REGISTER fallback 因本地 Asterisk 测试端点未配置 AOR/auth 无法做真实注册，保留单元覆盖。
- 真机 `198.51.100.1` 复测：ICMP/SSH/HTTP/HTTPS/MySQL/SIP 均可达；注册 + 4 条真实呼叫流程 `9 passed`，CDR 行数 12→16。
- 真机 Web 网管：验证码从 canvas `data-code` 自动填充成功；`device_web_*` 登录 PASS，`/pbx/views/systemStatus/frame` 机框结构只读可读；修复 PBX 凭据优先级（device_config → device_web_* → ippbx_web_*）和设备状态路由，`138 passed`。
- 本地高并发：100 次呼叫 `100/100`；带 2s 通话的 100 次峰值并发 41；600 次 soak `600/600`，无 SIP 错误/重试，Asterisk 未崩溃。
- Alembic：已应用 `f1a2b3c4d5e6`、`a2b3c4d5e6f7`、`b4c5d6e7f8a9`，当前 head 为 `b4c5d6e7f8a9`；`PAUSED`、`test_case_ids JSONB`、`users/userrole` 已确认。

## 7. 2026-11-25 续验记录

- 设备凭据：新增 `sip_password_encrypted` / `web_password_encrypted`，复用 Fernet 密钥；API 仅返回 `has_secret`。
- 设备选择：`ExecutionRequest.device_id` 可从 DB 解密并解析 registrar/凭据；步骤构建优先使用设备 registrar。
- live 设备选择：临时设备 + 真实注册用例 `1 passed`，临时数据已清理。
- 真机验收：`tests/acceptance` **13/13 通过**，覆盖注册、基本呼叫、P2P、项目调用链及三类前转。
- 真机前转：无条件/无应答/遇忙 **3/3 通过**；测试后 `num_business` 恢复为备份的 2 行。
- PBX Web：修复验证码、登录成功判定、异步告警弹层；真实登录成功。
- 真机高并发：101 个终端注册全部成功；100 路呼叫在并发度 10 时 **100/100**；并发度 100 时设备侧约 85/100，剩余为 407/超时，属于真机容量/鉴权压力边界。
- SIP 负向：不存在/闭塞号码均返回 404。
- 24 小时 soak：已启动，每 30 秒一次真实 Asterisk 呼叫；进行中。
- 新发现并修复：UAS 异步回调未 await；Web 前转权限/目标提交与清理；Playwright Python/Node 版本漂移；设备数据库时区错位（修复中）。

## 8. 最终状态

**核心平台与本次发现缺陷：已验证并修复。原始需求中的真机/硬件/长期稳定性项目尚未全部闭合，因此不能宣称“全部功能 100% 满足开发预期”。**

未闭合项：

- 真实 IPPBX `198.51.100.1` 的连通性、注册、4 条基本呼叫和只读 Web 网管登录已通过；F104 汇接、完整视频/T.38 传真、数字中继硬件信令仍需专用场景/硬件。
- Web/Playwright 环境变量 `PLAYWRIGHT_BROWSERS_PATH` 指向 `data/.pw-browsers`，该目录缺 Chromium；验证时改用 `/root/.cache/ms-playwright`，部署机需统一浏览器路径。
- F601–F604 部分子项（默认组/admin 保护回读、WS/WSS、白名单 enforcement）仍明确返回 unsupported/partial。
- DD 周期闹钟语义在需求/数据库设计/用例间冲突，仅做格式透传。
- 设备凭据仍以哈希存储且执行入口未提供设备配置选择；N017 在 settings 表已闭合，设备表仍需独立方案。
- 本地已跑 100 并发与 600 次 soak；“24 小时连续稳定性”和“100 路真实 PBX 并发”未执行。
- CNB 访问令牌轮换与历史凭据清理需外部权限，未执行。
