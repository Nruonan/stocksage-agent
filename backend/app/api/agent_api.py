"""
Agent分析流式 API — 舆情分析、数据分析流式接口

实现方案路径别名见 sentiment.py、data_analysis.py（/sentiment/analyze/stream 等）。
"""

import json
import logging

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.dependencies.auth import current_user_id, get_current_user
from app.models.user import User
from app.services import history_service, quality_record_service, record_service

router = APIRouter(prefix="/agent", tags=["Agent分析"])
logger = logging.getLogger(__name__)


class AnalysisRequest(BaseModel):
    stock_code: str = Field(..., description="股票代码", min_length=6, max_length=6)
    stock_name: str = Field("", description="股票名称")


def _save_to_history(analysis_type, content, stock_code, stock_name, title, user_id="default"):
    """保存分析历史，并把失败写入日志。"""
    try:
        kwargs = {
            "analysis_type": analysis_type,
            "content": content,
            "stock_code": stock_code,
            "stock_name": stock_name,
            "title": title,
        }
        if user_id != "default":
            kwargs["user_id"] = user_id
        result = history_service.run_async_history_call(
            history_service.save_analysis(**kwargs)
        )
        if not result.get("success"):
            logger.warning("保存分析历史失败: type=%s stock=%s error=%s", analysis_type, stock_code, result.get("error"))
    except Exception as exc:
        logger.warning("保存分析历史失败: type=%s stock=%s error=%s", analysis_type, stock_code, exc)


def _delta_text(ev: dict) -> str:
    return (ev.get("content") or ev.get("text") or "") if isinstance(ev, dict) else ""


def _start_analysis_run(analysis_type: str, stock_code: str, stock_name: str, title: str, user_id: str) -> int | None:
    try:
        result = history_service.run_async_history_call(
            record_service.create_analysis_run(
                analysis_type=analysis_type,
                user_id=user_id,
                stock_code=stock_code or None,
                stock_name=stock_name or None,
                title=title,
                request_payload={"stock_code": stock_code, "stock_name": stock_name},
            )
        )
        if result.get("success"):
            return result["run"]["id"]
        logger.warning("创建分析任务失败: type=%s stock=%s error=%s", analysis_type, stock_code, result.get("error"))
    except Exception as exc:
        logger.warning("创建分析任务失败: type=%s stock=%s error=%s", analysis_type, stock_code, exc)
    return None


def _save_analysis_event(run_id: int | None, event_index: int, event: dict) -> None:
    if run_id is None:
        return
    if not record_service.should_persist_analysis_event(event):
        return
    try:
        result = history_service.run_async_history_call(
            record_service.save_analysis_event(run_id=run_id, event_index=event_index, event=event)
        )
        if not result.get("success"):
            logger.warning("保存分析事件失败: run=%s index=%s error=%s", run_id, event_index, result.get("error"))
    except Exception as exc:
        logger.warning("保存分析事件失败: run=%s index=%s error=%s", run_id, event_index, exc)


def _save_analysis_artifact(run_id: int | None, title: str, content: str) -> None:
    if run_id is None or not content:
        return
    try:
        result = history_service.run_async_history_call(
            record_service.save_analysis_artifact(run_id=run_id, title=title, content=content)
        )
        if not result.get("success"):
            logger.warning("保存分析产物失败: run=%s error=%s", run_id, result.get("error"))
    except Exception as exc:
        logger.warning("保存分析产物失败: run=%s error=%s", run_id, exc)


def _quality_context_event(stock_code: str) -> dict | None:
    context = quality_record_service.build_quality_prompt_context(stock_code)
    if not context:
        return None
    return {
        "type": "status",
        "stage": "quality_context",
        "content": context,
    }


def _finish_analysis_run(run_id: int | None, status: str, error_message: str | None = None) -> None:
    if run_id is None:
        return
    try:
        result = history_service.run_async_history_call(
            record_service.finish_analysis_run(run_id=run_id, status=status, error_message=error_message)
        )
        if not result.get("success"):
            logger.warning("更新分析任务失败: run=%s status=%s error=%s", run_id, status, result.get("error"))
    except Exception as exc:
        logger.warning("更新分析任务失败: run=%s status=%s error=%s", run_id, status, exc)


def iter_sentiment_analysis_ndjson(stock_code: str, stock_name: str, user_id: str = "default"):
    """生成舆情分析 NDJSON 行（字符串迭代器，含尾部换行）。"""
    collected_content = []
    title = f"{stock_name or stock_code} 舆情分析"
    run_id = _start_analysis_run("sentiment", stock_code, stock_name, title, user_id)
    event_index = 0
    if run_id is not None:
        meta_event = {"type": "meta", "run_id": run_id, "analysis_type": "sentiment", "stock_code": stock_code, "stock_name": stock_name}
        _save_analysis_event(run_id, event_index, meta_event)
        event_index += 1
        yield json.dumps(meta_event, ensure_ascii=False) + "\n"
    quality_event = _quality_context_event(stock_code)
    if quality_event is not None:
        _save_analysis_event(run_id, event_index, quality_event)
        event_index += 1
        yield json.dumps(quality_event, ensure_ascii=False) + "\n"
    try:
        from agents.agent_system import get_agent_system

        asys = get_agent_system()
        for event in asys.analyze_sentiment_stream(stock_code, stock_name):
            if event.get("type") == "delta":
                collected_content.append(_delta_text(event))
            _save_analysis_event(run_id, event_index, event)
            event_index += 1
            yield json.dumps(event, ensure_ascii=False) + "\n"

        full_content = "".join(collected_content)
        if full_content:
            _save_analysis_artifact(run_id, title, full_content)
            _save_to_history(
                "sentiment",
                full_content,
                stock_code,
                stock_name,
                title,
                user_id,
            )
        _finish_analysis_run(run_id, "succeeded")
        done_event = {"type": "done"}
        yield json.dumps(done_event, ensure_ascii=False) + "\n"
    except Exception as e:
        error_event = {"type": "error", "content": f"舆情分析服务错误: {e}"}
        _save_analysis_event(run_id, event_index, error_event)
        _finish_analysis_run(run_id, "failed", str(e))
        yield json.dumps(error_event, ensure_ascii=False) + "\n"


def iter_data_analysis_ndjson(stock_code: str, stock_name: str, user_id: str = "default"):
    """生成数据分析 NDJSON 行。"""
    collected_content = []
    title = f"{stock_name or stock_code} 数据分析"
    run_id = _start_analysis_run("data_analysis", stock_code, stock_name, title, user_id)
    event_index = 0
    if run_id is not None:
        meta_event = {"type": "meta", "run_id": run_id, "analysis_type": "data_analysis", "stock_code": stock_code, "stock_name": stock_name}
        _save_analysis_event(run_id, event_index, meta_event)
        event_index += 1
        yield json.dumps(meta_event, ensure_ascii=False) + "\n"
    quality_event = _quality_context_event(stock_code)
    if quality_event is not None:
        _save_analysis_event(run_id, event_index, quality_event)
        event_index += 1
        yield json.dumps(quality_event, ensure_ascii=False) + "\n"
    try:
        from agents.agent_system import get_agent_system

        asys = get_agent_system()
        for event in asys.analyze_data_stream(stock_code, stock_name):
            if event.get("type") == "delta":
                collected_content.append(_delta_text(event))
            _save_analysis_event(run_id, event_index, event)
            event_index += 1
            yield json.dumps(event, ensure_ascii=False) + "\n"

        full_content = "".join(collected_content)
        if full_content:
            _save_analysis_artifact(run_id, title, full_content)
            _save_to_history(
                "data_analysis",
                full_content,
                stock_code,
                stock_name,
                title,
                user_id,
            )
        _finish_analysis_run(run_id, "succeeded")
        done_event = {"type": "done"}
        yield json.dumps(done_event, ensure_ascii=False) + "\n"
    except Exception as e:
        error_event = {"type": "error", "content": f"数据分析服务错误: {e}"}
        _save_analysis_event(run_id, event_index, error_event)
        _finish_analysis_run(run_id, "failed", str(e))
        yield json.dumps(error_event, ensure_ascii=False) + "\n"


@router.post("/sentiment/stream")
async def sentiment_stream(body: AnalysisRequest, current_user: User = Depends(get_current_user)):
    """AI舆情分析流式接口（兼容路径）"""
    return StreamingResponse(
        iter_sentiment_analysis_ndjson(
            body.stock_code,
            body.stock_name,
            user_id=current_user_id(current_user),
        ),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/data-analysis/stream")
async def data_analysis_stream(body: AnalysisRequest, current_user: User = Depends(get_current_user)):
    """AI数据分析流式接口（兼容路径）"""
    return StreamingResponse(
        iter_data_analysis_ndjson(
            body.stock_code,
            body.stock_name,
            user_id=current_user_id(current_user),
        ),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
