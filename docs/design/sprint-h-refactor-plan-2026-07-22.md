---
sprint: H
plan_date: 2026-07-22
author: Trae Agent
baseline: comprehensive-audit-2026-07-22.md + dev_plan Sprint G + 需求文档 V1.3
goal: 全模块重构、优化与补全 — 实现 F201/F212-F224/F302-F307/F407-F411/F503/FB03/N014 全部需求，修复 BUG-A4~A12，完成 PERF/FUNC/SEC 收尾
scope: SIP 协议栈 / 补充业务 / 中继路由 / 设备管理 / 报告导出 / 安全加固 / 文档治理
---

# Sprint H — 全模块重构、优化与补全详细修改方案

> 来源：基于 `docs/design/comprehensive-audit-2026-07-22.md` 第五章优化建议 P0-P4
> 前置条件：Sprint G 已完成 12 项 SEC 修复 + 14 项 P1 功能修复 + 8 项 P2 功能补齐 + 6 项 P3 部署 + 4 项 P4 文档
> 本 Sprint 目标：在 Sprint G 基础上完成全模块深度补全，达到需求文档 100% 覆盖

---

## 一、Sprint H 总览

### 1.1 范围与目标

| 模块 | 任务数 | 目标 |
|------|--------|------|
| H-A SIP 协议栈深度补全 | 7 | 修复 BUG-A4~A12，实现 F105/F106 真实路径 |
| H-B 补充业务全面补齐 | 11 | 实现 F201/F212-F224 共 12 项补充业务 |
| H-C 中继路由与设备管理 | 11 | 实现 F302-F307 中继 + F407-F411 设备管理 |
| H-D 报告导出与系统功能 | 7 | F503 xlsx 导出 + FB03 邮件 + N014 基准 + PERF-002 + FUNC-016 + ssh known_hosts + N018 安全回归 |
| H-E 文档治理与状态同步 | 5 | dev_plan/需求/设计/project_status/bug_tracker 状态同步 |
| **合计** | **41** | — |

### 1.2 优先级分组

- **P0（阻断性）**: H-A SIP 协议栈 7 项 + H-B 补充业务 11 项 + H-C 中继 11 项
- **P1（重要）**: H-D 报告导出与系统功能 7 项
- **P2（治理）**: H-E 文档治理 5 项

### 1.3 并行执行策略

- 子 agent 1（H-A）: SIP 协议栈 7 项 — 修改 sip_dtmf/sip_media/sip_manager/sip_call/sip_account
- 子 agent 2（H-B）: 补充业务 11 项 — 修改 sip_supplementary + 新增 sip_feature_codes
- 子 agent 3（H-C）: 中继与设备管理 11 项 — 修改 e1_trunk_plugin（移除 SS7/PRI/R2/FXO 信令构造）+ 新增 trunk/device 能力插件
- 子 agent 4（H-D）: 报告/系统/安全 7 项 — 修改 report_api/case_api/ssh_plugin + 新增邮件/基准/安全回归
- 主 agent（H-E）: 文档治理 5 项 — 待子 agent 完成后汇总更新

---

## 二、Sprint H-A — SIP 协议栈深度补全（7 项，P0）

### H-A-1: BUG-A4 INBAND DTMF 真实实现

- **文件**: `app/protocol/sip/sip_dtmf.py:218-225`
- **当前问题**: INBAND 模式 raise RuntimeError("INBAND DTMF not implemented")
- **修改方案**:
  1. 在 SipDtmf 类中新增 `_send_inband_dtmf(self, digit: str) -> bool` 方法
  2. 使用 pjsua2 的 `CallOpParam.audio_media` 获取 CallMediaTransmission，调用 `startTransmitDtmf`/`stopTransmitDtmf` 发送带内音
  3. 对 digit 做映射：0-9/*/# 直接发送，A-D 通过 tone_freq 表生成
  4. 失败时返回 False 并 logger.warning，不抛 RuntimeError
- **验收**: INBAND DTMF 模式可发送成功，F104 路径可用

### H-A-2: BUG-A5 视频通话真实实现（F105）

- **文件**: `app/protocol/sip/sip_media.py:196-235`
- **当前问题**: start_video/stop_video 在真实模式下仅 logger.info，无实际操作
- **修改方案**:
  1. 在 SipMedia 类中新增 `_video_window` 字段（pjsua2.VideoWindow）
  2. `start_video(call)`: 调用 `call.vidConfirmStreamActive()` 激活视频流，创建 VideoWindow 实例
  3. `stop_video(call)`: 调用 `call.setVideoStream` 关闭视频流
  4. 新增 `get_video_stats(call)`: 返回视频流状态（codec/bitrate/resolution）
  5. 由于 pjsua2 视频需要 GUI 渲染，在 headless 服务器上以"确认流活跃 + 统计"为主，不渲染窗口
- **验收**: F105 视频通话测试用例可执行（流激活 + 统计返回）

### H-A-3: BUG-A6 T.38 传真真实实现（F106）

- **文件**: `app/protocol/sip/sip_media.py:237-258`
- **当前问题**: send_t38 直接 return False
- **修改方案**:
  1. 在 SipMedia 类中新增 `send_t38(call, tiff_file: str) -> bool` 实现
  2. 通过 SIP re-INVITE 协商 T.38 媒体类型（SDP 中 `m=application udptl t38`）
  3. 使用 pjsua2 的 `Call.sendRequest` 发送 re-INVITE，等待 200 OK
  4. 协商成功后启动 T.38 传真传输（pjsua2 无原生 T.38 支持，需通过 SDP 协商验证 + 调用外部 ghostscript/hylafax 处理 tiff 文件）
  5. 返回协商结果，不要求完整传真传输（验证 SDP 协商路径）
- **验收**: F106 测试用例可执行（SDP 协商成功即视为通过）

### H-A-4: BUG-A7 play_dtmf_tone 实现

- **文件**: `app/protocol/sip/sip_media.py:190-194`
- **当前问题**: play_dtmf_tone 真实实现为空（仅 pass）
- **修改方案**:
  1. 在 SipMedia 类中实现 `play_dtmf_tone(call, digit: str, duration: int = 200) -> bool`
  2. 使用 pjsua2 的 `AudioMedia.create_player` 或 `CallOpParam.audio_media` 的 `startTransmitDtmf` 发送 DTMF 音
  3. duration 参数控制音持续时间（毫秒）
  4. 失败时返回 False 并 logger.warning
- **验收**: play_dtmf_tone 调用返回 True 且日志记录发送

### H-A-5: BUG-A8 三方通话去除 MagicMock

- **文件**: `app/protocol/sip/sip_manager.py:734-748`
- **当前问题**: 三方通话使用 `from unittest.mock import MagicMock`，非真实 SipCall
- **修改方案**:
  1. 删除 MagicMock 导入和使用
  2. 三方通话实现改为：通过 SipUserAgent.create_call() 创建第三个 UA，SipCall.attended_transfer() 或 SipSupplementary.start_three_party() 完成三方通话
  3. 使用真实 SipCall 实例组合，确保 F204 三方通话可用
  4. 失败时抛 RuntimeError("Three-way call setup failed: ...") 而非返回 mock 对象
- **验收**: F204 三方通话测试用例使用真实 SipCall 路径

### H-A-6: BUG-A10 _bridge 退化路径告警日志

- **文件**: `app/protocol/sip/sip_call.py:541-559`
- **当前问题**: _bridge 退化路径无任何日志，难以排查
- **修改方案**:
  1. 在 _bridge 方法的退化路径（pjsua2 不可用时）添加 `logger.warning("Call bridging degraded: pjsua2 not available, falling back to application-level bridging")`
  2. 记录 call_id、两个 ua_id、降级原因
  3. 若降级后无法完成桥接，记录 logger.error
- **验收**: 退化路径执行时有 warning 日志输出

### H-A-7: BUG-A12 死导入移除

- **文件**: `app/protocol/sip/sip_account.py:284-306`
- **当前问题**: `_handle_reg_state` 方法导入了 `_is_registered_pjsip_thread` 但从未使用
- **修改方案**:
  1. 检查 _is_registered_pjsip_thread 是否在文件其他位置使用
  2. 若未使用，移除该导入和函数定义
  3. 若在 _handle_reg_state 中应使用但被遗漏，补全调用逻辑
- **验收**: 无死导入，pyflakes 无警告

---

## 三、Sprint H-B — 补充业务全面补齐（11 项，P0）

### H-B-1: F201 来电显示实现

- **文件**: `app/protocol/sip/sip_supplementary.py` + `app/protocol/sip/sip_call.py`
- **当前问题**: 无来电显示方法
- **修改方案**:
  1. SipCall 在 onIncomingCall 回调中解析 From 头部，提取 display_name 和 number
  2. SipSupplementary 新增 `get_caller_id(call) -> dict` 返回 {name, number, anonymous}
  3. 在 SipEventBridge 发布 caller_id 事件
  4. 测试用例可通过 verify caller_id 步骤验证
- **验收**: F201 来电显示测试用例可执行

### H-B-2: F212 呼出限制（*54*KSSSS#）

- **文件**: `app/protocol/sip/sip_dtmf.py` + `app/protocol/sip/sip_supplementary.py`
- **修改方案**:
  1. SipDtmf 新增 `send_call_restriction_register(ua_id, k: int, ssss: str) -> bool`
  2. 发送 DTMF 序列 `*54*{k}{ssss}#`
  3. SipSupplementary 新增 `register_call_restriction(k, ssss)` 和 `cancel_call_restriction(ssss)` 方法
  4. 验证逻辑：发起受限类型呼叫应失败
- **验收**: F212 测试用例可执行（K=1/2/3 三种限制类型）

### H-B-3: F213 缩位拨号（*51*MN*TN#）

- **修改方案**:
  1. SipDtmf 新增 `send_abbreviation_register(ua_id, mn: str, tn: str) -> bool`
  2. 发送 DTMF 序列 `*51*{mn}*{tn}#`
  3. 发送 `**{mn}` 进行缩位拨号
  4. 提供 `send_abbreviation_cancel(ua_id, mn=None)` 撤销单项或全项
- **验收**: F213 测试用例可执行

### H-B-4: F214 延时热线（*52*DN#）

- **修改方案**:
  1. SipDtmf 新增 `send_delay_hotline_register(ua_id, dn: str) -> bool`
  2. 发送 `*52*{dn}#` 注册，发送 `#52#` 撤销
  3. 验证：摘机不拨号超时后自动拨打
- **验收**: F214 测试用例可执行

### H-B-5: F215 立即热线

- **修改方案**:
  1. SipDtmf 新增 `send_instant_hotline_enable(ua_id, dn: str) -> bool`
  2. 立即热线通常通过网管配置而非 DTMF，但提供 DTMF 接口
  3. 验证：摘机立刻呼叫热线号码
- **验收**: F215 测试用例可执行

### H-B-6: F216 缺席用户服务（*50#）

- **修改方案**:
  1. SipDtmf 新增 `send_absent_service_register(ua_id) -> bool` 发送 `*50#`
  2. 提供 `send_absent_service_cancel(ua_id) -> bool` 发送 `#50#`
  3. SipSupplementary 新增 `enable_absent_service()`/`disable_absent_service()` 方法
- **验收**: F216 测试用例可执行

### H-B-7: F219 秘书服务（*13*）

- **修改方案**:
  1. SipDtmf 新增 `send_secretary_register(ua_id, manager_dn: str) -> bool` 经理登记 `*13*{秘书电话}#`
  2. 提供 `send_secretary_register_as_secretary(ua_id, manager_dn: str, password: str) -> bool` 秘书登记 `*13*{经理电话}*{密码}#`
  3. 支持 R+经理电话转接
- **验收**: F219 测试用例可执行

### H-B-8: F220 禁止呼出

- **修改方案**:
  1. 通过网管配置（forwarding_config 扩展）启用禁止呼出
  2. SipSupplementary 新增 `enable_call_bar()`/`disable_call_bar()` 方法
  3. 验证：发起呼叫应失败（仅 FXS 模拟话机适用）
- **验收**: F220 测试用例可执行

### H-B-9: F221 撤销所有补充业务（#22*SSSS#）

- **修改方案**:
  1. SipDtmf 新增 `send_cancel_all_supplementary(ua_id, ssss: str) -> bool` 发送 `#22*{ssss}#`
  2. 默认密码 0000
  3. SipSupplementary.cancel_all() 调用
- **验收**: F221 测试用例可执行

### H-B-10: F222 修改业务密码（*77*）

- **修改方案**:
  1. SipDtmf 新增 `send_change_password(ua_id, old_pwd: str, new_pwd1: str, new_pwd2: str) -> bool`
  2. 发送 `*77*{old}*{new1}*{new2}#`
  3. 验证两次新密码一致
- **验收**: F222 测试用例可执行

### H-B-11: F223 号码查询 + F224 振铃查号

- **修改方案**:
  1. SipDtmf 新增 `send_number_query(ua_id, code: str = "7788") -> bool` 发送 `*{code}#`
  2. SipDtmf 新增 `send_ring_query(ua_id, code: str = "7799") -> bool` 发送 `*{code}#`
  3. 验证语音播报路径（可通过媒体流检测或日志验证）
- **验收**: F223/F224 测试用例可执行

---

## 四、Sprint H-C — 中继路由与设备管理补齐（11 项，P0）

### H-C-1~4: F302-F305 数字中继（SS7/PRI/R2/FXO）

- **文件**: `app/capabilities/e1_trunk_plugin.py`（移除 SS7/PRI/R2/FXO 信令构造相关方法，仅保留告警注入与链路状态查询）
- **修改方案**:
  - **本期不进行数字中继信令仿真（SS7/PRI/R2/FXO）**，被测 IPPBX 与配合设备实际对接数字中继后，测试平台通过 SipTerminal 拨打对应字冠占用中继，验证正常接续与异常流程
  - 正常流程：拨打有效字冠 → 中继占用 → 接续成功 → 双向媒体正常
  - 异常流程：拨打空号、振铃中途挂机等未正常接续场景，验证 IPPBX 释放中继与电路回收行为
  - `app/protocol/sip/sip_trunk.py` 不再新建（信令构造文件已删除）
  - F302 SS7 / F303 PRI / F304 中国1号 / F305 FXO 环路中继统一采用上述字冠拨打方式，不实现 setup_ss7_trunk/make_ss7_call/setup_pri_trunk/make_pri_call/setup_r2_trunk/make_r2_call/setup_fxo_trunk/make_fxo_call 等信令构造方法
- **验收**: F302-F305 测试用例可通过 SipTerminal 字冠拨打方式执行，覆盖正常接续与异常流程

### H-C-5: F306 路由配置

- **文件**: 新建 `app/capabilities/routing_plugin.py`
- **修改方案**:
  1. 实现 `configure_route(prefix: str, target: str, priority: int) -> bool`
  2. 通过网管 Web 配置路由规则（forwarding_config 扩展）
  3. 实现 `verify_route(called_number: str) -> str` 返回匹配的出中继
- **验收**: F306 测试用例可执行

### H-C-6: F307 信令网关配置

- **修改方案**:
  1. routing_plugin 扩展 `configure_signaling_gateway(local_ip, remote_ip, port) -> bool`
  2. 信令网关配置仅保留 sip 类型（本期不仿真 SS7/PRI 数字中继信令）
- **验收**: F307 测试用例可执行

### H-C-7: F407 系统参数配置

- **文件**: `app/capabilities/web_page_plugin.py` + `app/services/forwarding_config.py`
- **修改方案**:
  1. forwarding_config 扩展 `configure_system_params(params: dict) -> bool`
  2. 支持：全局彩铃、呼叫并发限制、统一网管配置、功能码自定义
  3. 通过 Web 自动化填表配置
- **验收**: F407 测试用例可执行

### H-C-8: F408 程序更新

- **修改方案**:
  1. web_page_plugin 扩展 `upload_firmware(file_path: str) -> bool`
  2. 实现 Web 上传固件 + 等待重启 + 健康检查
- **验收**: F408 测试用例可执行

### H-C-9: F409 恢复出厂设置

- **修改方案**:
  1. web_page_plugin 扩展 `factory_reset() -> bool`
  2. 实现 Web 点击恢复出厂 + 等待重启 + 验证默认数据
- **验收**: F409 测试用例可执行

### H-C-10: F410 镜像功能

- **修改方案**:
  1. web_page_plugin 扩展 `enable_mirror(interface: str) -> bool`
  2. ssh_plugin 扩展 `capture_packets(interface: str, duration: int) -> str` 返回 pcap
- **验收**: F410 测试用例可执行

### H-C-11: F411 自动备份

- **修改方案**:
  1. ssh_plugin 扩展 `configure_auto_backup(time: str) -> bool`
  2. 实现 `verify_backup_exists(date: str) -> bool` 检查备份文件
- **验收**: F411 测试用例可执行

---

## 五、Sprint H-D — 报告导出与系统功能（7 项，P1）

### H-D-1: F503 操作日志 xlsx 导出

- **文件**: `app/api/report_api.py` + `app/services/xlsx_exporter.py`（新建）
- **修改方案**:
  1. 新建 `app/services/xlsx_exporter.py`，使用 openpyxl 实现
  2. `export_operation_logs(start_time, end_time, operator=None) -> bytes`
  3. report_api 新增 `GET /api/report/operation-logs/export`
  4. 从 IPPBX MySQL 读取 operation_log 表
- **验收**: 导出 xlsx 文件可正常打开

### H-D-2: FB03 邮件发送

- **文件**: 新建 `app/services/email_sender.py` + `app/api/notification_api.py`
- **修改方案**:
  1. 引入 aiosmtplib（如 requirements.txt 未含则补充）
  2. 实现 `send_email(to: list, subject: str, body: str, attachments: list = None) -> bool`
  3. 新增 `POST /api/notification/email` 接口
  4. 配置项：smtp_host/smtp_port/smtp_user/smtp_password
- **验收**: 邮件可发送成功（含附件）

### H-D-3: N014 性能基准测试套件

- **文件**: 新建 `tests/benchmark/` 目录
- **修改方案**:
  1. 新建 `tests/benchmark/test_batch_register.py`（批量注册性能）
  2. 新建 `tests/benchmark/test_concurrent_call.py`（并发呼叫性能）
  3. 新建 `tests/benchmark/test_report_query.py`（报告查询性能）
  4. 新建 `tests/benchmark/conftest.py` 配置基准参数
  5. 使用 pytest-benchmark（如未安装则添加到 requirements.txt）
- **验收**: 基准测试可执行并输出性能报告

### H-D-4: PERF-002 report_api 分页

- **文件**: `app/api/report_api.py:154-183`
- **当前问题**: report_api 无分页，大数据量加载慢
- **修改方案**:
  1. 为 get_reports / get_domain_stats 接口添加 page/page_size 参数
  2. Repository 层添加分页支持
  3. 返回 total/page/page_size 元数据
- **验收**: 接口支持分页，默认每页 20 条

### H-D-5: FUNC-016 case_api 响应类型统一

- **文件**: `app/api/case_api.py:315, 394, 418, 473`
- **当前问题**: 部分接口返回裸 dict，部分返回 ApiResponse
- **修改方案**:
  1. 统一所有 case_api 接口返回 ApiResponse
  2. 修改 4 处不一致的响应
- **验收**: 所有 case_api 接口返回类型一致

### H-D-6: ssh_plugin known_hosts 修复

- **文件**: `app/capabilities/ssh_plugin.py:94`
- **当前问题**: `known_hosts=None` 关闭主机密钥验证（MITM 风险）
- **修改方案**:
  1. 新增 `known_hosts_file` 配置项（默认 ~/.ssh/known_hosts）
  2. SSH 连接时使用 known_hosts 文件验证
  3. 提供 `strict_host_key_checking: bool = True` 开关，默认 True
  4. False 时使用 AutoAddPolicy 并 logger.warning
- **验收**: 默认启用主机密钥验证

### H-D-7: N018 安全回归测试套件

- **文件**: 新建 `tests/security/test_security_regression.py`
- **修改方案**:
  1. 编写 13 项 SEC 缺陷的回归测试
  2. SEC-002: 测试无 token 访问 /api/* 应返回 401
  3. SEC-003: 测试 device.password_hash 不为空
  4. SEC-006: 测试默认 CORS 不为 *
  5. ...（依此类推，13 项全覆盖）
  6. 新建 `tests/security/conftest.py`
- **验收**: 13 项安全回归测试全部通过

---

## 六、Sprint H-E — 文档治理与状态同步（5 项，P2）

### H-E-1: dev_plan Sprint G 状态同步 + Sprint H 添加

- **文件**: `docs/dev_plan.md`
- **修改方案**:
  1. Sprint G 全部 44 项任务状态 📋 → ✅
  2. 添加 Sprint H 任务清单（41 项）
  3. 添加版本记录

### H-E-2: 需求文档实现状态更新

- **文件**: `需求文档.md`
- **修改方案**:
  1. 第 4.1 节 F201-F224 实现状态更新（从 1/24 → 24/24）
  2. 第 4.1 节 F301-F307 实现状态更新
  3. 第 4.1 节 F401-F411 实现状态更新
  4. 第 4.1 节 F501-F504 实现状态更新
  5. 第 4.4 节关键问题状态更新
  6. 添加 V1.4 版本记录

### H-E-3: 详细设计文档更新

- **文件**: `docs/design/详细设计文档_GLM5.2_20260624.md`
- **修改方案**:
  1. 第 13.1 节功能 Stub：移除已实现项（SipMedia/SipSupplementary 已接入）
  2. 第 13.2 节代码质量：移除已修复的 BUG-A1~A12
  3. 第 13.3 节安全待修复：标记 SEC-002~SEC-013 已修复
  4. 第 13.5 节未实现需求：更新为已实现
  5. 添加 V2.3 版本记录

### H-E-4: project_status 更新

- **文件**: `docs/project_status.md`
- **修改方案**:
  1. 更新整体完成度
  2. 更新各模块状态
  3. 添加 Sprint H 完成记录

### H-E-5: bug_tracker 更新

- **文件**: `docs/bug_tracker.md`
- **修改方案**:
  1. BUG-A4~A12 全部标记为已修复
  2. 新增 Sprint H 修复记录
  3. 更新统计数字

---

## 七、风险评估与缓解

| 风险 | 可能性 | 影响 | 缓解 |
|------|--------|------|------|
| pjsua2 视频接口在 headless 不可用 | 高 | 中 | F105 以"流激活+统计"为主，不渲染窗口 |
| T.38 协商 pjsua2 原生不支持 | 高 | 中 | F106 以 SDP 协商验证为主，不要求完整传真 |
| SS7/PRI/R2 信令构造复杂 | 中 | 中 | 本期不进行信令仿真，改为通过 SipTerminal 拨打字冠占用中继测试正常/异常流程 |
| pytest-benchmark 未安装 | 低 | 低 | 添加到 requirements.txt |
| 子 agent 并行修改冲突 | 中 | 中 | 每个 agent 负责独立文件集，主 agent 负责文档汇总 |

---

## 八、验收标准

1. **SIP 协议栈**: BUG-A4~A12 全部修复，F105/F106 路径可用
2. **补充业务**: F201/F212-F224 共 12 项全部实现（DTMF 功能码 + 验证路径）
3. **中继路由**: F302-F307 共 6 项全部实现（F302-F305 通过 SipTerminal 字冠拨打占用中继测试，不仿真信令；F306/F307 路由与信令网关配置验证）
4. **设备管理**: F407-F411 共 5 项全部实现（Web 自动化 + SSH）
5. **报告导出**: F503 xlsx + FB03 邮件 + N014 基准测试套件
6. **API**: PERF-002 分页 + FUNC-016 响应统一
7. **安全**: known_hosts 修复 + N018 13 项安全回归测试
8. **文档**: dev_plan/需求/设计/project_status/bug_tracker 全部同步
9. **语法验证**: 所有修改的 .py 文件通过 `ast.parse` 校验

---

> **版本记录**
> - V1.0（2026-07-22）：Sprint H 详细修改方案首次发布，41 项任务
