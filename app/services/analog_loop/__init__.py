"""FXS/FXO 环回测试台（Analog Rig）。

模块边界：
- ``config``：拓扑/号码独占（单一事实源 ``config/analog_rig.yaml``）；
- ``esl``：FreeSWITCH ESL（SSH 直连通道）；
- ``db``：设备 state_line / CDR 只读；
- ``rig``：两通耦合呼叫的执行与证据采集；
- ``audio``：录音 Goertzel 判据。
"""

from app.services.analog_loop.config import (  # noqa: F401
    RigConfig,
    RigPort,
    get_rig_config,
    is_reserved,
    load_rig_config,
    reserved_numbers,
)

__all__ = [
    "RigConfig",
    "RigPort",
    "get_rig_config",
    "is_reserved",
    "load_rig_config",
    "reserved_numbers",
]
