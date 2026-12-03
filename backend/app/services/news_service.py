"""
智能股票分析助手 — 资讯搜索服务层

封装金融资讯搜索、个股舆情分析的数据查询逻辑。
 含 mx-search 计时缓存与兜底通道不可用时的缓存降级（meta.quota_exhausted 为通用降级标记）。
"""

from __future__ import annotations

import copy
import logging
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

_PROJECT_ROOT = Path(__file__).parent.parent.parent.parent
_AGENTS_DIR = _PROJECT_ROOT / "agents"
_SKILLS_SEARCH = _PROJECT_ROOT / "skills" / "资讯搜索" / "mx-search"

for p in [_AGENTS_DIR, _SKILLS_SEARCH, str(_PROJECT_ROOT)]:
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from app.config import settings
from app.services.mx_timed_cache import get_mx_timed_cache, mx_cache_ttl_seconds
from app.services.quality_service import attach_news_quality
from app.utils.mx_fixture import try_load_raw_fixture
from app.utils.mx_quota import MX_QUOTA_HINT, is_mx_quota_exhausted, quota_exhausted_no_cache_message
from app.services import akshare_service


def _meta_block(*, from_cache: bool, quota_exhausted: bool, channel: str) -> dict:
    m = {
        "from_cache": from_cache,
        "quota_exhausted": quota_exhausted,
        "cache_ttl_seconds": int(mx_cache_ttl_seconds()),
        "channel": channel,
    }
    if quota_exhausted:
        m["hint"] = MX_QUOTA_HINT
    return m


def _attach(payload: dict, meta: dict) -> dict:
    out = copy.deepcopy(payload)
    out["_mx_meta"] = meta
    return out


def _merge_item_text_fields(item: dict) -> str:
    """合并正文/摘要等字段（妙想不同条目可能落在 content、summary 等键上）。"""
    chunks: list[str] = []
    seen: set[str] = set()
    for key in (
        "content",
        "summary",
        "abstract",
        "digest",
        "snippet",
        "description",
        "desc",
        "text",
    ):
        v = item.get(key)
        if not isinstance(v, str):
            continue
        s = v.strip()
        if not s or s in seen:
            continue
        seen.add(s)
        chunks.append(s)
    return "\n\n".join(chunks)


def _normalize_information_type(item: dict) -> tuple[str, str]:
    """将妙想条目上的类型字段统一为 (NEWS|REPORT|ANNOUNCEMENT|OTHER, 中文标签)。

    常见坑：仅写了 info_type 默认 NEWS，但 info_type_cn 因 informationType 为空变成「资讯」，
    前端饼图只认三种中文，导致大量条目不计入分布。
    """
    raw = item.get("informationType")
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        for k in ("infoType", "information_type", "info_type", "docType", "category", "dataType"):
            v = item.get(k)
            if v is not None and str(v).strip():
                raw = v
                break

    cn_by_en = {"NEWS": "新闻", "REPORT": "研报", "ANNOUNCEMENT": "公告", "OTHER": "其他"}

    if raw is None or (isinstance(raw, str) and not str(raw).strip()):
        return "NEWS", cn_by_en["NEWS"]

    if isinstance(raw, (int, float)):
        # 无公开数字枚举说明时不猜测，避免错分进「仅研报」等畸形分布
        return "OTHER", cn_by_en["OTHER"]

    s = str(raw).strip()
    u = s.upper().replace(" ", "_").replace("-", "_")

    if u in ("NEWS", "REPORT", "ANNOUNCEMENT"):
        return u, cn_by_en[u]

    # 小写 json：news / report / announcement
    low = s.lower()
    if low in ("news",):
        return "NEWS", cn_by_en["NEWS"]
    if low in ("report",):
        return "REPORT", cn_by_en["REPORT"]
    if low in ("announcement", "announce"):
        return "ANNOUNCEMENT", cn_by_en["ANNOUNCEMENT"]

    # 中文或混合文案
    if "公告" in s:
        return "ANNOUNCEMENT", cn_by_en["ANNOUNCEMENT"]
    if "研报" in s or "研究报告" in s:
        return "REPORT", cn_by_en["REPORT"]
    if "新闻" in s:
        return "NEWS", cn_by_en["NEWS"]

    if "ANNOUNCE" in u or "NOTICE" in u:
        return "ANNOUNCEMENT", cn_by_en["ANNOUNCEMENT"]
    if "REPORT" in u:
        return "REPORT", cn_by_en["REPORT"]
    if "NEWS" in u:
        return "NEWS", cn_by_en["NEWS"]

    return "OTHER", cn_by_en["OTHER"]


# 妙想 / 东方财富资讯条目可能出现的链接字段（含嵌套 dict 扫描）
_URL_KEYS_ORDERED = (
    "url",
    "link",
    "articleUrl",
    "sourceUrl",
    "detailUrl",
    "pcUrl",
    "h5Url",
    "jumpUrl",
    "artUrl",
    "newsUrl",
    "oriUrl",
    "originUrl",
    "showUrl",
    "pageUrl",
    "wapUrl",
    "pcLink",
    "h5Link",
    "article_url",
    "news_url",
    "srcUrl",
    "webUrl",
    "mobileUrl",
    "urlPc",
    "urlH5",
    "pc_url",
    "h5_url",
    "shareUrl",
    "share_link",
)

# 递归扫描时跳过明显正文/标题字段，避免误把片段当外链
_SKIP_URL_SCAN_KEYS = frozenset(
    {
        "content",
        "summary",
        "abstract",
        "digest",
        "snippet",
        "description",
        "desc",
        "text",
        "title",
        "body",
        "rawContent",
        "answer",
    }
)


def _item_original_url(item: dict, *, depth: int = 0) -> str:
    """提取可外链打开的原文地址（若有）。兼容多层嵌套与非常规字段名。"""
    if not isinstance(item, dict) or depth > 6:
        return ""

    for key in _URL_KEYS_ORDERED:
        v = item.get(key)
        if isinstance(v, str):
            s = v.strip()
            if s.lower().startswith(("http://", "https://")):
                return s

    for k, v in item.items():
        if k in _SKIP_URL_SCAN_KEYS:
            continue
        if isinstance(v, str):
            s = v.strip()
            if len(s) > 2048:
                continue
            if s.lower().startswith(("http://", "https://")):
                return s
        elif isinstance(v, dict):
            inner = _item_original_url(v, depth=depth + 1)
            if inner:
                return inner
        elif isinstance(v, list) and depth < 4:
            for el in v[:24]:
                if isinstance(el, dict):
                    inner = _item_original_url(el, depth=depth + 1)
                    if inner:
                        return inner
    return ""


def _mx_search_from_raw(query: str, raw_result: dict) -> dict:
    """将 mx-search 原始响应转为统一 payload"""
    result = {
        "success": False,
        "query": query,
        "total_count": 0,
        "items": [],
        "error": None,
    }

    status = raw_result.get("status")
    if status != 0:
        result["error"] = raw_result.get("message", f"API返回错误，状态码: {status}")
        return result

    data = raw_result.get("data", {})
    inner_data = data.get("data", {})
    search_response = inner_data.get("llmSearchResponse", {})
    items = search_response.get("data", []) or []

    parsed_items = []
    for item in items:
        if not isinstance(item, dict):
            continue
        body = _merge_item_text_fields(item)
        en_type, cn_type = _normalize_information_type(item)
        parsed_items.append({
            "title": item.get("title", "无标题"),
            "content": body,
            "date": item.get("date", ""),
            "institution": item.get("insName", ""),
            "info_type": en_type,
            "info_type_cn": cn_type,
            "rating": item.get("rating", ""),
            "entity_name": item.get("entityFullName", ""),
            "url": _item_original_url(item),
        })

    result["success"] = True
    result["total_count"] = len(parsed_items)
    result["items"] = parsed_items
    return result


def _fetch_mx_search_live(query: str) -> dict:
    """直连 mx-search；MX_REPLAY_FIXTURES 时优先读本地原始 JSON"""
    raw_fixture = try_load_raw_fixture("mx_search", query)
    if raw_fixture is not None:
        try:
            return _mx_search_from_raw(query, raw_fixture)
        except Exception as e:
            return {
                "success": False,
                "query": query,
                "total_count": 0,
                "items": [],
                "error": f"[fixture] {e}",
            }

    key_ok = bool(settings.MX_APIKEY and settings.MX_APIKEY != "your-mx-apikey-here")
    if not key_ok:
        return {
            "success": False,
            "query": query,
            "total_count": 0,
            "items": [],
            "error": "MX_APIKEY 未配置，且无匹配的本地 fixture",
        }

    try:
        import mx_search as _mx

        search_client = _mx.MXSearch(api_key=settings.MX_APIKEY)
        raw_result = search_client.search(query)
        return _mx_search_from_raw(query, raw_result)

    except Exception as e:
        return {
            "success": False,
            "query": query,
            "total_count": 0,
            "items": [],
            "error": str(e),
        }


def _search_news_mx(query: str) -> dict:
    """搜索金融资讯（同一 query 在 TTL 内走缓存；关键词/个股不同则 query 不同）"""
    result = {
        "success": False,
        "query": query,
        "total_count": 0,
        "items": [],
        "error": None,
    }

    key_missing = not settings.MX_APIKEY or settings.MX_APIKEY == "your-mx-apikey-here"
    if key_missing and not settings.MX_REPLAY_FIXTURES:
        result["error"] = "MX_APIKEY 未配置"
        return result

    cache = get_mx_timed_cache()
    ttl = mx_cache_ttl_seconds()
    key = cache.make_key("mx_search", query)

    fresh = cache.get_fresh(key, ttl)
    if fresh is not None:
        return attach_news_quality(
            _attach(fresh, _meta_block(from_cache=True, quota_exhausted=False, channel="mx_search")),
            identifier=query,
        )

    live = _fetch_mx_search_live(query)

    if live["success"]:
        cache.set(key, live)
        return attach_news_quality(
            _attach(live, _meta_block(from_cache=False, quota_exhausted=False, channel="mx_search")),
            identifier=query,
        )

    err = live.get("error") or ""
    if is_mx_quota_exhausted(err):
        stale = cache.get_stale(key)
        if stale:
            merged = copy.deepcopy(stale)
            merged["success"] = True
            merged["query"] = query
            return attach_news_quality(
                _attach(merged, _meta_block(from_cache=True, quota_exhausted=True, channel="mx_search")),
                identifier=query,
            )
        live["error"] = quota_exhausted_no_cache_message(err)
        return attach_news_quality(live, identifier=query)

    return attach_news_quality(live, identifier=query)


# =============================================================================
# akShare 资讯主路径（个股新闻 / 公告 / 研报）
# =============================================================================

logger = logging.getLogger(__name__)

_AK_FIELD_CANDIDATES = {
    "title": ("公告标题", "新闻标题", "报告名称", "标题"),
    "content": ("新闻内容", "公告内容", "报告摘要", "摘要", "内容"),
    "date": ("公告日期", "发布时间", "日期", "报告日期"),
    "institution": ("文章来源", "机构", "来源"),
    "url": ("新闻链接", "公告链接", "报告PDF链接", "网址", "链接"),
    "rating": ("东财评级", "评级"),
}

_AK_TYPE_CN = {"NEWS": "新闻", "REPORT": "研报", "ANNOUNCEMENT": "公告"}


def _ak_first(row: dict, keys: tuple) -> str:
    for key in keys:
        value = row.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def _ak_item(row: dict, info_type: str) -> dict:
    """把 akshare 新闻/公告/研报行映射成统一资讯条目结构。"""
    return {
        "title": _ak_first(row, _AK_FIELD_CANDIDATES["title"]) or "无标题",
        "content": _ak_first(row, _AK_FIELD_CANDIDATES["content"]),
        "date": _ak_first(row, _AK_FIELD_CANDIDATES["date"]),
        "institution": _ak_first(row, _AK_FIELD_CANDIDATES["institution"]),
        "info_type": info_type,
        "info_type_cn": _AK_TYPE_CN[info_type],
        "rating": _ak_first(row, _AK_FIELD_CANDIDATES["rating"]),
        "entity_name": "",
        "url": _ak_first(row, _AK_FIELD_CANDIDATES["url"]),
    }


def _ak_news_payload(query: str, items: list, source: str) -> dict:
    return {
        "success": True,
        "query": query,
        "total_count": len(items),
        "items": items,
        "error": None,
        "_mx_meta": {
            "from_cache": False,
            "quota_exhausted": False,
            "cache_ttl_seconds": int(mx_cache_ttl_seconds()),
            "channel": source,
            "source": source,
            "fetched_at": akshare_service.now_text(),
        },
    }


def _mx_key_configured() -> bool:
    return bool(settings.MX_APIKEY and settings.MX_APIKEY != "your-mx-apikey-here")


def _date_from_url(url: str) -> str:
    """从资讯链接里提取日期（财新要闻只给 url，没有日期列）。"""
    match = re.search(r"(\d{4})-(\d{2})-(\d{2})", url or "")
    return match.group(0) if match else ""


def _ak_market_item(row: dict) -> dict:
    """财新主要新闻（tag/summary/url 三列）映射成统一资讯条目。"""
    summary = str(row.get("summary") or "").strip()
    tag = str(row.get("tag") or "").strip()
    url = str(row.get("url") or "").strip()
    return {
        "title": summary[:60] if summary else (tag or "无标题"),
        "content": summary,
        "date": _date_from_url(url),
        "institution": tag or "财新",
        "info_type": "NEWS",
        "info_type_cn": "新闻",
        "rating": "",
        "entity_name": "",
        "url": url,
    }


def _fetch_ak_stock_items(code: str) -> list:
    """个股新闻 + 公告 + 研报合并；三源并发，单类失败不影响其它类。"""
    sources = (
        ("新闻", "NEWS", akshare_service.stock_news),
        ("公告", "ANNOUNCEMENT", akshare_service.stock_notices),
        ("研报", "REPORT", akshare_service.stock_research),
    )

    def load(source):
        label, info_type, loader = source
        try:
            rows = loader(code)
        except akshare_service.AkshareError as exc:
            return label, info_type, [], str(exc)
        return label, info_type, rows, ""

    items: list = []
    errors: list[str] = []
    with ThreadPoolExecutor(max_workers=len(sources)) as pool:
        results = list(pool.map(load, sources))
    for label, info_type, rows, error in results:
        if error:
            errors.append(f"{label}: {error}")
            continue
        for row in rows:
            items.append(_ak_item(row, info_type))

    if not items:
        raise akshare_service.AkshareError(
            "；".join(errors) or "akShare 未返回资讯",
            kind="not_found",
            source="akshare:news",
        )
    # 各源日期格式不一，仅做「有日期优先」的稳定排序
    items.sort(key=lambda it: it.get("date") or "", reverse=True)
    return items


def search_news(query: str) -> dict:
    """通用资讯搜索入口：命中 6 位股票代码时走个股资讯，否则走妙想语义搜索。"""
    match = re.search(r"(?<!\d)(\d{6})(?!\d)", query or "")
    if match:
        return search_stock_news(match.group(1))
    return _search_news_mx(query)


def search_stock_news(code: str) -> dict:
    """个股资讯（akShare 新闻+公告+研报；失败且配置 MX_APIKEY 时回退妙想）"""
    target = (code or "").strip()
    if not target:
        return attach_news_quality(
            {
                "success": False,
                "query": "",
                "total_count": 0,
                "items": [],
                "error": "股票代码不能为空",
            },
            identifier="",
        )

    try:
        items = _fetch_ak_stock_items(target)
        return attach_news_quality(
            _ak_news_payload(
                f"{target} 个股资讯（akshare: 新闻/公告/研报）", items, "akshare:stock_news"
            ),
            identifier=target,
        )
    except akshare_service.AkshareError as exc:
        reason = str(exc)
        logger.warning("akShare 个股资讯失败(%s)：%s", target, reason)

    if not _mx_key_configured():
        return attach_news_quality(
            {
                "success": False,
                "query": f"{target} 个股资讯",
                "total_count": 0,
                "items": [],
                "error": reason,
            },
            identifier=target,
        )

    return _search_news_mx(f"{target} 最新研报 新闻 公告")


def search_sector_news(sector: str) -> dict:
    """行业/板块资讯：akShare 无板块级资讯接口，暂走妙想；无 Key 时明确报错"""
    if not _mx_key_configured():
        return attach_news_quality(
            {
                "success": False,
                "query": f"{sector}板块近期新闻",
                "total_count": 0,
                "items": [],
                "error": "板块资讯暂无免费数据源：请改用个股资讯（新闻/公告/研报）或市场要闻",
            },
            identifier=sector,
        )
    return _search_news_mx(f"{sector}板块近期新闻 政策解读")


def search_market_news() -> dict:
    """市场要闻（akShare 财新主要新闻；失败且配置 MX_APIKEY 时回退妙想）"""
    try:
        rows = akshare_service.market_news()
        items = [it for it in (_ak_market_item(row) for row in rows) if it["title"] != "无标题"]
        if items:
            return attach_news_quality(
                _ak_news_payload(
                    "今日市场要闻（akshare: stock_news_main_cx）", items, "akshare:market_news"
                ),
                identifier="market_news",
            )
        reason = "akShare 未返回市场要闻"
    except akshare_service.AkshareError as exc:
        reason = str(exc)
        logger.warning("akShare 市场要闻失败：%s", reason)

    if not _mx_key_configured():
        return attach_news_quality(
            {
                "success": False,
                "query": "今日市场要闻",
                "total_count": 0,
                "items": [],
                "error": reason,
            },
            identifier="market_news",
        )
    return _search_news_mx("今日A股市场热点 大盘动态 北向资金")


def analyze_sentiment(code: str) -> dict:
    """个股舆情分析（文件缓存优先 + 继承底层 search 的 _mx_meta）"""
    from app.services.stock_file_cache import get_stock_file_cache
    fc = get_stock_file_cache()

    cached = fc.get(code, "sentiment", same_day_only=True)
    if cached and cached.get("data") and cached["data"].get("success"):
        return attach_news_quality(cached["data"], identifier=code, data_type="sentiment")

    base = search_stock_news(code)
    meta = base.get("_mx_meta")

    if not base["success"]:
        out = {
            "success": False,
            "code": code,
            "total_count": 0,
            "news_items": [],
            "report_items": [],
            "announce_items": [],
            "error": base["error"],
        }
        if meta:
            out["_mx_meta"] = meta
        return attach_news_quality(out, identifier=code, data_type="sentiment")

    items = base["items"]
    report_items = [i for i in items if i["info_type"] == "REPORT"]
    announce_items = [i for i in items if i["info_type"] == "ANNOUNCEMENT"]
    news_items = [i for i in items if i["info_type"] not in ("REPORT", "ANNOUNCEMENT")]
    out = {
        "success": True,
        "code": code,
        "total_count": base["total_count"],
        "news_items": news_items,
        "report_items": report_items,
        "announce_items": announce_items,
        "error": None,
    }
    if meta:
        out["_mx_meta"] = meta

    fc.set(code, "sentiment", out)
    return attach_news_quality(out, identifier=code, data_type="sentiment")
