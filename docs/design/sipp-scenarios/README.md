# SIPp 场景资产（SIP 协议/兼容性用例）

> 来源：`/opt/sipp-repo/scenarios`（sipp-scripts 仓库正本）
> 复制日期：2026-11-28
> 用途：`sip.*` / `interop.*` 场景模板的 `scenario_file` 引用

## 文件与用途

| 文件 | 原路径 | 用途 | 主要可覆盖变量 |
|---|---|---|---|
| `register_auth.xml` | `scenarios/register` | REGISTER / 401 Digest / 200 | `[field0]` 账号、`[field1]` 密码、`[remote_ip]` |
| `register_unreg.xml` | `scenarios/register` | 注销 Expires=0 | 账号、注册域 |
| `uac_basic.xml` | `scenarios/uac` | INVITE→100/180/200→ACK→BYE | `[field0]` 主叫、`[field1]` 被叫、目标地址 |
| `uac_cancel_after183.xml` | `scenarios/uac` | 180 后 CANCEL→487 | 主叫/被叫/目标 |
| `uas_486_busy.xml` | `scenarios/uas` | 被叫忙 486 | 监听端口、被叫 |
| `ims_uac_sample.xml` | `scenarios/by-device/ims` | IMS 出局 86/181 | 主叫/被叫/IMS 地址 |
| `uac_sipon.xml` | `scenarios/by-device/sipon` | Siphon UDP 出局 | 主叫/被叫/Siphon 地址 |
| `uac_sipon_hold.xml` | `scenarios/by-device/sipon` | Siphon hold/恢复 | 同上 |

## 运行方式（181 本机）

```bash
# 基本呼叫（UAC）
sipp 198.51.100.6:5060 -sf uac_basic.xml -i 198.51.100.20 -p 5090 \
  -m 1 -l 1 -trace_msg -message_file /tmp/msg.log

# 注册鉴权
sipp 198.51.100.6:5060 -sf register_auth.xml -inf account.csv \
  -m 1 -l 1 -trace_msg -message_file /tmp/reg.log

# UAS 侧（被叫忙）
sipp -sf uas_486_busy.xml -i 198.51.100.20 -p 5090 -m 1
```

## 判定

- 以 SIPp `message_file` 的报文序列为准（`SIP/2.0` 行 + 方法/CSeq）；
- 不单看 `SuccessfulCall`：`ON_TIMEOUT/ON_REJECT` 也计入；
- 兼容性用例需叠加设备侧抓包或 TGW/Siphon 日志；
- 固定 SIPp 版本（默认 3.7.7），版本差异会影响结果。

## 与模板对应

| 模板 | 场景 |
|---|---|
| `sip.register` | `register_auth.xml` |
| `sip.call_basic` | `uac_basic.xml` |
| `sip.call_cancel` | `uac_cancel_after183.xml` |
| `interop.sip_trunk` | `uac_basic.xml`（按对端替换目标地址） |
| `interop.ims_outbound` | `ims_uac_sample.xml` |
