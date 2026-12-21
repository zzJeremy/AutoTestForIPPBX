# IPPBX 前端网管自动化操作 Todolist

> 关联文档：01_模块联系与限制说明.md、02_需求文档.md、03_方案设计.md、04_详细实现设计.md
> 生成时间：2026-07-23

---

## 概览

| 阶段 | 内容 | 文件数 | 状态 |
|------|------|--------|------|
| Phase 1 | 基础设施 | 4 | 待开始 |
| Phase 2 | LayUI 组件层 | 6 | 待开始 |
| Phase 3 | 页面对象层 | 45 | 待开始 |
| Phase 4 | 场景编排 + PBXWebPlugin | 2 | 待开始 |
| Phase 5 | StepParser 扩展 + PluginRegistry 集成 | 2 | 待开始 |
| Phase 6 | 集成测试与文档 | 1 | 待开始 |

---

## Phase 1：基础设施（迭代 1）

- [ ] T1.1 创建 `app/web/__init__.py`（空包初始化）
- [ ] T1.2 创建 `app/web/exceptions.py`：异常体系
  - `PBXWebError` 基类
  - `ElementNotFoundError(selector, context)`
  - `SessionExpiredError`
  - `RebootTimeoutError(max_wait)`
  - `StandbyBlockError`
  - `LayUIRenderError`
- [ ] T1.3 创建 `app/web/session.py`：会话管理
  - `PBXSession` dataclass（device_id, base_url, username, password, page, context, logged_in, last_active, health_check_url）
  - `PBXSessionManager`：get_or_create / get / remove / list_active
- [ ] T1.4 创建 `app/web/selectors.yaml`：选择器集中配置
  - meta 元信息
  - common 通用选择器
  - login 登录页
  - 11 个菜单分组（system_status / call_trace / base_config / user_config / route_config / trunk_config / aa_config / security_config / sys_tools / logging / maintenance）
- [ ] T1.5 创建 `app/web/page_base.py`：PBXPageBase 基类
  - 类属性：PAGE_URL / PAGE_NAME / MENU_PATH / NEEDS_REBOOT
  - `goto(via_menu=True)`：通过菜单或 URL 导航
  - `wait_page_loaded(timeout=15000)`：等待 `.layui-card.inside-card`
  - `apply(needs_reboot=None)`：点击应用 + 可选重启
  - `click_one_key_apply()` / `click_one_key_reboot(wait=180)`
  - `screenshot(name=None)`：复用 settings.screenshot_dir
  - `_ensure_session()`：会话失效检测与自动重登录
  - `_do_login()`：调用 LoginPage
  - `_check_standby()`：备用单板提示检测
  - `_click_apply_btn()` / `_wait_apply_success(timeout=15000)`
  - `_trigger_reboot_and_wait(max_wait=180)`：触发一键重启 + 关闭 page + 轮询健康检查 + 重登录
  - `_wait_device_recovery(max_wait=180)`：每 10s 探测 health_check_url，连续 2 次成功判定恢复
  - `fill_form(fields)` / `get_table_data()` / `handle_layer_dialog(action)`

**验收**：`python -c "from app.web.page_base import PBXPageBase"` 无报错；selectors.yaml 可被 yaml.safe_load 解析。

---

## Phase 2：LayUI 组件层（迭代 2）

- [ ] T2.1 创建 `app/web/layui/__init__.py`
- [ ] T2.2 创建 `app/web/layui/lay_form.py`：LayForm
  - `fill_input(name, value, timeout=10000)`：填写 input 并触发 input/change 事件
  - `select_dropdown(name, value)`：点击 .layui-form-select → 点击 dd[lay-value]
  - `toggle_switch(name, on=True)`：检测 .layui-form-switch 状态并切换
  - `fill_form(fields)`：批量填写，支持 input/select/dict 三种 spec
- [ ] T2.3 创建 `app/web/layui/lay_table.py`：LayTable
  - `wait_rendered(timeout=15000)`
  - `get_headers()`：从 .layui-table-header th 提取
  - `get_all_data(max_pages=50)`：遍历所有分页
  - `_get_current_page_rows(headers)`：tr → dict
  - `_goto_next_page()`：检测 .layui-disabled，点击下一页
  - `find_row(key_field, value)`：跨页查找
  - `click_row_action(row_value, action_text, key_field)`：行内编辑/删除按钮
- [ ] T2.4 创建 `app/web/layui/lay_layer.py`：LayLayer
  - `wait_dialog(timeout=10000)`：等待 .layui-layer
  - `get_dialog_text()`：读取 .layui-layer-content
  - `handle(action='confirm')`：confirm/cancel/close 按钮映射
  - `wait_msg_disappear(timeout=5000)`：等待消息提示隐藏
- [ ] T2.5 创建 `app/web/layui/lay_page.py`：LayPage
  - `get_total()`：从 "共 N 条" 提取数字
  - `set_page_size(size)` / `jump_to(page_num)`
  - `next_page()` / `prev_page()`：检测 disabled
- [ ] T2.6 创建 `app/web/layui/lay_menu.py`：LayMenu
  - `navigate(menu_path: list[str])`：按层级点击 a[data-title]
  - `menu_exists(title)` / `list_top_menus()`

**验收**：每个组件类可独立实例化（mock page 对象传入），方法签名与设计一致。

---

## Phase 3：页面对象层（迭代 3-4）

### 3.1 登录页（核心）
- [ ] T3.1.1 创建 `app/web/pages/__init__.py`：注册表骨架（先只导出 LoginPage）
- [ ] T3.1.2 创建 `app/web/pages/login_page.py`：LoginPage
  - `login(username, password)`：goto → fill → submit → 等待 #div_menu / 检测 error_msg
  - `logout()`：尝试多个退出按钮选择器

### 3.2 用户配置模块（5 个页面）
- [ ] T3.2.1 创建 `app/web/pages/user_config/__init__.py`
- [ ] T3.2.2 `number_config_page.py`：NumberConfigPage
  - `add(phone, password, user_type, port, enabled)`
  - `delete(phone)`：调 LayTable.click_row_action + LayLayer.confirm
  - `query(phone)`：填查询框 + 点查询 + 提取表格
  - `verify_exists(phone)`
- [ ] T3.2.3 `pickup_group_page.py`：PickupGroupPage（add/delete/query）
- [ ] T3.2.4 `ringing_group_page.py`：RingingGroupPage（add/delete/query）
- [ ] T3.2.5 `service_manage_page.py`：ServiceManagePage（set_service/enable/disable）
- [ ] T3.2.6 `call_barring_page.py`：CallBarringPage（add/delete/query by prefix）

### 3.3 路由配置模块（4 个页面）
- [ ] T3.3.1 创建 `app/web/pages/route_config/__init__.py`
- [ ] T3.3.2 `route_config_page.py`：RouteConfigPage（add/delete/query）
- [ ] T3.3.3 `route_group_page.py`：RouteGroupPage（add(name, routes: list)）
- [ ] T3.3.4 `route_plan_page.py`：RoutePlanPage（add(name, groups: list)）
- [ ] T3.3.5 `black_white_list_page.py`：BlackWhiteListPage（add/delete/query）

### 3.4 中继配置模块（4 个页面）
- [ ] T3.4.1 创建 `app/web/pages/trunk_config/__init__.py`
- [ ] T3.4.2 `dt_trunk_signalling_page.py`：DtTrunkSignallingPage
  - `add_ss7_office(opc, dpc, cic_group)` / `add_pri_office(...)` / `add_ss1_office(...)`
- [ ] T3.4.3 `trunk_cic_group_page.py`：TrunkCicGroupPage（add(name, signalling, range_start, range_end)）
- [ ] T3.4.4 `trunk_fxo_page.py`：TrunkFxoPage（add(name, port, answer_mode, caller_id_mode)）
- [ ] T3.4.5 `trunk_ss7_opc_page.py`：TrunkSs7OpcPage（add(opc, dpc, linkset)）

### 3.5 AA 配置模块（3 个页面）
- [ ] T3.5.1 创建 `app/web/pages/aa_config/__init__.py`
- [ ] T3.5.2 `holiday_config_page.py`：HolidayConfigPage（add/delete）
- [ ] T3.5.3 `aa_config_page.py`：AaConfigPage（add(aa_number, script_id, time_strategy)）
- [ ] T3.5.4 `script_config_page.py`：ScriptConfigPage
  - `add(name)` 返回 script_id
  - `add_node(script_id, action, params)`：问候/转接/跳转等节点

### 3.6 安全配置模块（5 个页面）
- [ ] T3.6.1 创建 `app/web/pages/security_config/__init__.py`
- [ ] T3.6.2 `admin_group_page.py`：AdminGroupPage（add(name, menus) / delete）
- [ ] T3.6.3 `admin_user_page.py`：AdminUserPage（add(username, password, group, enable)）
- [ ] T3.6.4 `remote_config_page.py`：RemoteConfigPage
  - `set_http_port(port)` / `set_https_port(port)` / `set_ssh(enable, port)`
  - `apply(needs_reboot=True)`
- [ ] T3.6.5 `access_white_list_page.py`：AccessWhiteListPage（add(ip) / enable()）
- [ ] T3.6.6 `firewall_config_page.py`：FirewallConfigPage（基础 query）

### 3.7 系统工具模块（3 个页面）
- [ ] T3.7.1 创建 `app/web/pages/sys_tools/__init__.py`
- [ ] T3.7.2 `network_diagnose_page.py`：NetworkDiagnosePage
  - `ping(target_ip)` → `get_result()` 从 .ping-result 读取
- [ ] T3.7.3 `system_timing_page.py`：SystemTimingPage
  - `sync_from_pc()` / `set_ntp(server, enable)`
- [ ] T3.7.4 `else_tools_page.py`：ElseToolsPage（基础占位）

### 3.8 日志查询模块（3 个页面）
- [ ] T3.8.1 创建 `app/web/pages/logging/__init__.py`
- [ ] T3.8.2 `alarm_log_page.py`：AlarmLogPage
  - `query(type, level, start, end)` → 返回 list[dict]
  - `acknowledge(ids: list)`：点击确认告警
- [ ] T3.8.3 `operation_log_page.py`：OperationLogPage（query(operator, start, end)）
- [ ] T3.8.4 `cdr_log_page.py`：CdrLogPage（query(caller, callee, start, end)）

### 3.9 设备维护模块（4 个页面）
- [ ] T3.9.1 创建 `app/web/pages/maintenance/__init__.py`
- [ ] T3.9.2 `data_recovery_page.py`：DataRecoveryPage
  - `backup()` → 下载备份文件
  - `restore(file_path)`：上传文件 + 触发恢复
- [ ] T3.9.3 `user_line_test_page.py`：UserLineTestPage（test_line(port)）
- [ ] T3.9.4 `ss7_maintenance_page.py`：Ss7MaintenancePage（基础 query）
- [ ] T3.9.5 `call_statistic_page.py`：CallStatisticPage（query by time range）

### 3.10 系统状态模块（4 个页面）
- [ ] T3.10.1 创建 `app/web/pages/system_status/__init__.py`
- [ ] T3.10.2 `device_status_page.py`：DeviceStatusPage
  - `refresh()` / `get_board_list()` → list[dict]（slot, board_type, status）
  - `get_call_status()`
- [ ] T3.10.3 `call_status_page.py`：CallStatusPage（基础 query）
- [ ] T3.10.4 `dt_circuit_status_page.py`：DtCircuitStatusPage（基础 query）
- [ ] T3.10.5 `signal_link_status_page.py`：SignalLinkStatusPage（基础 query）

### 3.11 呼叫追踪模块（2 个页面）
- [ ] T3.11.1 创建 `app/web/pages/call_trace/__init__.py`
- [ ] T3.11.2 `sip_trace_page.py`：SipTracePage（start/stop/clear）
- [ ] T3.11.3 `signal_trace_page.py`：SignalTracePage（基础占位）

### 3.12 基本配置模块（10 个页面）
- [ ] T3.12.1 创建 `app/web/pages/base_config/__init__.py`
- [ ] T3.12.2 `component_config_page.py`：ComponentConfigPage
  - `set_chassis(chassis_type)` / `add_board(slot, board_type)`
- [ ] T3.12.3 `network_config_page.py`：NetworkConfigPage
  - `set_wan(ip, mask)` / `set_lan(ip, mask)` / `set_oam(ip, mask)`
  - `NEEDS_REBOOT = True`
- [ ] T3.12.4 `call_gateway_page.py`：CallGatewayPage
  - `setup_default_gateway()` / `add_ims_gateway(...)` / `add_dt_gateway(...)`
- [ ] T3.12.5 `media_config_page.py`：MediaConfigPage（基础 set）
- [ ] T3.12.6 `fax_config_page.py`：FaxConfigPage（基础 set）
- [ ] T3.12.7 `timer_config_page.py`：TimerConfigPage（基础 set）
- [ ] T3.12.8 `digit_map_page.py`：DigitMapPage
  - `add_rule(name, rule)` / `delete_rule(name)`
- [ ] T3.12.9 `voice_file_page.py`：VoiceFilePage（upload(file_path)）
- [ ] T3.12.10 `call_server_config_page.py`：CallServerConfigPage
  - `set_global_ringtone()` / `set_max_concurrent(n)` / `set_unified_mgmt(enable)`
  - `NEEDS_REBOOT = True`
- [ ] T3.12.11 `sys_param_page.py`：SysParamPage
  - `set_unified_mgmt(...)` / `set_func_code(...)`
  - `NEEDS_REBOOT = True`
- [ ] T3.12.12 `user_line_feature_page.py`：UserLineFeaturePage（基础 set）

### 3.13 页面对象注册表完善
- [ ] T3.13.1 完善 `app/web/pages/__init__.py`：导入全部 45 个页面对象类，构建 `_PAGE_REGISTRY` 字典（类名→类）
- [ ] T3.13.2 提供 `get_page_class(name)` 与 `list_pages()` 函数

**验收**：`python -c "from app.web.pages import list_pages; print(len(list_pages()))"` 输出 45；所有页面类可实例化（mock session + selectors）。

---

## Phase 4：场景编排 + PBXWebPlugin（迭代 5）

- [ ] T4.1 创建 `app/web/scenarios.py`：PBXScenarioOrchestrator
  - `_page(page_cls_name)`：通过注册表实例化
  - `standard_setup(chassis_type, wan_ip, lan_ip, oam_ip)`：部件→网络(重启)→信令网关→中继→号码→路由→数图→重启
  - `cleanup_all()`：逆序删除（路由→号码→中继→信令网关→网络→部件）
  - `batch_provision_numbers(start, count, password, prefix)`：批量开户
  - `setup_route(route_name, prefix, trunk_name, priority)`：路由三级配置
  - `setup_ss7_trunk(opc, dpc, linkset, cic_start, cic_end)`：SS7 五级配置
  - `setup_aa(aa_number, script_name, greeting_voice)`：AA 全套
- [ ] T4.2 创建 `app/web/retry.py`：`with_retry` 装饰器
  - 支持 `max_attempts` / `delay` / `retry_on_session_expired`
  - 捕获 ElementNotFoundError → 重试 + 截图
  - 捕获 SessionExpiredError → 自动重登录后重试
- [ ] T4.3 创建 `app/capabilities/pbx_web_plugin.py`：PBXWebPlugin
  - 继承 WebPagePlugin
  - `name = "PBXWeb"` / `description` / `supported_domains`（device_mgmt, security, auto_attendant, route_config, trunk_config, logging, maintenance）
  - `supported_actions`：父类 17 + 新增 30+（pbx_login / pbx_logout / pbx_navigate / pbx_apply / pbx_one_key_apply / pbx_one_key_reboot / pbx_screenshot / pbx_add_number / pbx_delete_number / pbx_query_number / pbx_add_route / pbx_delete_route / pbx_setup_route / pbx_setup_ss7_trunk / pbx_setup_aa / pbx_query_alarm / pbx_query_operation_log / pbx_query_cdr / pbx_get_device_status / pbx_backup / pbx_restore / pbx_ping / pbx_standard_setup / pbx_cleanup / pbx_batch_provision / pbx_call_page_method）
  - `setup()`：父类 setup + 加载 selectors.yaml
  - `execute(action, **kwargs)`：父类 action 走父类；PBX action 走 handlers 路由
  - 会话管理：`_get_or_create_session` / `_get_session` / `_orchestrator` / `_page`
  - 26 个 `_pbx_xxx` handler 实现
- [ ] T4.4 修改 `app/engine/plugin_registry.py`：将 WebPagePlugin 注册替换为 PBXWebPlugin
  - 优先 PBXWebPlugin，失败回退 WebPagePlugin

**验收**：`get_plugin_registry().get("PBXWeb")` 返回实例；`plugin.supported_actions` 含 30+ 新 action；selectors.yaml 已加载到 `plugin._selectors`。

---

## Phase 5：StepParser 扩展（迭代 6）

- [ ] T5.1 修改 `app/services/step_parser.py`
  - 在 `ACTION_PATTERNS` 中 `web` 项之前增加 `(r'web\s*[:：]\s*([\u4e00-\u9fa5\w]+)\s*[（(]', 'web_sub')`
  - 在 `_extract_params` 增加 `web_sub` 分支：提取 `sub_action` + 括号内 key=value 参数
  - 新增 `WEB_SUB_ACTION_MAP` 字典（24 项映射：登录→pbx_login ...）
  - 新增 `map_web_sub_action(sub_action)` 函数
- [ ] T5.2 在 `app/engine/executor.py` 中（如需）添加 `web_sub` action 处理
  - 读取 `params['sub_action']`
  - 调用 `map_web_sub_action(sub_action)` 得到 `pbx_xxx`
  - 调用 `plugin.execute(pbx_xxx, **params)`

**验收**：解析 `web:登录(url=http://x,user=admin,pwd=x)` 得到 `StepDef(action='web_sub', params={'sub_action':'登录', 'url':'http://x', 'user':'admin', 'pwd':'x'})`；`map_web_sub_action('登录')` 返回 `'pbx_login'`。

---

## Phase 6：集成测试与文档（迭代 6）

- [ ] T6.1 创建 `tests/web/test_selectors.py`：YAML 语法 + 字段存在性
- [ ] T6.2 创建 `tests/web/test_session_manager.py`：多设备会话隔离、stale 检测
- [ ] T6.3 创建 `tests/web/test_lay_form.py`：input/select/switch 各字段填写（mock page）
- [ ] T6.4 创建 `tests/web/test_lay_table.py`：headers 对齐、分页遍历、find_row
- [ ] T6.5 创建 `tests/web/test_lay_layer.py`：confirm/cancel/close 各分支
- [ ] T6.6 创建 `tests/web/test_number_config_page.py`：表单填写→保存→校验
- [ ] T6.7 创建 `tests/web/test_pbx_web_plugin.py`：action 路由分发
- [ ] T6.8 创建 `tests/web/test_step_parser_web_sub.py`：子动作解析、参数提取、映射
- [ ] T6.9 创建 `tests/web/test_retry_decorator.py`：重试次数、session 重登录
- [ ] T6.10 编写 `docs/web_automation/06_使用示例.md`：典型场景使用示例
  - 单号码开户完整流程
  - 标准组网配置流程
  - SS7 中继配置流程
  - AA 配置流程
  - 测试用例模板中 `web:xxx` 语法示例

**验收**：`pytest tests/web/ -v` 全部通过；4 份设计文档 + todolist + 使用示例完整可交付。

---

## 关键依赖与风险

### 依赖
- Playwright 已安装（`playwright install chromium`）
- PyYAML 已安装
- 现有 `app.capabilities.web_page_plugin.WebPagePlugin` 不变
- 现有 `app.config.get_settings().screenshot_dir` 配置项存在

### 风险与对策

| 风险 | 对策 |
|------|------|
| PBX 实际 DOM 与 selectors.yaml 不符 | 选择器外置，发现不符及时改 YAML；增加 DOM 截图诊断 action |
| LayUI 异步渲染导致元素延迟 | `wait_page_loaded` + `wait_rendered` + 重试装饰器 |
| 设备重启后未恢复 | 健康检查轮询 + max_wait 超时抛出 RebootTimeoutError |
| 多设备会话串扰 | PBXSessionManager 按 device_id 隔离；session 不跨设备共享 |
| StepParser 子动作冲突 | `web_sub` 模式比 `web` 更具体，放在 ACTION_PATTERNS 之前 |
| PBXWebPlugin 替换 WebPagePlugin 影响现有用例 | 继承保留 17 个 action，PluginRegistry 失败时回退 |

---

## 验收准则

完成下列全部条件视为交付完成：

1. ✅ 4 份设计文档（01-04）+ todolist（05）齐全
2. ✅ `app/web/` 包完整创建，包含 6 个子模块、45 个页面对象类
3. ✅ `app/capabilities/pbx_web_plugin.py` 可被 PluginRegistry 注册并实例化
4. ✅ `app/services/step_parser.py` 支持 `web:子动作(参数=值)` 解析
5. ✅ `python -c "from app.web.pages import list_pages; assert len(list_pages()) == 45"` 通过
6. ✅ `python -c "from app.capabilities.pbx_web_plugin import PBXWebPlugin; p = PBXWebPlugin(); assert len(p.supported_actions) > 30"` 通过
7. ✅ 所有新增 Python 文件通过 `python -m py_compile` 语法检查
8. ✅ 单元测试 `tests/web/` 全部通过

---

> 版本记录
> - V1.0（2026-07-23）：基于详细实现设计拆解为 6 个阶段、~60 个具体任务。
