"""
数据质量检查服务。

MVP 以规则校验为主，不阻断业务响应，只附加 quality 字段供前端和 Agent 判断可信度。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _blank(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip() or value.strip() in {"--", "-", "—", "暂无", "null", "None"}
    if isinstance(value, (list, tuple, dict, set)):
        return len(value) == 0
    return False


def _score_level(score: int) -> str:
    if score >= 85:
        return "high"
    if score >= 60:
        return "medium"
    return "low"


def _dedupe(items: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        text = str(item).strip()
        if not text or text in seen:
            continue
        seen.add(text)
        out.append(text)
    return out


def _tables_stats(payload: dict) -> tuple[int, int, list[str]]:
    tables = payload.get("tables") or []
    if not isinstance(tables, list):
        return 0, 0, ["tables"]

    table_count = 0
    row_count = 0
    missing: list[str] = []
    for idx, table in enumerate(tables):
        if not isinstance(table, dict):
            continue
        table_count += 1
        rows = table.get("rows") or []
        if isinstance(rows, list):
            row_count += len(rows)
        fieldnames = table.get("fieldnames") or table.get("fieldNames") or []
        if not fieldnames:
            missing.append(f"tables[{idx}].fieldnames")
    if table_count == 0:
        missing.append("tables")
    if row_count == 0:
        missing.append("tables.rows")
    return table_count, row_count, missing


def _base_result(source: str, data_type: str, identifier: str = "") -> dict:
    return {
        "source": source,
        "data_type": data_type,
        "identifier": identifier,
        "quality_score": 100,
        "quality_level": "high",
        "warnings": [],
        "missing_fields": [],
        "staleness": {"status": "unknown", "checked_at": _now_iso()},
    }


def _finalize(result: dict, penalties: list[int]) -> dict:
    score = max(0, min(100, 100 - sum(penalties)))
    result["quality_score"] = score
    result["quality_level"] = _score_level(score)
    result["warnings"] = _dedupe(result.get("warnings") or [])
    result["missing_fields"] = _dedupe(result.get("missing_fields") or [])
    return result


def assess_financial_payload(payload: dict | None, *, data_type: str, identifier: str = "") -> dict:
    """检查 mx-data 类结构化行情/财务响应。"""
    result = _base_result("mx_data", data_type, identifier)
    penalties: list[int] = []

    if not isinstance(payload, dict):
        result["warnings"].append("响应不是对象，无法校验结构")
        result["missing_fields"].append("payload")
        penalties.append(80)
        return _finalize(result, penalties)

    if not payload.get("success"):
        result["warnings"].append(str(payload.get("error") or "数据源返回失败"))
        penalties.append(70)

    for field in ("query", "tables", "total_rows"):
        if field not in payload:
            result["missing_fields"].append(field)
            penalties.append(8)

    table_count, row_count, missing = _tables_stats(payload)
    result["missing_fields"].extend(missing)
    if table_count == 0 or row_count == 0:
        result["warnings"].append("未返回有效表格或行数据")
        penalties.append(25)

    total_rows = payload.get("total_rows")
    if isinstance(total_rows, int) and row_count and total_rows != row_count:
        result["warnings"].append("total_rows 与实际行数不一致")
        penalties.append(8)

    meta = payload.get("_mx_meta") or {}
    if isinstance(meta, dict):
        if meta.get("from_cache"):
            result["warnings"].append("当前使用缓存数据")
            penalties.append(5)
        if meta.get("quota_exhausted"):
            result["warnings"].append("妙想额度耗尽，数据来自降级缓存")
            penalties.append(12)
        result["staleness"]["status"] = "cached" if meta.get("from_cache") else "fresh"
        result["staleness"]["cache_ttl_seconds"] = meta.get("cache_ttl_seconds")

    return _finalize(result, penalties)


def assess_news_payload(payload: dict | None, *, identifier: str = "") -> dict:
    """检查资讯/舆情响应。"""
    result = _base_result("mx_search", "news", identifier)
    penalties: list[int] = []

    if not isinstance(payload, dict):
        result["warnings"].append("响应不是对象，无法校验资讯结构")
        result["missing_fields"].append("payload")
        penalties.append(80)
        return _finalize(result, penalties)

    if not payload.get("success"):
        result["warnings"].append(str(payload.get("error") or "资讯数据源返回失败"))
        penalties.append(70)

    items = payload.get("items")
    if items is None:
        collected: list[dict] = []
        for key in ("news_items", "report_items", "announce_items"):
            value = payload.get(key)
            if isinstance(value, list):
                collected.extend(item for item in value if isinstance(item, dict))
            else:
                result["missing_fields"].append(key)
        items = collected

    if not isinstance(items, list) or not items:
        result["warnings"].append("未返回有效资讯条目")
        result["missing_fields"].append("items")
        penalties.append(25)
    else:
        missing_title = sum(1 for item in items if isinstance(item, dict) and _blank(item.get("title")))
        missing_date = sum(1 for item in items if isinstance(item, dict) and _blank(item.get("date")))
        missing_content = sum(1 for item in items if isinstance(item, dict) and _blank(item.get("content")))
        missing_url = sum(1 for item in items if isinstance(item, dict) and _blank(item.get("url")))
        if missing_title:
            result["warnings"].append(f"{missing_title} 条资讯缺少标题")
            result["missing_fields"].append("items.title")
            penalties.append(8)
        if missing_date:
            result["warnings"].append(f"{missing_date} 条资讯缺少发布日期")
            result["missing_fields"].append("items.date")
            penalties.append(8)
        if missing_content:
            result["warnings"].append(f"{missing_content} 条资讯缺少摘要正文")
            result["missing_fields"].append("items.content")
            penalties.append(8)
        if missing_url:
            result["warnings"].append(f"{missing_url} 条资讯缺少原文链接")
            penalties.append(4)

    meta = payload.get("_mx_meta") or {}
    if isinstance(meta, dict):
        if meta.get("from_cache"):
            result["warnings"].append("当前使用缓存资讯")
            penalties.append(5)
        if meta.get("quota_exhausted"):
            result["warnings"].append("妙想额度耗尽，资讯来自降级缓存")
            penalties.append(12)
        result["staleness"]["status"] = "cached" if meta.get("from_cache") else "fresh"
        result["staleness"]["cache_ttl_seconds"] = meta.get("cache_ttl_seconds")

    return _finalize(result, penalties)


def assess_cache_entry(entry: dict | None, *, stock_code: str = "", data_type: str = "") -> dict:
    """检查文件缓存 wrapper。"""
    result = _base_result("stock_file_cache", data_type or "cache", stock_code)
    penalties: list[int] = []

    if not isinstance(entry, dict):
        result["warnings"].append("缓存不存在或无法读取")
        result["missing_fields"].append("cache_entry")
        penalties.append(70)
        return _finalize(result, penalties)

    for field in ("stock_code", "data_type", "cached_at", "data"):
        if _blank(entry.get(field)):
            result["missing_fields"].append(field)
            penalties.append(8)

    cached_at = entry.get("cached_at")
    if cached_at:
        result["staleness"]["source_time"] = cached_at
        try:
            age_hours = (datetime.now() - datetime.fromisoformat(str(cached_at))).total_seconds() / 3600
            result["staleness"]["age_hours"] = round(age_hours, 2)
            result["staleness"]["status"] = "fresh" if age_hours <= 24 else "stale"
            if age_hours > 24:
                result["warnings"].append("缓存已超过 24 小时")
                penalties.append(15)
        except ValueError:
            result["warnings"].append("缓存时间格式无法解析")
            penalties.append(8)

    data = entry.get("data")
    if isinstance(data, dict) and not data.get("success", True):
        result["warnings"].append(str(data.get("error") or "缓存内数据标记为失败"))
        penalties.append(30)

    return _finalize(result, penalties)


def attach_financial_quality(payload: dict, *, data_type: str, identifier: str = "") -> dict:
    if isinstance(payload, dict):
        payload = dict(payload)
        payload["quality"] = assess_financial_payload(payload, data_type=data_type, identifier=identifier)
    return payload


def attach_news_quality(payload: dict, *, identifier: str = "") -> dict:
    if isinstance(payload, dict):
        payload = dict(payload)
        payload["quality"] = assess_news_payload(payload, identifier=identifier)
    return payload


def get_stock_quality_snapshot(stock_code: str) -> dict:
    """汇总某只股票当前文件缓存的质量快照。"""
    from app.services.stock_file_cache import get_stock_file_cache

    code = (stock_code or "").strip().upper()
    fc = get_stock_file_cache()
    data_types = fc.get_stock_data_types(code)
    checks = []
    for dtype in data_types:
        entry = fc.get(code, dtype, max_age_hours=24 * 365)
        checks.append(assess_cache_entry(entry, stock_code=code, data_type=dtype))

    if not checks:
        return {
            "stock_code": code,
            "overall_score": 0,
            "overall_level": "low",
            "warnings": ["未找到该股票的文件缓存"],
            "checks": [],
        }

    overall = round(sum(item["quality_score"] for item in checks) / len(checks))
    warnings: list[str] = []
    for item in checks:
        warnings.extend(item.get("warnings") or [])
    return {
        "stock_code": code,
        "overall_score": overall,
        "overall_level": _score_level(overall),
        "warnings": _dedupe(warnings),
        "checks": checks,
    }
