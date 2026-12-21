"""既有 Vector → Elasticsearch 日志管道查询（优先复用，不重复造轮子）。

181 已有生产链路::

    PBX 单板 --UDP--> CSU relay（注入 BOARD[]）--> 181:5514 Vector
        --> ippbx_logs-YYYY.MM.DD
        --> pbx-session-aggregator.service --> ippbx_call_sessions

本模块只读查询：

- ``ippbx_call_sessions``：按 UUID 聚合的呼叫会话，适合做流程判定；
- ``ippbx_logs-*``：原始行，按 UUID 拉取作为证据；
- ``ippbx_logs-*`` 聚合：发现设备的真实板位/IP 映射。

边界：ES 为空/不可达时返回 ``None``/空列表，**不伪造成功**；由平台自建
接收端 spool 或 ``disp=1`` 文件读取兜底。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Sequence
from zoneinfo import ZoneInfo

import httpx

from app.services.pbx_log.boards import (
    BoardInfo,
    board_name_from_ip,
    normalize_board_name,
    slot_from_ip,
)
from app.services.pbx_log.parser import UgLogRecord, parse_line
from app.services.pbx_log.timeutil import iso, parse_iso

logger = logging.getLogger(__name__)

__all__ = [
    "EsClient",
    "EsError",
    "EsQueryResult",
    "board_from_es_hit",
    "record_from_es_hit",
]

DEFAULT_LOG_FIELDS = [
    "@timestamp", "event.original", "raw_message", "message", "clean_msg", "board",
    "board_ip", "src_board", "src_ip", "device", "model", "slot", "severity",
    "log_level", "UUID_Message", "call_uuid", "caller_num", "callee_num",
    "callee_num_prefixed", "caller_nums", "callee_nums", "sig_proto", "sig_msg",
    "sig_dir", "cr_num", "line_no", "cic", "cause_code", "e1_id", "call_duration",
    "end_reason",
]


class EsError(RuntimeError):
    """ES 查询失败。"""


@dataclass(slots=True)
class EsQueryResult:
    items: list
    total: int = 0
    truncated: bool = False
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None


_iso = iso


def _error(exc: Exception, limit: int = 200) -> str:
    return f"{type(exc).__name__}: {str(exc)[:limit]}"


def _normalize_timestamp(value: str | None) -> datetime | None:
    return parse_iso(value) if value else None


def board_from_es_hit(hit: dict) -> BoardInfo | None:
    """从一条 ES 日志文档提取板位信息（用于聚合后的桶或单文档）。"""
    source = hit.get("_source") or {}
    board_ip = source.get("board_ip") or source.get("src_board")
    if not board_ip:
        return None
    name = normalize_board_name(source.get("board"))
    if name == "unknown":
        name = board_name_from_ip(str(board_ip), str(source.get("device") or source.get("model") or ""))
    try:
        slot = int(source.get("slot")) if source.get("slot") is not None else slot_from_ip(str(board_ip))
    except (TypeError, ValueError):
        slot = slot_from_ip(str(board_ip))
    return BoardInfo(
        name=name,
        board_type="csu" if name.startswith("csu") else name if name != "unknown" else "unknown",
        ip=str(board_ip),
        slot=slot,
        model=source.get("device") or source.get("model"),
        source="es",
        extra={"src_ip": source.get("src_ip")},
    )


def record_from_es_hit(
    hit: dict,
    *,
    now: datetime,
    tz: ZoneInfo,
    seq: int | None = None,
) -> UgLogRecord | None:
    """把 ES 文档转换为内部 ``UgLogRecord``（保留原始行）。"""
    source = hit.get("_source") or {}
    event = source.get("event") or {}
    raw = (
        event.get("original")
        or source.get("raw_message")
        or source.get("clean_msg")
        or source.get("message")
        or ""
    )
    if not raw:
        return None

    timestamp = _normalize_timestamp(source.get("@timestamp"))
    record = parse_line(
        str(raw),
        now=now,
        tz=tz,
        packet_id=str(hit.get("_id") or ""),
    )
    if record is None:
        # 正文只有 "[D]..." 或被截断时仍要保留 ES 已提取字段。
        record = UgLogRecord(raw=str(raw), packet_id=str(hit.get("_id") or ""))
    if timestamp is not None:
        record.ts = timestamp
    if source.get("log_level"):
        record.level = str(source["log_level"]).upper()[:1]
    if source.get("severity"):
        record.extra["severity"] = source["severity"]

    # ES 已提取字段优先（Vector pipeline 的正则比通用解析器更贴合设备）
    for attr, field in (
        ("board_ip", "board_ip"),
        ("device", "device"),
        ("uuid", "UUID_Message"),
        ("call_id", "call_uuid"),
        ("caller", "caller_num"),
        ("callee", "callee_num"),
        ("cr", "cr_num"),
        ("line_no", "line_no"),
        ("cic", "cic"),
        ("cause", "cause_code"),
        ("e1", "e1_id"),
        ("protocol", "sig_proto"),
        ("message", "sig_msg"),
    ):
        value = source.get(field)
        if value not in (None, ""):
            setattr(record, attr, str(value))
    direction = str(source.get("sig_dir") or "").lower()
    if direction in {"tx", "send", "out"}:
        record.direction = "send"
    elif direction in {"rx", "recv", "receive", "in"}:
        record.direction = "receive"

    # 优先使用 ES 归一化字段重建 call_key
    record.derive_call_key(truncate_call_id=False)

    record.extra.update(
        {
            "es_id": hit.get("_id"),
            "es_index": hit.get("_index"),
            "src_board": source.get("src_board"),
            "src_ip": source.get("src_ip"),
            "model": source.get("model"),
            "slot": source.get("slot"),
            "end_reason": source.get("end_reason"),
            "call_duration": source.get("call_duration"),
        }
    )
    return record


class EsClient:
    """ES 查询客户端（httpx 异步）。"""

    def __init__(
        self,
        *,
        base_url: str,
        log_index: str = "ippbx_logs-*",
        session_index: str = "ippbx_call_sessions",
        timeout: float = 8.0,
        max_events: int = 20000,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.log_index = log_index
        self.session_index = session_index
        self.timeout = timeout
        self.max_events = max(100, int(max_events))
        self._client: httpx.AsyncClient | None = None

    async def __aenter__(self) -> "EsClient":
        await self._get_client()
        return self

    async def __aexit__(self, *exc) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self.base_url,
                timeout=self.timeout,
                follow_redirects=True,
            )
        return self._client

    async def _search(self, index: str, body: dict) -> dict:
        client = await self._get_client()
        response = await client.post(f"/{index}/_search", json=body)
        if response.status_code >= 400:
            raise EsError(f"ES HTTP {response.status_code}: {response.text[:200]}")
        return response.json()

    async def health(self) -> dict:
        """返回 ES/会话索引健康状态。"""
        try:
            client = await self._get_client()
            root = await client.get("/")
            sessions = await self._search(
                self.session_index,
                {"size": 0, "query": {"match_all": {}}},
            )
            return {
                "ok": root.status_code < 400,
                "cluster_name": root.json().get("cluster_name"),
                "session_docs": (sessions.get("hits") or {}).get("total", {}).get("value", 0),
            }
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": _error(exc)}

    async def discover_boards(
        self,
        *,
        device_ip: str,
        days: int = 7,
        size: int = 30,
    ) -> EsQueryResult:
        """按设备管理 IP 发现真实板位（board_ip / slot / model）。"""
        body = {
            "size": 0,
            "query": {"term": {"src_ip": device_ip}},
            "aggs": {
                "boards": {
                    "terms": {"field": "board_ip", "size": size, "order": {"_count": "desc"}},
                    "aggs": {
                        "names": {"terms": {"field": "board", "size": 10}},
                        "slots": {"terms": {"field": "slot", "size": 10}},
                        "models": {"terms": {"field": "model.keyword", "size": 10}},
                    },
                }
            },
        }
        try:
            data = await self._search(self.log_index, body)
            boards: list[BoardInfo] = []
            for bucket in data.get("aggregations", {}).get("boards", {}).get("buckets", []):
                board_ip = bucket.get("key")
                names = bucket.get("names", {}).get("buckets", [])
                slots = bucket.get("slots", {}).get("buckets", [])
                models = bucket.get("models", {}).get("buckets", [])
                source = {
                    "board_ip": board_ip,
                    "board": names[0]["key"] if names else None,
                    "slot": slots[0]["key"] if slots else slot_from_ip(str(board_ip)),
                    "model": models[0]["key"] if models else None,
                }
                info = board_from_es_hit({"_source": source})
                if info:
                    info.extra["doc_count"] = bucket.get("doc_count", 0)
                    boards.append(info)
            total = sum(int(board.extra.get("doc_count", 0)) for board in boards)
            return EsQueryResult(items=boards, total=total)
        except Exception as exc:  # noqa: BLE001
            return EsQueryResult(items=[], error=_error(exc))

    async def search_sessions(
        self,
        *,
        start: datetime,
        end: datetime,
        numbers: Sequence[str] | None = None,
        boards: Sequence[str] | None = None,
        limit: int = 200,
    ) -> EsQueryResult:
        """查询与执行窗口重叠的聚合呼叫会话。"""
        filters: list[dict] = [
            {"range": {"first": {"lte": _iso(end)}}},
            {"range": {"last": {"gte": _iso(start)}}},
        ]
        # 有号码时号码已足够选择性；板位字段是"主日志板"，多板呼叫可能落在别的板，
        # 再按板过滤会漏掉整通呼叫。
        if boards and not numbers:
            filters.append({"terms": {"board": list(boards)}})
        query: dict = {"bool": {"filter": filters}}
        if numbers:
            clauses = []
            for number in numbers:
                value = str(number)
                for field in ("caller_num", "callee_num", "callee_num_prefixed"):
                    clauses.append({"term": {field: value}})
            query["bool"]["should"] = clauses
            query["bool"]["minimum_should_match"] = 1

        body = {
            "size": min(max(1, limit), 1000),
            "query": query,
            "sort": [{"first": {"order": "asc", "unmapped_type": "date"}}],
            "_source": [
                "call_uuid",
                "first",
                "last",
                "log_count",
                "boards",
                "devices",
                "board",
                "src_board",
                "device",
                "caller_num",
                "callee_num",
                "callee_num_prefixed",
                "caller_nums",
                "callee_nums",
                "callee_nums_prefixed",
                "cics",
                "fsm_ids",
                "has_invite",
                "has_200",
                "has_bye",
                "has_fail",
                "has_cdr",
                "end_reason",
                "call_duration",
                "sample_msg",
            ],
        }
        try:
            data = await self._search(self.session_index, body)
            hits = data.get("hits", {})
            items = [dict(hit["_source"], _es_id=hit.get("_id")) for hit in hits.get("hits", [])]
            total = int(hits.get("total", {}).get("value", len(items)))
            return EsQueryResult(items=items, total=total, truncated=total > len(items))
        except Exception as exc:  # noqa: BLE001
            return EsQueryResult(items=[], error=_error(exc))

    async def fetch_call_events(
        self,
        call_uuids: Sequence[str],
        *,
        max_events: int | None = None,
    ) -> EsQueryResult:
        """按 UUID 拉取原始日志行（scroll 翻页，最多 max_events）。"""
        uuids = [str(value) for value in call_uuids if value]
        if not uuids:
            return EsQueryResult(items=[], total=0)
        body = {
            "size": min(2000, self.max_events),
            "query": {"terms": {"UUID_Message": uuids}},
            "_source": DEFAULT_LOG_FIELDS,
            # scroll 自带稳定游标；不能按 _id 排序（ES 禁 fielddata）。
            "sort": [{"@timestamp": {"order": "asc", "unmapped_type": "date"}}],
        }
        return await self._scroll(self.log_index, body, max_events or self.max_events)

    async def search_events(
        self,
        *,
        start: datetime,
        end: datetime,
        numbers: Sequence[str] | None = None,
        boards: Sequence[str] | None = None,
        max_events: int | None = None,
    ) -> EsQueryResult:
        """按时间窗拉取信令相关事件（会话索引缺失时兜底）。"""
        filters: list[dict] = [
            {"range": {"@timestamp": {"gte": _iso(start), "lte": _iso(end)}}},
        ]
        if boards and not numbers:
            filters.append({"terms": {"board": list(boards)}})
        if numbers:
            should: list[dict] = []
            for number in numbers:
                for field in ("caller_num", "callee_num", "callee_num_prefixed", "UUID_Message"):
                    should.append({"term": {field: str(number)}})
            filters.append({"bool": {"should": should, "minimum_should_match": 1}})
        filters.append(
            {
                "bool": {
                    "should": [
                        {"exists": {"field": "sig_proto"}},
                        {"exists": {"field": "UUID_Message"}},
                        {"exists": {"field": "line_no"}},
                        {"exists": {"field": "cause_code"}},
                    ],
                    "minimum_should_match": 1,
                }
            }
        )
        body = {
            "size": min(2000, self.max_events),
            "query": {"bool": {"filter": filters}},
            "_source": DEFAULT_LOG_FIELDS,
            # scroll 自带稳定游标；不能按 _id 排序（ES 禁 fielddata）。
            "sort": [{"@timestamp": {"order": "asc", "unmapped_type": "date"}}],
        }
        return await self._scroll(self.log_index, body, max_events or self.max_events)

    async def _scroll(self, index: str, body: dict, max_events: int) -> EsQueryResult:
        """ES scroll：稳定翻页，避免 from/size 超过 1 万限制。"""
        items: list[dict] = []
        scroll_id: str | None = None
        client = await self._get_client()
        try:
            response = await client.post(f"/{index}/_search?scroll=2m", json=body)
            if response.status_code >= 400:
                raise EsError(f"ES HTTP {response.status_code}: {response.text[:200]}")
            data = response.json()
            scroll_id = data.get("_scroll_id")
            hits = data.get("hits", {})
            items.extend(hits.get("hits", []))
            while len(items) < max_events:
                if not items or len(items) % body.get("size", 2000) != 0:
                    break
                page = await client.post(
                    "/_search/scroll",
                    json={"scroll": "2m", "scroll_id": scroll_id},
                )
                if page.status_code >= 400:
                    raise EsError(f"ES scroll HTTP {page.status_code}: {page.text[:200]}")
                page_data = page.json()
                scroll_id = page_data.get("_scroll_id") or scroll_id
                batch = page_data.get("hits", {}).get("hits", [])
                if not batch:
                    break
                items.extend(batch)
            items = items[:max_events]
            total = int(hits.get("total", {}).get("value", len(items)))
            return EsQueryResult(items=items, total=total, truncated=total > len(items))
        except Exception as exc:  # noqa: BLE001
            return EsQueryResult(items=[], error=_error(exc))
        finally:
            if scroll_id:
                try:
                    await client.request(
                        "DELETE", "/_search/scroll", json={"scroll_id": scroll_id}
                    )
                except Exception:  # noqa: BLE001
                    logger.debug("清理 ES scroll 失败", exc_info=True)
