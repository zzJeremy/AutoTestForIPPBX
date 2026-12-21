"""FA03：信令抓包文件下载 API。"""

from urllib.parse import quote

from fastapi import APIRouter, Depends, Response

from app.capabilities.base_plugin import BasePlugin
from app.core.errors import DependencyUnavailableError, InvalidInputError, NotFoundError
from app.engine.plugin_registry import get_plugin_registry

router = APIRouter(prefix="/api/signaling", tags=["signaling"])
PCAP_MEDIA_TYPE = "application/vnd.tcpdump.pcap"


def _is_leaf_filename(filename: str) -> bool:
    """下载接口只接受 pcap_dir 下的单层文件名，不接受路径或控制字符。"""
    return (
        bool(filename)
        and filename not in {".", ".."}
        and not any(character in filename for character in ("/", "\\", "\x00"))
        and all(ord(character) >= 32 and ord(character) != 127 for character in filename)
    )


def get_signaling_trace_plugin(filename: str) -> BasePlugin:
    """先校验文件名，再获取信令跟踪插件；未注册时按平台依赖不可用处理。"""
    if not _is_leaf_filename(filename):
        raise NotFoundError("PCAP file not found")
    plugin = get_plugin_registry().get("SignalingTrace")
    if plugin is None:
        raise DependencyUnavailableError("SignalingTrace plugin is not registered")
    return plugin


def _content_disposition(filename: str) -> str:
    """生成安全的 attachment 头，并支持非 ASCII 文件名。"""
    if filename.isascii():
        escaped = filename.replace("\\", "\\\\").replace('"', '\\"')
        return f'attachment; filename="{escaped}"'
    return f"attachment; filename*=UTF-8''{quote(filename, safe='')}"


@router.get(
    "/pcap/{filename:path}",
    response_class=Response,
    responses={
        200: {"content": {PCAP_MEDIA_TYPE: {"schema": {"type": "string", "format": "binary"}}}},
        404: {"description": "PCAP file not found"},
        503: {"description": "PCAP export dependency unavailable"},
    },
)
async def download_pcap(
    filename: str,
    plugin: BasePlugin = Depends(get_signaling_trace_plugin),
) -> Response:
    """通过插件读取真实 PCAP 字节并作为附件返回，不做 JSON 序列化。"""
    if not _is_leaf_filename(filename):
        raise NotFoundError("PCAP file not found")

    try:
        content = await plugin.execute("export_pcap", source_file=filename)
    except (InvalidInputError, NotFoundError, FileNotFoundError):
        raise NotFoundError("PCAP file not found") from None

    if not isinstance(content, bytes):
        raise RuntimeError("SignalingTrace export_pcap returned non-bytes content")

    return Response(
        content=content,
        media_type=PCAP_MEDIA_TYPE,
        headers={"Content-Disposition": _content_disposition(filename)},
    )
