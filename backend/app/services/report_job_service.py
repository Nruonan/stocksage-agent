"""深度报告异步任务编排（#37）。

POST /report/jobs 创建任务 → 后台线程采集快照（report_service.collect_snapshot）
→ 渲染 HTML（report_renderer.render_report_html）→ 更新 report_jobs 状态。

单进程内并发上限 2（与 akshare 共享限速队列，不另开线程池抢跑）；
同股票同日已有成功任务时直接返回既有 job（快照复用，秒回）。
"""

from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from typing import Any, Optional

from sqlalchemy import desc, select

from app.models.database import async_session_factory
from app.models.report_job import ReportJob
from app.services import report_renderer, report_service

logger = logging.getLogger(__name__)

_MAX_CONCURRENT = 2
_executor = ThreadPoolExecutor(max_workers=_MAX_CONCURRENT, thread_name_prefix="report-job")

# 任务进度回调注册表：job_id -> callback（事件循环内注册，线程内调用）
_progress_cbs: dict[int, Any] = {}
_cbs_lock = threading.Lock()


def _set_progress_cb(job_id: int, cb: Any) -> None:
    with _cbs_lock:
        _progress_cbs[job_id] = cb


def _pop_progress_cb(job_id: int) -> Optional[Any]:
    with _cbs_lock:
        return _progress_cbs.pop(job_id, None)


def _run_async(coro: Any) -> Any:
    """后台线程安全调度异步写库：复用 quality_record_service 的主循环注册模式。"""
    import asyncio

    from app.services.quality_record_service import _get_quality_record_event_loop

    target_loop = _get_quality_record_event_loop()
    try:
        asyncio.get_running_loop()
        # 意外在事件循环内被调用：直接同步执行（FastAPI to_thread 场景不会走到这里）
        return coro
    except RuntimeError:
        pass
    if target_loop is not None and target_loop.is_running():
        future = asyncio.run_coroutine_threadsafe(coro, target_loop)
        return future.result(timeout=30)
    # 无主循环（单测/脚本）：独立事件循环执行
    return asyncio.get_event_loop_policy().new_event_loop().run_until_complete(coro)


# ---------------------------------------------------------------------------
# DB 读写
# ---------------------------------------------------------------------------

async def _insert_job(payload: dict) -> int:
    async with async_session_factory() as session:
        job = ReportJob(**payload)
        session.add(job)
        await session.commit()
        await session.refresh(job)
        return job.id


async def _update_job(job_id: int, **fields: Any) -> None:
    async with async_session_factory() as session:
        job = await session.get(ReportJob, job_id)
        if job is None:
            return
        for key, value in fields.items():
            setattr(job, key, value)
        await session.commit()


async def get_job(job_id: int, user_id: str) -> Optional[dict]:
    """查询单个任务（按用户隔离）。"""
    async with async_session_factory() as session:
        job = await session.get(ReportJob, job_id)
        if job is None or job.user_id != user_id:
            return None
        return job.to_dict()


async def list_jobs(user_id: str, code: str = "", limit: int = 20) -> list[dict]:
    """查询当前用户最近任务。"""
    async with async_session_factory() as session:
        stmt = select(ReportJob).where(ReportJob.user_id == user_id)
        if code:
            stmt = stmt.where(ReportJob.stock_code == code)
        stmt = stmt.order_by(desc(ReportJob.id)).limit(max(1, min(int(limit), 50)))
        rows = (await session.execute(stmt)).scalars().all()
        return [job.to_dict() for job in rows]


async def _find_today_success(user_id: str, code: str) -> Optional[dict]:
    """同股票同日已有成功任务时返回它（避免重复采集）。"""
    today = date.today().isoformat()
    async with async_session_factory() as session:
        stmt = (
            select(ReportJob)
            .where(
                ReportJob.user_id == user_id,
                ReportJob.stock_code == code,
                ReportJob.status == "succeeded",
                ReportJob.as_of == today,
            )
            .order_by(desc(ReportJob.id))
            .limit(1)
        )
        job = (await session.execute(stmt)).scalars().first()
        return job.to_dict() if job else None


# ---------------------------------------------------------------------------
# 任务执行
# ---------------------------------------------------------------------------

def _execute_job(job_id: int, code: str, name: str, style: str, reuse: bool) -> None:
    """后台线程：采集 → 渲染 → 更新状态。异常快速暴露到 error_message。"""

    def _on_stage(stage: str, progress: int, detail: str) -> None:
        status = "collecting" if progress < 90 else "rendering"
        coro = _update_job(job_id, status=status, stage=detail, progress=progress)
        try:
            _run_async(coro)
        except Exception as exc:
            logger.warning("报告任务 %s 进度写库失败（忽略）: %s", job_id, exc)

    try:
        _run_async(_update_job(job_id, status="collecting", stage="开始采集", progress=2))
        snapshot = report_service.collect_snapshot(
            code, name=name, style=style, reuse=reuse, progress_cb=_on_stage
        )
        summary = report_service.block_summary(snapshot)
        if not summary["ok"] and not summary["reused"]:
            # 全部章节失败才算任务失败；个别章节失败在报告中以「缺失」标注
            raise RuntimeError(f"所有章节采集失败: {summary['failed']}")

        # 评分卡：深通道三件套可用时直接复用（快照数据喂给确定性算分）
        score_card = _build_score_card(snapshot, code)

        _run_async(_update_job(job_id, status="rendering", stage="渲染报告", progress=92))
        rendered = report_renderer.render_report_html(snapshot, score_card=score_card)

        _run_async(
            _update_job(
                job_id,
                status="succeeded",
                stage="完成",
                progress=100,
                as_of=snapshot.get("as_of", ""),
                html_path=rendered["url_path"],
            )
        )
        _run_async(_touch_finished(job_id))
        logger.info("报告任务 %s 完成：%s", job_id, rendered["file_name"])
    except Exception as exc:
        logger.exception("报告任务 %s 失败", job_id)
        try:
            _run_async(_mark_failed(job_id, str(exc)[:500]))
        except Exception:
            logger.exception("报告任务 %s 失败状态写库也失败", job_id)
    finally:
        _pop_progress_cb(job_id)


async def _touch_finished(job_id: int) -> None:
    from sqlalchemy import update
    from sqlalchemy.sql import func

    async with async_session_factory() as session:
        await session.execute(
            update(ReportJob).where(ReportJob.id == job_id).values(finished_at=func.now())
        )
        await session.commit()


async def _mark_failed(job_id: int, message: str) -> None:
    from sqlalchemy import update
    from sqlalchemy.sql import func

    async with async_session_factory() as session:
        await session.execute(
            update(ReportJob)
            .where(ReportJob.id == job_id)
            .values(status="failed", error_message=message, finished_at=func.now())
        )
        await session.commit()


def _fetch_profile_for_score(code: str) -> dict:
    """公司概况只喂「信息完整度」维度，取不到按缺失处理，不影响其它维度。"""
    if not code:
        return {}
    try:
        from app.services import akshare_service

        return akshare_service.stock_profile(code)
    except Exception as exc:
        logger.warning("评分卡公司概况缺失（%s）: %s", code, exc)
        return {}


def _build_score_card(snapshot: dict, code: str = "") -> dict | None:
    """用快照数据跑确定性评分卡（deep_research.scoring），失败返回 None。"""
    try:
        from agents.langchain_runtime.deep_research import compute_score_card

        blocks = snapshot.get("blocks") or {}
        financial = blocks.get("financial") or {}
        quote_block = blocks.get("quote") or {}
        indicator_block = blocks.get("indicators") or {}
        flow_block = blocks.get("fund_flow") or {}
        quote_rows = ((quote_block.get("data") or {}).get("rows") or [{}])
        signals = (indicator_block.get("data") or {}).get("signals") or []
        # 资金面优先用主力资金明细，采集失败（如限流）时由评分卡回退换手率
        fund_flow = (flow_block.get("data") or {}).get("rows") or []
        return compute_score_card(
            financial=financial.get("data") or {},
            quote=quote_rows[0] if quote_rows else {},
            signals=signals,
            profile=_fetch_profile_for_score(code),
            fund_flow=fund_flow,
        )
    except Exception as exc:
        logger.warning("评分卡计算失败（报告中省略该章节）: %s", exc)
        return None


def start_job(job_id: int, code: str, name: str, style: str, reuse: bool = True) -> None:
    """提交后台任务（立即返回，不阻塞请求）。"""
    _executor.submit(_execute_job, job_id, code, name, style, reuse)


def active_job_count() -> int:
    """粗略并发计数（进程内）。"""
    return len(_progress_cbs)
