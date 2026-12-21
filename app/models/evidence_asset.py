"""统一证据资产登记表（R-06）。

登记非判据类的二进制/归档证据（截图、PCAP、PBX 日志归档、SIPp 日志等），
统一保存存储方式、URI、SHA-256、大小与 MIME；原始本地路径保留为审计字段。
判据证据仍由 ``result_evidence`` 保存，两者共用 EvidenceStore 对象存储。
"""

from sqlalchemy import ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin

# 允许登记的证据资产类型（与迁移/仓库/API 校验保持一致）。
ASSET_KINDS = (
    "screenshot",
    "pcap",
    "pbx_log_archive",
    "sipp_log",
    "other",
)


class EvidenceAsset(Base, TimestampMixin):
    """一次执行关联的二进制/归档证据资产元数据。"""

    __tablename__ = "evidence_assets"
    __table_args__ = (
        Index("ix_evidence_assets_execution_id", "execution_id"),
        Index("ix_evidence_assets_result_id", "result_id"),
        Index("ix_evidence_assets_test_case_id", "test_case_id"),
        Index("ix_evidence_assets_kind", "kind"),
        Index("ix_evidence_assets_sha256", "sha256"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    execution_id: Mapped[int] = mapped_column(
        Integer, nullable=False, comment="执行记录 ID"
    )
    result_id: Mapped[int | None] = mapped_column(
        ForeignKey("test_results.id", ondelete="SET NULL"),
        nullable=True,
        comment="关联的 test_results 行",
    )
    test_case_id: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="用例 ID"
    )
    kind: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        comment="证据资产类型 screenshot/pcap/pbx_log_archive/sipp_log/other",
    )
    storage: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="local",
        server_default="local",
        comment="证据存储方式 local/s3",
    )
    uri: Mapped[str | None] = mapped_column(
        String(500), nullable=True, comment="证据存储位置 URI（本地相对路径或 s3://）"
    )
    sha256: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="证据内容 SHA-256"
    )
    size_bytes: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="证据字节数"
    )
    mime_type: Mapped[str | None] = mapped_column(
        String(100), nullable=True, comment="证据 MIME 类型"
    )
    original_path: Mapped[str | None] = mapped_column(
        String(500), nullable=True, comment="旧本地证据原始路径（审计/回填用）"
    )

    def __repr__(self) -> str:
        return (
            f"<EvidenceAsset(id={self.id}, execution_id={self.execution_id}, "
            f"kind={self.kind!r}, sha256={self.sha256!r})>"
        )
