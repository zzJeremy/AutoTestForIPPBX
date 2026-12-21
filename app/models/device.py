"""
测试设备模型
"""

import enum
from typing import Optional

from sqlalchemy import Enum as SAEnum
from sqlalchemy import Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin


class DeviceType(str, enum.Enum):
    """设备类型"""
    IPPBX = "ippbx"           # 被测 IPPBX
    PEER_PBX = "peer_pbx"     # 配合局
    PHONE = "phone"           # SIP 话机
    ITSP = "itsp"             # ITSP 对端
    E1_GATEWAY = "e1_gateway" # E1 网关


class DeviceStatus(str, enum.Enum):
    """设备状态"""
    ONLINE = "online"
    OFFLINE = "offline"
    TESTING = "testing"
    ERROR = "error"


class Device(Base, TimestampMixin):
    """测试设备表"""
    __tablename__ = "devices"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False, comment="设备名称")
    device_type: Mapped[DeviceType] = mapped_column(SAEnum(DeviceType), nullable=False, comment="设备类型")
    ip_address: Mapped[str] = mapped_column(String(50), nullable=False, comment="IP 地址")
    port: Mapped[int] = mapped_column(Integer, default=5060, comment="SIP 端口")
    status: Mapped[DeviceStatus] = mapped_column(SAEnum(DeviceStatus), default=DeviceStatus.OFFLINE, comment="设备状态")

    # SIP 配置
    sip_user: Mapped[str | None] = mapped_column(String(50), comment="SIP 账号")
    sip_password: Mapped[str | None] = mapped_column(String(100), comment="SIP 密码")
    sip_password_encrypted: Mapped[str | None] = mapped_column(
        String(512), comment="SIP 密码可逆密文（enc:v1:，运行链路解密）"
    )
    sip_extension: Mapped[str | None] = mapped_column(String(20), comment="分机号")

    # Web 管理
    web_url: Mapped[str | None] = mapped_column(String(200), comment="Web 管理地址")
    web_user: Mapped[str | None] = mapped_column(String(50), comment="Web 账号")
    web_password: Mapped[str | None] = mapped_column(String(100), comment="Web 密码")
    web_password_encrypted: Mapped[str | None] = mapped_column(
        String(512), comment="Web 密码可逆密文（enc:v1:，运行链路解密）"
    )

    # SSH 主控（检查配置生效、fs_cli 运维）
    ssh_user: Mapped[str | None] = mapped_column(String(50), comment="SSH 账号（主控运维）")
    ssh_port: Mapped[int | None] = mapped_column(Integer, default=22, comment="SSH 端口（默认 22）")
    ssh_password: Mapped[str | None] = mapped_column(String(100), comment="SSH 密码历史明文兼容列（新写入清空）")
    ssh_password_encrypted: Mapped[str | None] = mapped_column(
        String(512), comment="SSH 密码可逆密文（enc:v1:，检查链路解密）"
    )

    # 设备数据库（ippbx 库直连：配置生效判据、号码/字冠采集）
    db_user: Mapped[str | None] = mapped_column(String(50), comment="设备 MySQL 账号（ippbx 库）")
    db_port: Mapped[int | None] = mapped_column(Integer, default=3306, comment="设备 MySQL 端口（默认 3306，主机=设备 IP）")
    db_password: Mapped[str | None] = mapped_column(String(100), comment="设备 MySQL 密码历史明文兼容列（新写入清空）")
    db_password_encrypted: Mapped[str | None] = mapped_column(
        String(512), comment="设备 MySQL 密码可逆密文（enc:v1:，检查链路解密）"
    )

    # SEC-003 兼容：保留 bcrypt 哈希用于密码校验；单向哈希不能用于运行链路取回明文。
    # 新写入经 DeviceRepository 同时生成 password_hash 与 sip_password_encrypted，
    # 或调用 app.security.device_credentials.set_device_password（模型层不依赖 security）。
    password_hash: Mapped[Optional[str]] = mapped_column(String(255), nullable=True, comment="SIP 密码哈希（bcrypt）")

    # 描述
    description: Mapped[str | None] = mapped_column(Text, comment="设备描述")
    location: Mapped[str | None] = mapped_column(String(100), comment="设备位置")

    @property
    def has_secret(self) -> bool:
        """仅返回凭据是否存在，不读取或暴露任何明文/密文。"""
        return any(
            bool(getattr(self, field, None))
            for field in (
                "sip_password",
                "sip_password_encrypted",
                "password_hash",
                "web_password",
                "web_password_encrypted",
            )
        )

    def __repr__(self) -> str:
        return f"<Device(id={self.id}, name={self.name}, type={self.device_type}, ip={self.ip_address})>"
