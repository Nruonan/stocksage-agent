"""
数据质量检查服务。

MVP 以规则校验为主，不阻断业务响应，只附加 quality 字段供前端和 Agent 判断可信度。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any


_UNUSABLE_ISSUES = {
    "DATA_SOURCE_FAILED",
    "EMPTY_TABLES",
    "CACHE_MISSING",
    "NEWS_ITEMS_EMPTY",
}
_DEGRADED_ISSUES = {
    "CACHE_USED",
    "CACHE_STALE",
    "QUOTA_EXHAUSTED_FALLBACK",
    "MISSING_REQUIRED_FIELD",
    "NEWS_MISSING_DATE",
    "NEWS_MISSING_TITLE",
    "NEWS_MISSING_CONTENT",
    "NEWS_MISSING_URL",
    "TOTAL_ROWS_MISMATCH",
}
_STATUS_RANK = {"usable": 0, "degraded": 1, "unusable": 2}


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


def _status_level(issue_codes: list[str], score: int) -> str:
    issues = set(issue_codes)
    if score < 60 or issues & _UNUSABLE_ISSUES:
        return "unusable"
    if score < 85 or issues & _DEGRADED_ISSUES:
        return "degraded"
    return "usable"


def _action_for(status: str, issue_codes: list[str]) -> str:
    if status == "unusable":
        return "block"
    if "QUOTA_EXHAUSTED_FALLBACK" in issue_codes:
        return "fallback"
    if status == "degraded":
        return "warn"
    return "use"


def _severity_for(status: str, score: int, issue_codes: list[str]) -> str:
    if status == "unusable":
        return "high"
    if "QUOTA_EXHAUSTED_FALLBACK" in issue_codes or score < 85:
        return "medium"
    if status == "degraded":
        return "low"
    return "none"


def _add_issue(result: dict, issue_code: str) -> None:
    result.setdefault("issue_codes", []).append(issue_code)


def _worst_status(items: list[dict]) -> str:
    worst = "usable"
    for item in items:
        status = str(item.get("status") or "usable")
        if _STATUS_RANK.get(status, 0) > _STATUS_RANK.get(worst, 0):
            worst = status
    return worst


def _latest_checked_at(items: list[dict]) -> str | None:
    values: list[str] = []
    for item in items:
        created_at = item.get("created_at")
        if created_at:
            values.append(str(created_at))
            continue
        staleness = item.get("staleness") or {}
        if isinstance(staleness, dict) and staleness.get("checked_at"):
            values.append(str(staleness["checked_at"]))
    return max(values) if values else None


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


def _payload_source(payload: dict | None, default: str) -> str:
    """从响应 _mx_meta 读取实际数据源（akshare:spot / mx_data 等）。"""
    if isinstance(payload, dict):
        meta = payload.get("_mx_meta")
        if isinstance(meta, dict):
            source = str(meta.get("source") or meta.get("channel") or "").strip()
            if source:
                return source
    return default


def _base_result(source: str, data_type: str, identifier: str = "") -> dict:
    return {
        "source": source,
        "data_type": data_type,
        "identifier": identifier,
        "quality_score": 100,
        "quality_level": "high",
        "status": "usable",
        "action": "use",
        "severity": "none",
        "issue_codes": [],
        "warnings": [],
        "missing_fields": [],
        "staleness": {"status": "unknown", "checked_at": _now_iso()},
    }


def _finalize(result: dict, penalties: list[int]) -> dict:
    score = max(0, min(100, 100 - sum(penalties)))
    issue_codes = _dedupe(result.get("issue_codes") or [])
    status = _status_level(issue_codes, score)
    result["quality_score"] = score
    result["quality_level"] = _score_level(score)
    result["status"] = status
    result["action"] = _action_for(status, issue_codes)
    result["severity"] = _severity_for(status, score, issue_codes)
    result["issue_codes"] = issue_codes
    result["warnings"] = _dedupe(result.get("warnings") or [])
    result["missing_fields"] = _dedupe(result.get("missing_fields") or [])
    return result


def assess_financial_payload(payload: dict | None, *, data_type: str, identifier: str = "") -> dict:
    """检查 mx-data 类结构化行情/财务响应。"""
    result = _base_result(_payload_source(payload, "mx_data"), data_type, identifier)
    penalties: list[int] = []

    if not isinstance(payload, dict):
        result["warnings"].append("响应不是对象，无法校验结构")
        result["missing_fields"].append("payload")
        _add_issue(result, "DATA_SOURCE_FAILED")
        penalties.append(80)
        return _finalize(result, penalties)

    if not payload.get("success"):
        result["warnings"].append(str(payload.get("error") or "数据源返回失败"))
        _add_issue(result, "DATA_SOURCE_FAILED")
        penalties.append(70)

    for field in ("query", "tables", "total_rows"):
        if field not in payload:
            result["missing_fields"].append(field)
            _add_issue(result, "MISSING_REQUIRED_FIELD")
            penalties.append(8)

    table_count, row_count, missing = _tables_stats(payload)
    result["missing_fields"].extend(missing)
    if missing:
        _add_issue(result, "MISSING_REQUIRED_FIELD")
    if table_count == 0 or row_count == 0:
        result["warnings"].append("未返回有效表格或行数据")
        _add_issue(result, "EMPTY_TABLES")
        penalties.append(25)

    total_rows = payload.get("total_rows")
    if isinstance(total_rows, int) and row_count and total_rows != row_count:
        result["warnings"].append("total_rows 与实际行数不一致")
        _add_issue(result, "TOTAL_ROWS_MISMATCH")
        penalties.append(8)

    meta = payload.get("_mx_meta") or {}
    if isinstance(meta, dict):
        if meta.get("from_cache"):
            result["warnings"].append("当前使用缓存数据")
            _add_issue(result, "CACHE_USED")
            penalties.append(5)
        if meta.get("quota_exhausted"):
            result["warnings"].append("妙想额度耗尽，数据来自降级缓存")
            _add_issue(result, "QUOTA_EXHAUSTED_FALLBACK")
            penalties.append(12)
        stale_seconds = meta.get("stale_seconds")
        if isinstance(stale_seconds, (int, float)) and float(stale_seconds) > 0:
            result["warnings"].append(f"数据来自过期快照（约 {float(stale_seconds):.0f} 秒前）")
            _add_issue(result, "CACHE_STALE")
            penalties.append(15)
            result["staleness"]["status"] = "stale"
            result["staleness"]["age_seconds"] = float(stale_seconds)
        else:
            result["staleness"]["status"] = "cached" if meta.get("from_cache") else "fresh"
        result["staleness"]["cache_ttl_seconds"] = meta.get("cache_ttl_seconds")

    return _finalize(result, penalties)


def assess_news_payload(payload: dict | None, *, identifier: str = "", data_type: str = "news") -> dict:
    """检查资讯/舆情响应。"""
    result = _base_result(_payload_source(payload, "mx_search"), data_type, identifier)
    penalties: list[int] = []

    if not isinstance(payload, dict):
        result["warnings"].append("响应不是对象，无法校验资讯结构")
        result["missing_fields"].append("payload")
        _add_issue(result, "DATA_SOURCE_FAILED")
        penalties.append(80)
        return _finalize(result, penalties)

    if not payload.get("success"):
        result["warnings"].append(str(payload.get("error") or "资讯数据源返回失败"))
        _add_issue(result, "DATA_SOURCE_FAILED")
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
                _add_issue(result, "MISSING_REQUIRED_FIELD")
        items = collected

    if not isinstance(items, list) or not items:
        result["warnings"].append("未返回有效资讯条目")
        result["missing_fields"].append("items")
        _add_issue(result, "NEWS_ITEMS_EMPTY")
        penalties.append(25)
    else:
        missing_title = sum(1 for item in items if isinstance(item, dict) and _blank(item.get("title")))
        missing_date = sum(1 for item in items if isinstance(item, dict) and _blank(item.get("date")))
        missing_content = sum(1 for item in items if isinstance(item, dict) and _blank(item.get("content")))
        missing_url = sum(1 for item in items if isinstance(item, dict) and _blank(item.get("url")))
        if missing_title:
            result["warnings"].append(f"{missing_title} 条资讯缺少标题")
            result["missing_fields"].append("items.title")
            _add_issue(result, "NEWS_MISSING_TITLE")
            penalties.append(8)
        if missing_date:
            result["warnings"].append(f"{missing_date} 条资讯缺少发布日期")
            result["missing_fields"].append("items.date")
            _add_issue(result, "NEWS_MISSING_DATE")
            penalties.append(8)
        if missing_content:
            result["warnings"].append(f"{missing_content} 条资讯缺少摘要正文")
            result["missing_fields"].append("items.content")
            _add_issue(result, "NEWS_MISSING_CONTENT")
            penalties.append(8)
        if missing_url:
            result["warnings"].append(f"{missing_url} 条资讯缺少原文链接")
            _add_issue(result, "NEWS_MISSING_URL")
            penalties.append(4)

    meta = payload.get("_mx_meta") or {}
    if isinstance(meta, dict):
        if meta.get("from_cache"):
            result["warnings"].append("当前使用缓存资讯")
            _add_issue(result, "CACHE_USED")
            penalties.append(5)
        if meta.get("quota_exhausted"):
            result["warnings"].append("妙想额度耗尽，资讯来自降级缓存")
            _add_issue(result, "QUOTA_EXHAUSTED_FALLBACK")
            penalties.append(12)
        stale_seconds = meta.get("stale_seconds")
        if isinstance(stale_seconds, (int, float)) and float(stale_seconds) > 0:
            result["warnings"].append(f"资讯来自过期快照（约 {float(stale_seconds):.0f} 秒前）")
            _add_issue(result, "CACHE_STALE")
            penalties.append(15)
            result["staleness"]["status"] = "stale"
            result["staleness"]["age_seconds"] = float(stale_seconds)
        else:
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
        _add_issue(result, "CACHE_MISSING")
        penalties.append(70)
        return _finalize(result, penalties)

    for field in ("stock_code", "data_type", "cached_at", "data"):
        if _blank(entry.get(field)):
            result["missing_fields"].append(field)
            _add_issue(result, "MISSING_REQUIRED_FIELD")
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
                _add_issue(result, "CACHE_STALE")
                penalties.append(15)
        except ValueError:
            result["warnings"].append("缓存时间格式无法解析")
            _add_issue(result, "CACHE_STALE")
            penalties.append(8)

    data = entry.get("data")
    if isinstance(data, dict) and not data.get("success", True):
        result["warnings"].append(str(data.get("error") or "缓存内数据标记为失败"))
        _add_issue(result, "DATA_SOURCE_FAILED")
        penalties.append(30)

    return _finalize(result, penalties)


def _safe_record_quality(payload: dict, quality: dict, *, stock_code: str = "") -> None:
    try:
        from app.services.quality_record_service import record_quality_check_safe

        record_quality_check_safe(
            quality,
            stock_code=stock_code or str(quality.get("identifier") or ""),
            payload_meta=payload.get("_mx_meta") if isinstance(payload, dict) else None,
        )
    except Exception:
        return


def attach_financial_quality(
    payload: dict,
    *,
    data_type: str,
    identifier: str = "",
    record: bool = True,
) -> dict:
    if isinstance(payload, dict):
        payload = dict(payload)
        payload["quality"] = assess_financial_payload(payload, data_type=data_type, identifier=identifier)
        if record:
            _safe_record_quality(payload, payload["quality"], stock_code=identifier)
    return payload


def attach_news_quality(
    payload: dict,
    *,
    identifier: str = "",
    data_type: str = "news",
    record: bool = True,
) -> dict:
    if isinstance(payload, dict):
        payload = dict(payload)
        payload["quality"] = assess_news_payload(payload, identifier=identifier, data_type=data_type)
        if record:
            _safe_record_quality(payload, payload["quality"], stock_code=identifier)
    return payload


def get_stock_quality_snapshot(stock_code: str, *, include_recent_records: bool = True) -> dict:
    """汇总某只股票当前文件缓存的质量快照。"""
    from app.services.stock_file_cache import get_stock_file_cache

    code = (stock_code or "").strip().upper()
    fc = get_stock_file_cache()
    data_types = fc.get_stock_data_types(code)
    checks = []
    for dtype in data_types:
        entry = fc.get(code, dtype, max_age_hours=24 * 365)
        checks.append(assess_cache_entry(entry, stock_code=code, data_type=dtype))

    recent_records: list[dict] = []
    if include_recent_records:
        try:
            from app.services.quality_record_service import list_recent_quality_records

            recent_records = list_recent_quality_records(stock_code=code, limit=20).get("items", [])
        except Exception:
            recent_records = []

    if not checks:
        missing = assess_cache_entry(None, stock_code=code, data_type="cache")
        return {
            "stock_code": code,
            "overall_score": missing["quality_score"],
            "overall_level": "low",
            "warnings": ["未找到该股票的文件缓存"],
            "worst_status": missing["status"],
            "checks": [missing],
            "recent_records": recent_records,
            "latest_checked_at": _latest_checked_at([missing] + recent_records),
        }

    overall = round(sum(item["quality_score"] for item in checks) / len(checks))
    warnings: list[str] = []
    for item in [*checks, *recent_records]:
        warnings.extend(item.get("warnings") or [])
    combined = [*checks, *recent_records]
    return {
        "stock_code": code,
        "overall_score": overall,
        "overall_level": _score_level(overall),
        "warnings": _dedupe(warnings),
        "worst_status": _worst_status(combined),
        "checks": checks,
        "recent_records": recent_records,
        "latest_checked_at": _latest_checked_at(combined),
    }
