"""音频判据：WAV 能量/频率（Goertzel），用于证明模拟 A/D-D/A 通路真的通。

FS ``uuid_record`` 落在设备本地，经 SFTP 取回后分析。纯标准库实现。
"""

from __future__ import annotations

import asyncio
import math
import struct
import wave
from pathlib import Path
from typing import Iterable

import asyncssh


def _frames(path: str | Path) -> tuple[list[int], int]:
    with wave.open(str(path), "rb") as wav:
        rate = wav.getframerate()
        channels = wav.getnchannels()
        width = wav.getsampwidth()
        raw = wav.readframes(wav.getnframes())
    if width == 1:
        # 8bit 不常见；按字节归一化到 16bit
        samples = [(b - 128) << 8 for b in raw]
    else:
        samples = list(struct.unpack(f"<{len(raw) // 2}h", raw[: len(raw) // 2 * 2]))
    if channels > 1:
        samples = samples[::channels]
    return samples, rate


def goertzel(samples: Iterable[int], rate: int, freq: float) -> float:
    """单频能量（归一化到采样点数）。"""

    data = list(samples)
    n = len(data)
    if not n or rate <= 0:
        return 0.0
    k = int(0.5 + n * freq / rate)
    omega = 2.0 * math.pi * k / n
    coeff = 2.0 * math.cos(omega)
    s_prev = s_prev2 = 0.0
    for sample in data:
        s = sample + coeff * s_prev - s_prev2
        s_prev2, s_prev = s_prev, s
    power = s_prev2 * s_prev2 + s_prev * s_prev - coeff * s_prev * s_prev2
    return power / n


def analyze_tones(path: str | Path, freqs: Iterable[float]) -> dict:
    """多频点分析（并发串音）：返回每个频点的归一化能量占比。"""

    samples, rate = _frames(path)
    if not samples:
        return {"ok": False, "reason": "empty wav", "ratios": {}}
    total = sum(float(s) * s for s in samples) / len(samples)
    ratios: dict[float, float] = {}
    for freq in freqs:
        power = goertzel(samples, rate, float(freq))
        ratios[float(freq)] = power / (total * len(samples)) if total > 0 else 0.0
    return {
        "ok": max(ratios.values(), default=0.0) >= 0.2,
        "rate": rate,
        "samples": len(samples),
        "duration": round(len(samples) / rate, 3) if rate else 0,
        "ratios": {str(int(k)): round(v, 4) for k, v in ratios.items()},
    }


def analyze_tone(path: str | Path, freq: float = 1000.0) -> dict:
    samples, rate = _frames(path)
    if not samples:
        return {"ok": False, "reason": "empty wav", "samples": 0}
    total = sum(float(s) * s for s in samples) / len(samples)
    tone = goertzel(samples, rate, freq)
    # Goertzel 功率随采样点数线性增长；除以 N 归一到"均方能量"量纲，
    # 纯正弦约为 0.5，便于设置统一阈值。
    ratio = tone / (total * len(samples)) if total > 0 else 0.0
    rms = math.sqrt(total)
    return {
        "ok": ratio >= 0.20 and rms >= 50,
        "freq": freq,
        "rate": rate,
        "samples": len(samples),
        "duration": round(len(samples) / rate, 3) if rate else 0,
        "rms": round(rms, 2),
        "tone_power": round(tone, 2),
        "ratio": round(ratio, 4),
    }


async def fetch_file(
    ssh: asyncssh.SSHClientConnection,
    remote: str,
    local: str | Path,
    *,
    retries: int = 3,
) -> Path:
    """取回录音；设备 sshd MaxSessions=1，SFTP 偶发打不开时短重试。"""

    target = Path(local)
    target.parent.mkdir(parents=True, exist_ok=True)
    last_error: Exception | None = None
    for attempt in range(retries):
        try:
            async with ssh.start_sftp_client() as sftp:
                await sftp.get(remote, str(target))
            return target
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            await asyncio.sleep(0.4 * (attempt + 1))
    raise RuntimeError(f"fetch {remote} failed: {last_error}")
