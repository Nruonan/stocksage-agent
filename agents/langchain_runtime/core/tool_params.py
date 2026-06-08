"""Tool input validation and compatibility normalization."""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, Field


class ToolInputValidationResult(BaseModel):
    input: str = ""
    error: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)


def validate_tool_input(tool: str, raw_input: str) -> ToolInputValidationResult:
    text = (raw_input or "").strip()
    if tool in {"tavily_search", "mx_search"}:
        if not text:
            return _invalid("搜索内容不能为空")
        return ToolInputValidationResult(input=text, metadata={"validated_params": {"query": text}})

    if tool == "structured_market_data":
        return _validate_structured_market_data(text)

    return ToolInputValidationResult(input=raw_input or "", metadata={})


def _validate_structured_market_data(text: str) -> ToolInputValidationResult:
    params = _parse_query_params(text)
    stock_code = _extract_stock_code(text)
    target_type = params.get("target_type") or ("single_stock" if stock_code else "")
    target = params.get("target") or stock_code or text
    question = params.get("question") or ("" if params else text)
    fields = _split_csv(params.get("fields", ""))

    if not target_type:
        return _invalid("结构化行情数据查询需要 target_type。")
    if target_type not in {"single_stock", "sector", "industry", "index", "fund", "market"}:
        return _invalid(f"结构化行情数据查询不支持 target_type={target_type}。")
    if not target:
        return _invalid("结构化行情数据查询需要 target。")
    if target_type == "single_stock" and not _is_stock_code(target):
        return _invalid("结构化个股数据查询需要 6 位 A 股股票代码。")

    normalized = f"target_type={target_type}; target={target}"
    if question:
        normalized = f"{normalized}; question={question}"
    if fields:
        normalized = f"{normalized}; fields={','.join(fields)}"

    return ToolInputValidationResult(
        input=normalized,
        metadata={
            "validated_params": {
                "target_type": target_type,
                "target": target,
                "question": question,
                "fields": fields,
            }
        },
    )


def _parse_query_params(query: str) -> dict[str, str]:
    params: dict[str, str] = {}
    for part in (query or "").split(";"):
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        key = key.strip()
        value = value.strip()
        if key and value:
            params[key] = value
    return params


def _extract_stock_code(query: str) -> str:
    match = re.search(r"(?<!\d)([0-9]{6})(?!\d)", query or "")
    return match.group(1) if match else ""


def _is_stock_code(value: str) -> bool:
    return bool(re.fullmatch(r"[0-9]{6}", value or ""))


def _split_csv(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


def _invalid(message: str) -> ToolInputValidationResult:
    return ToolInputValidationResult(error=message, metadata={"validation_error": message})
