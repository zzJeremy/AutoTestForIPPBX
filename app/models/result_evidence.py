"""判据证据：每条 assertion/verifier 的执行结果与原始载荷。

解决 TestResult 无证据字段、验证明细只在内存的问题。
"""

from sqlalchemy import JSON, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin


class ResultEvidence(Base, TimestampMixin):
    """一次执行中某条判据的证据。"""

    __tablename__ = "result_evidence"
    __table_args__ = (
        Index("ix_result_evidence_case", "test_case_id"),
        Index("ix_result_evidence_execution", "execution_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    result_id: Mapped[int | None] = mapped_column(
        ForeignKey("test_results.id", ondelete="CASCADE"), comment="关联的 test_results 行"
    )
    execution_id: Mapped[int] = mapped_column(Integer, nullable=False, comment="执行记录 ID")
    test_case_id: Mapped[int] = mapped_column(Integer, nullable=False, comment="用例 ID")

    assertion_id: Mapped[str] = mapped_column(String(80), nullable=False, comment="判据 ID")
    assertion_type: Mapped[str] = mapped_column(String(30), nullable=False, comment="判据类型/验证器")
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, comment="pass/fail/missing/inconclusive/skipped"
    )
    source: Mapped[str | None] = mapped_column(String(40), comment="证据来源")
    payload: Mapped[dict | None] = mapped_column(JSON, comment="原始证据载荷")
    digest: Mapped[str | None] = mapped_column(String(64), comment="载荷摘要")
    step_index: Mapped[int | None] = mapped_column(Integer, comment="关联步骤序号")

    # R-06：证据存储抽象元数据（可空，兼容既有行；新行由 EvidenceStore 写入）。
    storage: Mapped[str | None] = mapped_column(
        String(16),
        nullable=True,
        default="inline",
        server_default="inline",
        comment="证据存储方式 inline/local/s3",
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
