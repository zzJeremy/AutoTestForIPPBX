"""PBX/IPPBX 设备日志模块。

公开入口：

- ``UgLogSessionManager``：用例级采集、证据固定、入库、分析；
- ``EsClient``：复用现有 Vector→ES 管道；
- ``UgLogReceiver``：平台内置 UDP 接收端（可选，5515）；
- ``analyze_records`` / ``analyze_es_sessions``：流程与异常判定。

设计文档：``docs/design/pbx-log-module-design.md``。
"""

from app.services.pbx_log.analysis import analyze_es_sessions, combine_analysis
from app.services.pbx_log.boards import BoardInfo, boards_for_case, merge_boards
from app.services.pbx_log.es import EsClient
from app.services.pbx_log.flow import AnalysisResult, Finding, analyze_records
from app.services.pbx_log.session import UgLogSessionManager

__all__ = [
    "AnalysisResult",
    "BoardInfo",
    "EsClient",
    "Finding",
    "UgLogSessionManager",
    "analyze_es_sessions",
    "analyze_records",
    "boards_for_case",
    "combine_analysis",
    "merge_boards",
]
