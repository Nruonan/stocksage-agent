"""LangChain Buffett-style reflection agent."""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from typing import Iterator

from .agent_runner import run_agent_text, stream_agent_events


BUFFETT_PROMPT = """你是一位深谙巴菲特价值投资理念的资深投资顾问。

请按能力圈、护城河、管理层、财务健康、估值安全边际、长期前景和风险因素进行分析。
保持客观，避免过度乐观；文末必须标注“以上分析仅供参考，不构成投资建议。投资有风险，入市需谨慎。”
"""


REFLECT_PROMPT = """你是投资委员会审查员。请审查以下报告是否存在数据误读、逻辑跳跃、风险遗漏或结论过度确定。
如果无需改进，回复“无需改进”；否则给出简短改进建议。
"""


def evaluate_buffett_stream(stock_code: str, stock_name: str = "") -> Iterator[dict]:
    yield {"type": "meta", "stock_code": stock_code, "stock_name": stock_name}
    yield {"type": "status", "content": "正在获取分析数据..."}
    try:
        data_context = _collect_stock_data(stock_code)
    except Exception as exc:
        yield {"type": "error", "code": "agent_error", "content": f"数据获取失败: {exc}", "message": f"数据获取失败: {exc}"}
        return

    yield {"type": "status", "content": "数据获取完成，开始巴菲特式评估分析..."}
    task = f"股票：{stock_name}({stock_code})\n\n分析数据：\n{data_context}\n\n请生成完整的巴菲特式价值投资分析报告。"

    max_reflections = _max_reflections_from_env()
    if max_reflections <= 0:
        try:
            failed = False
            for event in stream_agent_events(
                system_prompt=BUFFETT_PROMPT,
                task=task,
                tools=[],
                temperature=0.4,
                max_tokens=6144,
                operation="buffett.stream",
            ):
                failed = failed or event.get("type") == "error"
                yield event
            if not failed:
                yield {"type": "done"}
        except Exception as exc:
            yield {"type": "error", "code": "agent_error", "content": f"分析过程出错: {exc}", "message": f"分析过程出错: {exc}"}
        return

    try:
        report = run_agent_text(
            system_prompt=BUFFETT_PROMPT,
            task=task,
            tools=[],
            temperature=0.4,
            max_tokens=6144,
            operation="buffett.invoke",
        )
        for idx in range(max_reflections):
            yield {"type": "status", "content": f"正在进行第 {idx + 1} 轮反思审查..."}
            feedback = run_agent_text(
                system_prompt=REFLECT_PROMPT,
                task=f"原始任务：\n{task}\n\n当前报告：\n{report}",
                tools=[],
                temperature=0.2,
                max_tokens=2048,
                operation="buffett.reflect",
            )
            if "无需改进" in feedback:
                break
            report = run_agent_text(
                system_prompt=BUFFETT_PROMPT,
                task=f"请根据审查意见改进报告。\n\n原始任务：\n{task}\n\n上一版报告：\n{report}\n\n审查意见：\n{feedback}",
                tools=[],
                temperature=0.3,
                max_tokens=6144,
                operation="buffett.rewrite",
            )
        yield {"type": "delta", "content": report, "text": report}
        yield {"type": "done"}
    except Exception as exc:
        yield {"type": "error", "code": "agent_error", "content": f"分析过程出错: {exc}", "message": f"分析过程出错: {exc}"}


def _collect_stock_data(stock_code: str) -> str:
    try:
        from app.services import market_service, news_service
    except Exception as exc:
        return f"## 数据收集错误\n{exc}"

    getters = (
        ("行情数据", lambda: market_service.get_stock_quote(stock_code)),
        ("财务数据", lambda: market_service.get_stock_financial(stock_code)),
        ("公司概况", lambda: market_service.get_stock_profile(stock_code)),
        ("舆情数据", lambda: news_service.analyze_sentiment(stock_code)),
    )

    def run(getter) -> str:
        try:
            return str(getter())[:4000]
        except Exception as exc:
            return f"获取失败: {exc}"

    # 四个数据源互相独立，并发拉取可把首等待时间压到最慢一路
    with ThreadPoolExecutor(max_workers=len(getters)) as pool:
        values = list(pool.map(run, [getter for _title, getter in getters]))
    parts = [
        f"## {title}\n{value}"
        for (title, _getter), value in zip(getters, values)
    ]
    return "\n\n".join(parts) if parts else "暂无可用数据"


def _max_reflections_from_env() -> int:
    try:
        return min(5, max(0, int((os.getenv("BUFFETT_MAX_REFLECTIONS") or "0").strip())))
    except ValueError:
        return 0
