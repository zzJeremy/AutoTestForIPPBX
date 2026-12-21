# ADR-0001：显式 Mock 插件开关

## 状态

已接受

## 背景

历史上，当 `pjsua2` 或 `asyncssh` 等真实依赖缺失时，平台会静默回退到 mock 模式：
SIP Endpoint 变成空实现、SSH 命令返回伪造的成功输出。对真实设备联调/回归而言，
这种“隐式 mock”会让用例显示通过，但实际没有验证任何设备行为，属于典型的假通过。

## 决策

新增两个配置项，默认均为 `false`：

- `allow_mock_plugins`：是否允许在真实依赖缺失时使用 mock 插件。
- `allow_auth_disabled`：是否允许关闭鉴权（预留的同等安全开关）。

行为约定（fail-closed）：

1. `SipEndpoint.get_instance()` 在 `pjsua2` 不可用时：
   - `allow_mock_plugins=false` → 抛出 `RuntimeError`，明确提示 mock 插件已禁用；
   - `allow_mock_plugins=true` → 保留原有 mock 行为（仅本地/单测使用）。
2. `SshPlugin._get_connection()` 在 `asyncssh` 导入失败时：
   - `allow_mock_plugins=false` → 抛出 `RuntimeError`；
   - `allow_mock_plugins=true` → 保留原有 mock 回退（返回 `None`）。
   - 连接失败（非导入失败）仍然直接抛错，不会降级为 mock。

## 原因

- 真实设备测试必须验证真实协议栈与真实 SSH 通道，mock 只能证明代码路径可走通，
  不能证明设备行为正确。
- 默认关闭可避免 CI/生产环境因依赖缺失而“全绿”掩盖故障。
- 显式开关让本地开发和单元测试仍可安全使用 mock，且意图清晰可审计。

## 影响

- 依赖缺失时，原本静默 mock 的路径会显式失败，需要安装依赖或显式开启开关。
- 单测中涉及 mock 模式的用例通过 monkeypatch/配置显式允许 mock，不放宽生产默认值。

## 相关配置

- `IPPBX_ALLOW_MOCK_PLUGINS`（默认 `false`）
- `IPPBX_ALLOW_AUTH_DISABLED`（默认 `false`）
