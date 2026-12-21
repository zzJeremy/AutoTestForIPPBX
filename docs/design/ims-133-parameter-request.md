# IMS-133 对接参数采集要求（给 Workbench）

> 目标：补齐第二套 IMS（198.51.100.24:5054）的对接参数，使 `TC-INT-012` 可执行。
> 回传方式：按下方表格填写 + 附命令输出；密码不要明文回传（放 `/etc/sysconfig/` 或密码管理器，只告知路径）。

## 一、必填三项

### 1. 字冠

| 项 | 填写 | 说明 |
|---|---|---|
| IMS-133 → TGW 出局字冠 | | 例如 86 / 181 |
| TGW → IMS-133 入局字冠 | | 入局是否需要字冠 |
| 扣码端 | | S-CSCF / IBCF / TGW |
| 扣码位数 | | 0 / 2 / 3 |
| 字冠是否可配置 | | 是/否；改动是否影响现网 |

### 2. 测试号码

| 项 | 填写 | 说明 |
|---|---|---|
| 主叫号码（IMS 侧） | | 已在 IMS 开户的 MSISDN/IMPI |
| 主叫 IMSI | | PyHSS/IMS 侧开户标识 |
| 被叫号码（对端） | | TGW/6局侧可达号码 |
| 号段/归属 | | 例如 1392808xxxx |
| 是否支持被叫为 6U 48xxxx | | 是/否 |

### 3. 认证

| 项 | 填写 | 说明 |
|---|---|---|
| 认证方式 | | Digest / IP 白名单 / 无 |
| Digest username | | 仅填用户名 |
| Digest realm | | 是否 examplevendor.com |
| 密码存放位置 | | 只填路径，不回传明文 |
| IP 白名单源地址 | | TGW 侧源 IP / 平台 181 源 IP |

## 二、附带确认

| 项 | 命令/方法 | 期望 |
|---|---|---|
| IMS 5054 监听 | `ss -lunp \| grep 5054` | 有监听 |
| TGW 133 网关 used | `select station_id,name,used,outbound_proxy,ip_port,local_port from call_gateway where station_id=133;` | used=1 |
| 133 路由 | `select * from route_list_entry where gateway_id=133;` | 至少 1 条 |
| realm | `grep -i realm` 或 IMS 配置 | examplevendor.com |
| OPTIONS 连通性 | `sipp 198.51.100.24:5054 -sf uac_options.xml -m 1` | 200/405 均可 |
| 编解码 | IMS 侧 `codec` 配置 | G711A/G729/AMR |

## 三、请在 TGW / IMS 侧执行并回传输出

```bash
# 1) TGW 网关与路由
mysql -uroot -p ippbx -e "select station_id,name,used,outbound_proxy,ip_port,local_port,realm from call_gateway where station_id=133;"
mysql -uroot -p ippbx -e "select * from route_list_entry where gateway_id=133;"

# 2) 连通性
ss -lunp | grep 5054
timeout 5 bash -c 'echo > /dev/tcp/198.51.100.24/5054' && echo TCP-OK || echo TCP-FAIL

# 3) 若为 Digest，确认账号存在（不要回传密码）
#    IMS 侧 PyHSS/开户表按实际路径查询
```

## 四、回传模板

```text
IMS-133：
- 出局字冠：
- 入局字冠：
- 扣码端/位数：
- 主叫号码/IMSI：
- 被叫号码：
- 认证方式：
- Digest username/realm：
- 密码路径：
- 5054 监听：是/否
- TGW 133 used：0/1
- 133 路由条数：
- 编解码：
- 备注：
```

## 五、验收标准

1. TGW `call_gateway 133 used=1`，且至少一条 `route_list_entry.gateway_id=133`；
2. 用采集到的主叫/字冠发起一次 INVITE，能收到 100/180/200 或明确错误码；
3. 把参数回填到 `docs/design/局域网组网配置表_20261109.xlsx` 的 SIP 中继表（IMS-133 行）；
4. 平台侧把 `TC-INT-012` 从「待补参数」改为「可执行」。
