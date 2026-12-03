"""将带 _mx_meta 的数据服务结果转换为统一 HTTP 响应（含限流/降级提示语义）。"""

from __future__ import annotations

import copy
from typing import Any

from app.utils.mx_quota import MX_QUOTA_HINT, RATE_LIMITED_HINT
from app.utils.response import error_response, success_response


def mx_result_to_http(result: dict, *, http_error_code: int = 500) -> dict:
    """
    result 可含 _mx_meta:
      from_cache, quota_exhausted(=降级标记), cache_ttl_seconds, channel, hint
    """
    payload = copy.deepcopy(result)
    meta = payload.pop("_mx_meta", None)

    if not payload.get("success"):
        err = payload.get("error") or "请求失败"
        return error_response(code=http_error_code, message=err)

    msg = "success"
    if isinstance(meta, dict) and meta.get("quota_exhausted"):
        # 降级语义：妙想额度用尽用额度话术，akshare 限流用限流话术
        channel = str(meta.get("channel") or "")
        default_hint = MX_QUOTA_HINT
        if channel.startswith("akshare:") or "限流" in channel:
            default_hint = RATE_LIMITED_HINT
        msg = meta.get("hint") or default_hint

    return success_response(data=payload, message=msg, meta=meta)
