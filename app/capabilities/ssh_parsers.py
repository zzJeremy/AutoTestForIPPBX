"""
SSH 命令输出解析（M12：从 ssh_plugin.py 提取的纯函数，不依赖 SSH 连接，便于单测）
"""

import re
from typing import NamedTuple


def parse_ntpq_peers(stdout: str) -> tuple[list[dict], str]:
    """解析 ``ntpq -p`` 输出。

    Returns:
        (peers, synchronized_peer)：peers 每项含 remote/synchronized/candidate/raw；
        synchronized_peer 为行首 '*' 的同步源（多个时取最后一个），没有则为 ""。
    """
    peers: list[dict] = []
    synchronized_peer = ""
    for line in stdout.splitlines():
        line = line.strip()
        # 跳过空行和表头
        if not line or line.startswith("remote") or line.startswith("===="):
            continue
        # 同步源行首为 '*'，候选源为 '+'
        is_sync = line.startswith("*")
        is_candidate = line.startswith("+")
        clean_line = line.lstrip("*+~#-o ").strip()
        parts = clean_line.split()
        if not parts:
            continue
        peers.append({
            "remote": parts[0],
            "synchronized": is_sync,
            "candidate": is_candidate,
            "raw": line,
        })
        if is_sync:
            synchronized_peer = parts[0]
    return peers, synchronized_peer


class PingStats(NamedTuple):
    transmitted: int = 0
    received: int = 0
    loss_percent: float = 100.0
    rtt_min: float = 0.0
    rtt_avg: float = 0.0
    rtt_max: float = 0.0


_PING_STATS_RE = re.compile(
    r'(\d+)\s+packets transmitted,\s*(\d+)\s+received(?:,\s*(\d+(?:\.\d+)?)%?\s+packet loss)?'
)
_PING_RTT_RE = re.compile(
    r'(?:rtt|round-trip)\s+min/avg/max(?:/mdev)?\s*=\s*([\d.]+)/([\d.]+)/([\d.]+)'
)


def parse_ping_stats(stdout: str) -> PingStats:
    """解析 ping 统计行（如 "4 packets transmitted, 4 received, 0% packet loss"）与 rtt 行。

    没有统计行时为默认值（0 发 0 收，丢包 100%）；有统计行但没有丢包率时丢包率保持 100。
    """
    transmitted = 0
    received = 0
    loss_percent = 100.0
    rtt_min = rtt_avg = rtt_max = 0.0

    stats_match = _PING_STATS_RE.search(stdout)
    if stats_match:
        transmitted = int(stats_match.group(1))
        received = int(stats_match.group(2))
        if stats_match.group(3):
            loss_percent = float(stats_match.group(3))

    rtt_match = _PING_RTT_RE.search(stdout)
    if rtt_match:
        rtt_min = float(rtt_match.group(1))
        rtt_avg = float(rtt_match.group(2))
        rtt_max = float(rtt_match.group(3))

    return PingStats(transmitted, received, loss_percent, rtt_min, rtt_avg, rtt_max)
