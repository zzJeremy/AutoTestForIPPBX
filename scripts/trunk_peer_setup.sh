#!/usr/bin/env bash
# 配置测试主机的 SIP 中继对端（Asterisk），用于「SIP 中继入局呼 FXS」拨测。
#
# 原理：被测设备把 gw255 AST_1181_15082 的 outbound_proxy（198.51.100.9:15082）
# 认作该 SIP 中继的对端。只有在那个地址端口监听、且由它发起的 INVITE，设备才当成
# 该中继的入局来话（CDR DirIn=255）；测试主机随机源端口的裸 UAC 会被 public 上下文
# 以 183 X-FS-Local-Play=503(caller_limit.wav) 拒答。
#
# 本脚本只改测试主机自己的 Asterisk 配置（幂等）：
#   [dut-in] endpoint + [dut-in-aor] aor，contact 指向设备外部 SIP 中继端口。
# 不碰被测设备。AMI 口令不入库（运行时从 manager.conf 读）。
#
# 用法：scripts/trunk_peer_setup.sh [--dut 198.51.100.20:5090] [--check]
set -uo pipefail

CONF="${TRUNK_PEER_CONF:-/opt/autotest-trunk-peer/conf/pjsip.conf}"
CONTAINER="${TRUNK_PEER_CONTAINER:-autotest-asterisk}"
ENDPOINT="${TRUNK_PEER_ENDPOINT:-dut-in}"
DUT="${DUT_SIP:-198.51.100.20:5090}"
CHECK_ONLY=0

while [ $# -gt 0 ]; do
  case "$1" in
    --dut) DUT="$2"; shift 2 ;;
    --conf) CONF="$2"; shift 2 ;;
    --endpoint) ENDPOINT="$2"; shift 2 ;;
    --container) CONTAINER="$2"; shift 2 ;;
    --check) CHECK_ONLY=1; shift ;;
    -h|--help) sed -n '2,18p' "$0"; exit 0 ;;
    *) echo "unknown arg: $1" >&2; exit 3 ;;
  esac
done

if [ ! -f "$CONF" ]; then
  echo "BLOCKED: 找不到对端 pjsip.conf: $CONF（先起 autotest-asterisk 对端）" >&2
  exit 2
fi

marker_begin="; >>> analog-rig-inbound (由 scripts/trunk_peer_setup.sh 维护，勿手改)"
marker_end="; <<< analog-rig-inbound"

if [ "$CHECK_ONLY" -eq 0 ]; then
  python3 - "$CONF" "$ENDPOINT" "$DUT" "$marker_begin" "$marker_end" <<'PY'
import re
import sys

conf, endpoint, dut, begin, end = sys.argv[1:6]
text = open(conf, encoding="utf-8").read()
block = (
    f"{begin}\n"
    f"[{endpoint}]\n"
    "type=endpoint\n"
    f"aors={endpoint}-aor\n"
    "context=from-test\n"
    "disallow=all\n"
    "allow=alaw\n"
    "allow=ulaw\n"
    "direct_media=no\n"
    f"[{endpoint}-aor]\n"
    "type=aor\n"
    f"contact=sip:{dut}\n"
    f"{end}\n"
)
pattern = re.compile(re.escape(begin) + r".*?" + re.escape(end) + r"\n?", re.S)
if pattern.search(text):
    text = pattern.sub(block, text, count=1)
else:
    text = text.rstrip("\n") + "\n\n" + block
open(conf, "w", encoding="utf-8").write(text)
print(f"[trunk-peer] {conf}: [{endpoint}] -> sip:{dut}")
PY
  docker exec "$CONTAINER" asterisk -rx 'pjsip reload' >/dev/null 2>&1 || {
    echo "BLOCKED: pjsip reload 失败（容器 $CONTAINER 不在运行？）" >&2
    exit 2
  }
fi

ok=0
for _ in 1 2 3 4 5 6; do
  ep_ok=0; aor_ok=0
  docker exec "$CONTAINER" asterisk -rx "pjsip show endpoint $ENDPOINT" 2>/dev/null \
    | grep -q "Endpoint:  *$ENDPOINT" && ep_ok=1
  docker exec "$CONTAINER" asterisk -rx "pjsip show aor $ENDPOINT-aor" 2>/dev/null \
    | grep -q "Contact:.*sip:$DUT" && aor_ok=1
  if [ "$ep_ok" -eq 1 ] && [ "$aor_ok" -eq 1 ]; then ok=1; break; fi
  sleep 1
done

if [ "$ok" -ne 1 ]; then
  echo "FAIL: 对端端点未生效（$ENDPOINT / $ENDPOINT-aor → sip:$DUT）" >&2
  exit 1
fi
echo "PASS: 中继对端就绪 $ENDPOINT → sip:$DUT（$CONTAINER）"
