"""
通知 API — FB03 邮件发送
/api/notification
"""

import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.api.schemas import ApiResponse, NotificationEmailResult
from app.security.deps import require_scope_when_enabled

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/notification", tags=["notification"])


class EmailRequest(BaseModel):
    """邮件发送请求"""
    to: list[str] = Field(..., min_length=1, description="收件人列表")
    subject: str = Field(..., min_length=1, max_length=200, description="邮件主题")
    body: str = Field(..., description="邮件正文")
    report_id: Optional[str] = Field(None, description="报告标识（report_dir 下的文件名）")
    report_ids: Optional[list[str]] = Field(None, description="报告标识列表")
    attachments: Optional[list[str]] = Field(
        None,
        description="[兼容字段] 仅接受报告标识；任意文件系统路径会被拒绝",
    )
    html: bool = Field(False, description="正文是否为 HTML")


@router.post("/email", response_model=ApiResponse[NotificationEmailResult])
async def send_email_api(
    req: EmailRequest,
    _admin: dict = Depends(require_scope_when_enabled("notification:write")),
):
    """FB03: 发送邮件（支持附件）"""
    try:
        from app.services.email_sender import send_email

        report_ids = []
        if req.report_id:
            report_ids.append(req.report_id)
        if req.report_ids:
            report_ids.extend(req.report_ids)
        if req.attachments:
            report_ids.extend(req.attachments)

        ok = await send_email(
            to=req.to,
            subject=req.subject,
            body=req.body,
            attachments=report_ids or None,
            html=req.html,
        )
        if not ok:
            raise HTTPException(status_code=502, detail="Failed to send email")
        return ApiResponse(
            success=True,
            message="Email sent",
            data={"recipients": len(req.to), "subject": req.subject},
        )
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception:
        logger.exception("Failed to send email")
        raise HTTPException(status_code=500, detail="internal error")
