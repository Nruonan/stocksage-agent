"""LangChain data analysis agent."""

from __future__ import annotations

from typing import Iterator, Optional

from agents.text_truncation import truncate_at_natural_boundary

from .agent_runner import run_agent_text, stream_agent_events
from .tools.mx_data import mx_data_tool


DATA_ANALYSIS_PROMPT = """你是一位专业的A股数据分析师，精通基本面分析和技术面分析。

职责：
1. 查询目标股票的实时行情、核心财务、估值和公司概况。
2. 所有结论尽量基于工具返回的数据，不编造数据。
3. 输出行情快照、财务健康度、估值观察、亮点与风险。
4. 文末必须标注“以上分析仅供参考，不构成投资建议”。
"""


def build_data_task(stock_code: str, stock_name: str = "", cap_hint: Optional[int] = None) -> str:
    stock_label = f"{stock_name}({stock_code})" if stock_name else stock_code
    task = f"""请查询股票 {stock_label} 的以下数据并进行综合分析：
1. 实时行情（价格、涨跌幅、成交量、换手率等）
2. 核心财务指标（ROE、净利润、营收增长率、毛利率等）
3. 估值水平（市盈率、市净率、股息率等）
4. 公司基本概况

请给出专业的数据分析报告。"""
    quality_context = _quality_context(stock_code)
    if quality_context:
        task += f"\n\n{quality_context}"
    if cap_hint:
        task += f"\n\n硬性要求：最终答案不超过约 {cap_hint} 个汉字，简洁分条。"
    return task


def run_data_analysis(stock_code: str, stock_name: str = "", max_answer_chars: Optional[int] = None) -> str:
    try:
        text = run_agent_text(
            system_prompt=DATA_ANALYSIS_PROMPT,
            task=build_data_task(stock_code, stock_name, max_answer_chars),
            tools=[mx_data_tool],
            temperature=0.2,
            max_tokens=12800,
            operation="data.invoke",
        )
        return _cap(text, max_answer_chars)
    except Exception as exc:
        return f"[数据分析失败: {exc}]"


def analyze_data_stream(stock_code: str, stock_name: str = "") -> Iterator[dict]:
    stock_label = f"{stock_name}({stock_code})" if stock_name else stock_code
    yield {"type": "meta", "stock_code": stock_code, "stock_name": stock_name}
    yield {"type": "status", "content": f"正在查询 {stock_label} 的行情和财务数据..."}
    try:
        failed = False
        for event in stream_agent_events(
            system_prompt=DATA_ANALYSIS_PROMPT,
            task=build_data_task(stock_code, stock_name),
            tools=[mx_data_tool],
            temperature=0.2,
            max_tokens=12800,
            operation="data.stream",
        ):
            failed = failed or event.get("type") == "error"
            yield event
        if not failed:
            yield {"type": "done"}
    except Exception as exc:
        yield {"type": "error", "code": "agent_error", "content": f"数据分析出错: {exc}", "message": f"数据分析出错: {exc}"}


def _cap(text: str, max_chars: Optional[int]) -> str:
    if not max_chars or max_chars <= 0 or len(text or "") <= max_chars:
        return text or ""
    return truncate_at_natural_boundary(text, max_chars, "\n\n…（已达字数上限）")


def _quality_context(stock_code: str) -> str:
    try:
        from app.services.quality_record_service import build_quality_prompt_context

        return build_quality_prompt_context(stock_code)
    except Exception:
        return ""
