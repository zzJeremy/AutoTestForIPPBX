"""
系统设置模型
F003: 持久化平台配置到 settings 表
"""

from sqlalchemy import Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin


class SettingsModel(Base, TimestampMixin):
    """系统设置（键值对存储）"""

    __tablename__ = "settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String(100), unique=True, nullable=False, comment="设置键")
    value: Mapped[str] = mapped_column(Text, nullable=True, comment="设置值（字符串或 JSON）")
    category: Mapped[str] = mapped_column(String(50), nullable=True, comment="设置分类")
    description: Mapped[str] = mapped_column(String(255), nullable=True, comment="描述")
