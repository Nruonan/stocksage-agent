"""深度报告 API（#37 异步任务 + HTML 产物下载）。"""

from __future__ import annotations

import re
from pathlib import Path

from fastapi import APIRouter, Depends, Query
from fastapi.responses import FileResponse, HTMLResponse

from app.dependencies.auth import current_user_id, get_current_user
from app.models.user import User
from app.services import report_job_service
from app.utils.response import error_response, success_response

router = APIRouter(prefix="/report", tags=["深度报告"])

# 产物文件名白名单：{code}-{as_of}.html，防止路径穿越
_FILE_NAME_RE = re.compile(r"^[0-9A-Za-z_.-]+\.html$")


@router.post("/jobs")
async def create_report_job(
    body: dict,
    current_user: User = Depends(get_current_user),
):
    """创建深度报告生成任务。

    body: {code: str, name?: str, style?: str, reuse?: bool}
    同股票同日已有成功任务时直接返回既有 job（as_of 复用，不重复采集）。
    """
    code = str(body.get("code") or "").strip()
    if not re.fullmatch(r"\d{6}", code):
        return error_response(code=400, message="请提供 6 位 A 股代码")
    name = str(body.get("name") or "").strip()
    style = str(body.get("style") or "standard").strip() or "standard"
    reuse = body.get("reuse", True)
    reuse = bool(reuse) if isinstance(reuse, bool) else str(reuse).lower() != "false"

    user_id = current_user_id(current_user)
    if reuse:
        existing = await report_job_service._find_today_success(user_id, code)
        if existing:
            return success_response(
                data={"job": existing, "deduplicated": True},
                message=f"{existing.get('stock_name') or code} 今日报告已生成，直接复用",
            )

    job_id = await report_job_service._insert_job(
        {
            "user_id": user_id,
            "stock_code": code,
            "stock_name": name,
            "style": style,
            "status": "pending",
            "stage": "排队中",
            "progress": 0,
        }
    )
    report_job_service.start_job(job_id, code, name, style, reuse=reuse)
    job = await report_job_service.get_job(job_id, user_id)
    return success_response(data={"job": job, "deduplicated": False}, message="任务已创建")


@router.get("/jobs/{job_id}")
async def get_report_job(job_id: int, current_user: User = Depends(get_current_user)):
    """查询任务状态与进度。"""
    job = await report_job_service.get_job(job_id, current_user_id(current_user))
    if job is None:
        return error_response(code=404, message="任务不存在或无权访问")
    return success_response(data={"job": job})


@router.get("/jobs")
async def list_report_jobs(
    code: str = Query(default="", description="按股票代码过滤"),
    limit: int = Query(default=20, ge=1, le=50),
    current_user: User = Depends(get_current_user),
):
    """当前用户的最近报告任务。"""
    jobs = await report_job_service.list_jobs(current_user_id(current_user), code, limit)
    return success_response(data={"items": jobs, "total": len(jobs)})


@router.get("/output/{file_name}", response_class=HTMLResponse)
async def get_report_output(file_name: str):
    """HTML 产物预览/下载（iframe 预览与下载共用；产物文件名无用户信息）。"""
    if not _FILE_NAME_RE.fullmatch(file_name):
        return error_response(code=400, message="非法文件名")
    from app.config import settings

    path = settings.PROJECT_ROOT / "outputs" / "reports" / file_name
    if not path.is_file():
        return error_response(code=404, message="报告文件不存在或已清理")
    return FileResponse(str(path), media_type="text/html")
