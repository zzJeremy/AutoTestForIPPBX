"""
FB03 邮件发送服务

使用 aiosmtplib 异步发送邮件，支持纯文本/HTML 正文和附件。
SMTP 配置从 app.config.Settings 读取（smtp_host/smtp_port/smtp_user/smtp_password）。
"""

import logging
import os
import re
from email import encoders
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from typing import Optional

import aiosmtplib

from app.config import get_settings

logger = logging.getLogger(__name__)

RECIPIENT_WHITELIST_ENV = "IPPBX_NOTIFICATION_RECIPIENT_WHITELIST"
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _recipient_whitelist() -> list[str]:
    """Read the comma-separated recipient/domain whitelist from the environment."""
    raw = os.getenv(RECIPIENT_WHITELIST_ENV, "")
    return [item.strip().lower() for item in raw.split(",") if item.strip()]


def _recipient_allowed(recipient: str, whitelist: list[str]) -> bool:
    address = recipient.lower()
    domain = address.rsplit("@", 1)[-1]
    for item in whitelist:
        entry = item.lstrip("@")
        if "@" in entry:
            if address == entry:
                return True
        elif domain == entry:
            return True
    return False


def validate_recipients(to: list) -> list[str]:
    """Validate recipient syntax and the optional env whitelist.

    ``IPPBX_NOTIFICATION_RECIPIENT_WHITELIST`` is a comma-separated list of
    email addresses (``user@example.com``) and/or domains (``example.com``).
    When the variable is set, any recipient not covered by the list is
    rejected (fail closed). When it is unset, all syntactically valid
    recipients are allowed and a warning is logged; deployments that send
    notifications should configure the whitelist explicitly.
    """
    if not to:
        raise ValueError("At least one recipient is required")

    whitelist = _recipient_whitelist()
    if not whitelist:
        logger.warning(
            "%s is not configured; all syntactically valid recipients are allowed",
            RECIPIENT_WHITELIST_ENV,
        )

    recipients = []
    for raw in to:
        if not isinstance(raw, str):
            raise ValueError("Invalid recipient address")
        recipient = raw.strip()
        if not _EMAIL_RE.fullmatch(recipient):
            raise ValueError("Invalid recipient address")
        if whitelist and not _recipient_allowed(recipient, whitelist):
            raise ValueError(f"Recipient not allowed: {recipient}")
        recipients.append(recipient)
    return recipients


def resolve_report_attachments(report_ids: Optional[list]) -> list[str]:
    """Resolve report identifiers to files inside the configured report directory.

    Callers may only pass a report identifier (a file name under
    ``settings.report_dir``); absolute paths, ``..`` components and symlinks
    escaping the directory are rejected.
    """
    if not report_ids:
        return []

    report_dir = Path(get_settings().report_dir).resolve()
    resolved = []
    for raw in report_ids:
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError("Invalid report attachment identifier")
        identifier = raw.strip()
        if "\x00" in identifier:
            raise ValueError("Invalid report attachment identifier")

        relative = Path(identifier)
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("Invalid report attachment identifier")

        candidate = (report_dir / relative).resolve()
        if candidate != report_dir and not candidate.is_relative_to(report_dir):
            raise ValueError("Report attachment is outside the report directory")
        if not candidate.is_file():
            raise ValueError("Report attachment not found")
        resolved.append(str(candidate))
    return resolved


async def send_email(
    to: list,
    subject: str,
    body: str,
    attachments: Optional[list] = None,
    html: bool = False,
) -> bool:
    """异步发送邮件。

    Args:
        to: 收件人邮箱地址列表
        subject: 邮件主题
        body: 邮件正文（纯文本或 HTML）
        attachments: 报告标识列表（report_dir 下的文件名；不接受任意本地路径）
        html: 若为 True，body 视为 HTML 正文

    Returns:
        True 表示发送成功，False 表示失败
    """
    recipients = validate_recipients(to)
    attachment_paths = resolve_report_attachments(attachments)
    settings = get_settings()

    if not settings.smtp_host:
        logger.error("SMTP host not configured; cannot send email")
        return False

    # 构建邮件
    msg = MIMEMultipart()
    msg["Subject"] = subject
    msg["From"] = settings.smtp_user or "noreply@ippbx-autotest.local"
    msg["To"] = ", ".join(recipients)

    # 正文
    content_type = "html" if html else "plain"
    msg.attach(MIMEText(body, content_type, "utf-8"))

    # 附件
    for att_path in attachment_paths:
        path = Path(att_path)
        part = MIMEBase("application", "octet-stream")
        with open(path, "rb") as f:
            part.set_payload(f.read())
        encoders.encode_base64(part)
        part.add_header(
            "Content-Disposition",
            f'attachment; filename="{path.name}"',
        )
        msg.attach(part)

    # 发送
    try:
        use_tls = settings.smtp_port == 465
        await aiosmtplib.send(
            msg,
            hostname=settings.smtp_host,
            port=settings.smtp_port,
            username=settings.smtp_user or None,
            password=settings.smtp_password or None,
            start_tls=not use_tls and settings.smtp_port in (587, 25),
            use_tls=use_tls,
        )
        logger.info("Email sent to %d recipient(s): %s", len(recipients), subject)
        return True
    except Exception as exc:
        logger.error(
            "Failed to send email to %d recipient(s): %s",
            len(recipients),
            type(exc).__name__,
        )
        return False
