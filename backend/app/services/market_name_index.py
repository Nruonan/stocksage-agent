"""港股 / 美股名称索引（离线预热 + 磁盘缓存）。

名称唯一来源是东财全市场快照（``stock_hk_spot_em`` / ``stock_us_spot_em``），
这两个接口是分页抓全市场：港股单次数十秒、美股实测 40s 以上，且极易触发
``Push2RateLimitError``。因此：

- 只在**后台**预热一次并落盘（默认 24h 有效）；
- 请求路径只读内存 / 磁盘，绝不发起远端调用；
- 抓取失败保留旧索引，并按退避间隔重试，避免反复撞限流。
"""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path

from app.config import settings

logger = logging.getLogger(__name__)

# 索引有效期与失败重试间隔
_TTL_SECONDS = 24 * 3600.0
_RETRY_BACKOFF = 600.0

_lock = threading.Lock()
_names: dict[str, dict[str, str]] = {}
_loaded: set[str] = set()
_refreshing: set[str] = set()
_last_attempt: dict[str, float] = {}


def _cache_file(market: str) -> Path:
    return Path(settings.DATA_DIR) / "cache" / f"market_names_{market}.json"


def _us_bare(code: str) -> str:
    """东财美股代码 105.AAPL -> AAPL。"""
    text = str(code or "").strip().upper()
    if "." not in text:
        return text
    for part in text.split("."):
        if part and not part.isdigit():
            return part
    return text


def _normalize(market: str, code: str) -> str:
    return _us_bare(code) if market == "us" else str(code or "").strip()


def _load_disk(market: str) -> None:
    if market in _loaded:
        return
    _loaded.add(market)
    path = _cache_file(market)
    if not path.is_file():
        return
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        names = payload.get("names")
        if isinstance(names, dict) and names:
            _names[market] = {str(k): str(v) for k, v in names.items()}
            logger.info("%s 名称索引已加载：%d 条", market, len(_names[market]))
    except Exception as exc:
        logger.warning("读取 %s 名称索引失败：%s", market, exc)


def _saved_at(market: str) -> float:
    path = _cache_file(market)
    if not path.is_file():
        return 0.0
    try:
        return float(json.loads(path.read_text(encoding="utf-8")).get("saved_at") or 0.0)
    except Exception:
        return 0.0


def _save_disk(market: str, names: dict[str, str]) -> None:
    path = _cache_file(market)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"saved_at": time.time(), "names": names}, ensure_ascii=False),
            encoding="utf-8",
        )
    except Exception as exc:
        logger.warning("写入 %s 名称索引失败：%s", market, exc)


def _fetch_names(market: str) -> dict[str, str]:
    """拉一次全市场快照，抽取 {纯代码: 名称}。只在后台线程调用。"""
    import akshare as ak

    from app.services import akshare_service as ak_service

    if market == "hk":
        rows = ak_service._records(
            ak_service._call("hk_push2", "stock_hk_spot_em", ak.stock_hk_spot_em, retries=0)
        )
        return {
            str(row.get("代码") or "").strip(): str(row.get("名称") or "").strip()
            for row in rows
            if str(row.get("代码") or "").strip()
        }

    rows = ak_service._records(
        ak_service._call("us_push2", "stock_us_spot_em", ak.stock_us_spot_em, retries=0)
    )
    out: dict[str, str] = {}
    for row in rows:
        code = _us_bare(row.get("代码"))
        if code:
            out[code] = str(row.get("名称") or "").strip()
    return out


def _refresh(market: str) -> None:
    """抓取并写盘；失败时保留旧索引并记录退避时间。"""
    try:
        names = _fetch_names(market)
        if not names:
            raise RuntimeError("快照返回空数据")
        with _lock:
            _names[market] = names
        _save_disk(market, names)
        logger.info("%s 名称索引刷新完成：%d 条", market, len(names))
    except Exception as exc:
        logger.warning("%s 名称索引刷新失败（沿用旧索引）：%s", market, exc)
    finally:
        with _lock:
            _refreshing.discard(market)


def _is_stale(market: str) -> bool:
    if time.time() - _saved_at(market) <= _TTL_SECONDS:
        return False
    # 失败退避：刚试过失败就不要再打远端
    return time.time() - _last_attempt.get(market, 0.0) > _RETRY_BACKOFF


def ensure_fresh_async(market: str) -> None:
    """后台刷新一次；同一市场同时只允许一个刷新任务。"""
    with _lock:
        if market in _refreshing:
            return
        _refreshing.add(market)
        _last_attempt[market] = time.time()
    threading.Thread(target=_refresh, args=(market,), daemon=True).start()


def get_names(market: str) -> dict[str, str]:
    """返回 {纯代码: 名称}；必要时在后台触发刷新（本调用不做远端请求）。"""
    _load_disk(market)
    if _is_stale(market):
        ensure_fresh_async(market)
    with _lock:
        return dict(_names.get(market, {}))


def warm_in_background() -> None:
    """启动预热：港股 / 美股名称索引过期才拉，串行执行避免同时撞限流。"""

    def _run() -> None:
        for market in ("hk", "us"):
            _load_disk(market)
            if _is_stale(market):
                ensure_fresh_async(market)
                # 等前一个跑完再拉下一个，避免两个全市场分页同时打 push2
                while market in _refreshing:
                    time.sleep(1.0)
                time.sleep(2.0)

    threading.Thread(target=_run, daemon=True).start()


def name_of(market: str, code: str) -> str:
    """按代码取名称（只读本地索引，取不到返回空串）。"""
    if market not in ("hk", "us"):
        return ""
    return get_names(market).get(_normalize(market, code), "")


def search(market: str, query: str, limit: int = 10) -> list[dict]:
    """在本地名称索引里按代码或名称搜索。"""
    text = (query or "").strip()
    if not text or market not in ("hk", "us"):
        return []
    upper = text.upper()
    names = get_names(market)

    exact: list[dict] = []
    fuzzy: list[dict] = []
    for code, name in names.items():
        if code.upper() == upper or name == text:
            exact.append({"code": code, "name": name})
        elif code.upper().startswith(upper) or (name and text in name):
            fuzzy.append({"code": code, "name": name})
        if len(exact) + len(fuzzy) >= limit * 4:
            break
    return (exact + fuzzy)[:limit]


def index_size(market: str) -> int:
    _load_disk(market)
    with _lock:
        return len(_names.get(market, {}))
