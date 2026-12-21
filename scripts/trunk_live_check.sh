#!/usr/bin/env bash
# FXS 终端 → 数字/SIP 中继 出入局真机验证（预约 + 运行 + 清场 + 释放）。
# 不修改设备配置；结束 hupall 清场并核对无残留。证据输出到 $EVIDENCE_DIR。
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
DEVICE="${DEVICE:-198.51.100.6}"
AGENT="${AGENT:-opencode-fxs-trunk}"
PORT="${PORT:-0}"
EVIDENCE_DIR="${EVIDENCE_DIR:-docs/testing/sessions/fxs-p3-evidence}"
RESTORE_PLAN="仅 FXS/PRI/SIP 中继呼叫探测，不改路由/中继/CIC/Logger；结束 hupall 清场 + 释放"
CLI=(python3 scripts/analog_rig.py)

set -a
[ -f /etc/sysconfig/ippbx-test ] && . /etc/sysconfig/ippbx-test
set +a

mkdir -p "$EVIDENCE_DIR"
acquired=0
if scripts/atip lease "$DEVICE" acquire --agent "$AGENT" --ttl 3600 --restore-plan "$RESTORE_PLAN"; then
  acquired=1
fi

if [ "$acquired" -ne 1 ]; then
  echo "BLOCKED: 无法获取设备预约 $DEVICE（只读；不得绕过）"
  exit 2
fi

rc=0
trap 'scripts/atip lease "$DEVICE" release --agent "$AGENT" || true' EXIT

# SIP 中继入局的前提：测试主机的 Asterisk 中继对端（gw255 的 outbound_proxy）就绪。
# 只改测试主机自己的 pjsip.conf，幂等；未就绪时 sip_in 会按 blocked 记录，不判产品失败。
if ! scripts/trunk_peer_setup.sh; then
  echo "WARN: SIP 中继对端未就绪，sip_in 预计 blocked（不改被测设备）" >&2
fi

for trunk in sip_out sip_in pri_out pri_in; do
  scenario="trunk_outbound"
  [ "$trunk" = sip_in ] && scenario="trunk_inbound"
  [ "$trunk" = pri_in ] && scenario="trunk_inbound"
  echo "=== trunk=$trunk scenario=$scenario port=$PORT ==="
  "${CLI[@]}" trunk "$trunk" --port "$PORT" --no-audio --evidence-dir "$EVIDENCE_DIR" || rc=$?
done

"${CLI[@]}" cleanup || rc=$?
exit "$rc"
