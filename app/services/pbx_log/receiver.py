"""平台内置 PBX 日志 UDP 接收端。

用途：用例执行时把设备日志原样 spool 到磁盘，结束会话后按时间窗/板位/
关联键切片，固定为证据并入 PostgreSQL。默认端口 5515（既有 Vector 5514 不动）。

特点：

- 保留 UDP 包边界（``packet_id`` + ``packet_line``），每行 JSONL 逐字存储；
- 不依赖设备 ``BOARD[]`` 标签也能按源 IP 入库；
- 只追加，不在接收进程里做呼叫判定/数据库事务，避免慢库拖垮 UDP；
- 状态文件原子更新，API 可检查接收端是否存活；
- spool 自动按天轮转 + 保留期清理，证据归档不参与清理。

运行::

    python -m app.services.pbx_log.receiver --host 0.0.0.0 --port 5515

只接收 UDP；不监听 TCP，不做设备配置写入。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import signal
import socket
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import app.services.pbx_log.timeutil as timeutil
from app.services.pbx_log.parser import parse_packet

logger = logging.getLogger(__name__)


class ReceiverState:
    def __init__(self) -> None:
        self.started_at = timeutil.utcnow()
        self.last_received_at: datetime | None = None
        self.packets = 0
        self.lines = 0
        self.bytes = 0
        self.errors = 0
        self.boards: dict[str, int] = {}

    def payload(self, *, host: str, port: int, spool_dir: str, tz_name: str) -> dict:
        return {
            "ok": True,
            "pid": os.getpid(),
            "started_at": timeutil.iso(self.started_at),
            "last_received_at": timeutil.iso(self.last_received_at) if self.last_received_at else None,
            "host": host,
            "port": port,
            "spool_dir": spool_dir,
            "timezone": tz_name,
            "packets": self.packets,
            "lines": self.lines,
            "bytes": self.bytes,
            "errors": self.errors,
            "boards": dict(self.boards),
            "updated_at": timeutil.iso(timeutil.utcnow()),
        }


class UgLogReceiver:
    def __init__(
        self,
        *,
        host: str,
        port: int,
        spool_dir: Path,
        state_file: Path,
        tz: ZoneInfo,
        retention_days: int = 7,
    ) -> None:
        self.host = host
        self.port = port
        self.spool_dir = spool_dir
        self.state_file = state_file
        self.tz = tz
        self.retention_days = max(1, retention_days)
        self.state = ReceiverState()
        self._sock: socket.socket | None = None
        self._file = None
        self._file_date: str | None = None
        self._state_dirty = 0
        self._stop = asyncio.Event()

    def _open_spool(self, now: datetime) -> None:
        day = now.strftime("%Y-%m-%d")
        if self._file is not None and self._file_date == day:
            return
        self._close_file()
        self.spool_dir.mkdir(parents=True, exist_ok=True)
        path = self.spool_dir / f"{day}.jsonl"
        self._file = path.open("a", encoding="utf-8", buffering=1)
        self._file_date = day

    def _close_file(self) -> None:
        if self._file is not None:
            try:
                self._file.flush()
                self._file.close()
            finally:
                self._file = None
                self._file_date = None

    def _write_state(self) -> None:
        payload = self.state.payload(
            host=self.host,
            port=self.port,
            spool_dir=str(self.spool_dir),
            tz_name=str(self.tz),
        )
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.state_file.with_suffix(self.state_file.suffix + ".tmp")
        temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(temporary, self.state_file)
        self._state_dirty = 0

    def _cleanup_old_spool(self) -> None:
        cutoff = timeutil.utcnow() - timedelta(days=self.retention_days)
        cutoff_day = cutoff.strftime("%Y-%m-%d")
        for path in self.spool_dir.glob("????-??-??.jsonl"):
            if path.name[:10] < cutoff_day:
                try:
                    path.unlink()
                except OSError:
                    logger.warning("清理旧 spool 失败: %s", path)

    async def _handle_packet(self, data: bytes, addr) -> None:
        received_at = timeutil.utcnow()
        packet_id = uuid.uuid4().hex
        src_ip = addr[0] if isinstance(addr, tuple) else str(addr)
        self.state.packets += 1
        self.state.bytes += len(data)
        self.state.last_received_at = received_at
        self._state_dirty += 1
        self._open_spool(received_at)

        try:
            records = parse_packet(
                data,
                now=received_at,
                tz=self.tz,
                packet_id=packet_id,
            )
        except Exception:  # noqa: BLE001 - 坏包不能打断接收循环
            records = []
            self.state.errors += 1
            logger.warning("解析 UDP 包失败 src=%s", src_ip, exc_info=True)

        by_line = {record.packet_line: record for record in records}
        for index, line in enumerate(data.decode("utf-8", errors="replace").splitlines(), start=1):
            record = by_line.get(index)
            if record is None:
                if line.strip():
                    # 未识别但非空：仍写原始行，保证证据不丢
                    payload = {
                        "received_at": timeutil.iso(received_at),
                        "ts": None,
                        "line": line.rstrip("\r\n"),
                        "raw": line.rstrip("\r\n"),
                        "board_ip": None,
                        "src_ip": src_ip,
                        "packet_id": packet_id,
                        "packet_line": index,
                        "parsed": {},
                    }
                else:
                    continue
            else:
                payload = {
                    "received_at": timeutil.iso(received_at),
                    "ts": timeutil.iso(record.ts) if record.ts else None,
                    "line": record.raw,
                    "raw": record.raw,
                    "board_ip": record.board_ip,
                    "device": record.device,
                    "level": record.level,
                    "module": record.module,
                    "protocol": record.protocol,
                    "message": record.message,
                    "direction": record.direction,
                    "call_key": record.call_key,
                    "uuid": record.uuid,
                    "call_id": record.call_id,
                    "cr": record.cr,
                    "e1": record.e1,
                    "channel": record.channel,
                    "cic": record.cic,
                    "line_no": record.line_no,
                    "cause": record.cause,
                    "caller": record.caller,
                    "callee": record.callee,
                    "src_ip": src_ip,
                    "packet_id": packet_id,
                    "packet_line": record.packet_line,
                    "parsed": record.parsed_fields(),
                }
                board_key = record.board_ip or src_ip
                self.state.boards[board_key] = self.state.boards.get(board_key, 0) + 1
            self._file.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")
            self.state.lines += 1

        if self._state_dirty >= 25:
            self._write_state()

    async def _state_loop(self) -> None:
        last_write = 0.0
        while not self._stop.is_set():
            await asyncio.sleep(1.0)
            now = time.monotonic()
            # 即使没有新包也要心跳写状态，否则 API 会因 mtime 过期误报离线。
            if self._state_dirty or not self.state_file.exists() or now - last_write >= 10:
                self._write_state()
                last_write = now
            if int(time.time()) % 3600 < 2:
                self._cleanup_old_spool()

    async def run(self) -> None:
        self.spool_dir.mkdir(parents=True, exist_ok=True)
        self._cleanup_old_spool()
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8 * 1024 * 1024)
        except OSError:
            pass
        sock.setblocking(False)
        sock.bind((self.host, self.port))
        self._sock = sock
        self._write_state()
        logger.info("PBX 日志接收端启动 %s:%s/%s -> %s", self.host, self.port, "udp", self.spool_dir)
        state_task = asyncio.create_task(self._state_loop())
        loop = asyncio.get_running_loop()
        try:
            while not self._stop.is_set():
                try:
                    data, addr = await asyncio.wait_for(
                        loop.sock_recvfrom(sock, 65535), timeout=1.0
                    )
                except asyncio.TimeoutError:
                    continue
                await self._handle_packet(data, addr)
        except asyncio.CancelledError:
            raise
        finally:
            state_task.cancel()
            self._write_state()
            self._close_file()
            sock.close()
            logger.info("PBX 日志接收端停止: packets=%s lines=%s", self.state.packets, self.state.lines)

    def stop(self) -> None:
        self._stop.set()


async def _serve(args) -> None:
    receiver = UgLogReceiver(
        host=args.host,
        port=args.port,
        spool_dir=Path(args.spool_dir),
        state_file=Path(args.state_file),
        tz=ZoneInfo(args.timezone),
        retention_days=args.retention_days,
    )
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(signum, receiver.stop)
    try:
        await receiver.run()
    except asyncio.TimeoutError:
        pass


def build_parser() -> argparse.ArgumentParser:
    from app.config import get_settings

    settings = get_settings()
    base = Path(settings.pbx_log_dir or str(Path(settings.data_dir) / "pbx_log"))
    parser = argparse.ArgumentParser(description="PBX/IPPBX 日志 UDP 接收端")
    parser.add_argument("--host", default=os.getenv("IPPBX_PBX_LOG_RECEIVER_HOST", settings.pbx_log_receiver_host))
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.getenv("IPPBX_PBX_LOG_RECEIVER_PORT", str(settings.pbx_log_receiver_port))),
    )
    parser.add_argument(
        "--spool-dir",
        default=os.getenv("IPPBX_PBX_LOG_SPOOL_DIR", str(base / "spool")),
    )
    parser.add_argument(
        "--state-file",
        default=settings.pbx_log_receiver_state_file or str(base / "receiver_state.json"),
    )
    parser.add_argument("--timezone", default=os.getenv("IPPBX_DEVICE_TIMEZONE", "Asia/Shanghai"))
    parser.add_argument("--retention-days", type=int, default=int(os.getenv("IPPBX_PBX_LOG_SPOOL_RETENTION_DAYS", "7")))
    parser.add_argument("--status", action="store_true", help="打印现有状态文件并退出")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=os.getenv("IPPBX_LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if args.status:
        path = Path(args.state_file)
        if not path.exists():
            print(json.dumps({"ok": False, "error": f"状态文件不存在: {path}"}, ensure_ascii=False))
            return 2
        print(path.read_text(encoding="utf-8"))
        return 0
    asyncio.run(_serve(args))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
