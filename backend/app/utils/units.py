"""
金额/股本单位换算。

akshare 返回的财务与行情数值都是「元」「股」原始量级（如归母净利润 187482000000），
直接展示无法阅读；这里按字段名把大数换算成「亿元」「亿股」等易读文本。
仅转换万级以上的数值，比率、每股指标等小数值原样保留。
"""

from __future__ import annotations

import math
import re
from typing import Any

# 名称像金额的字段（净利润/营业总收入/资产/负债/现金/市值/成交额…）
_AMOUNT_FIELD = re.compile(
    r"净利润|利润|收入|营收|成本|费用|税|资产|负债|权益|现金|存款|存货|应收|应付"
    r"|商誉|借款|资金|市值|成交额|金额|总额|合计|总计"
)
# 名称像股数的字段
_SHARE_FIELD = re.compile(r"总股本|流通股|持股数量|持股数|股数|股本")
# 每股指标、比率、周转天数等非金额字段：即使量级大也不换算
_RATIO_FIELD = re.compile(r"每股|率|比|乘数|倍数|户数|人数|天数|换手|量比|市盈|市净|涨跌|价格|股价")

_UNIT_STEPS = ((1e8, "亿"), (1e4, "万"))


def format_cn_number(value: Any, *, unit: str = "元") -> Any:
    """把数值换算成「1874.82亿元」形式；不足 1 万或非数值时原样返回。"""
    num = _as_number(value)
    if num is None:
        return value
    for scale, suffix in _UNIT_STEPS:
        if abs(num) >= scale:
            return f"{num / scale:.2f}{suffix}{unit}"
    return value


def humanize_amount_row(row: dict) -> dict:
    """按字段名换算一行数据中的金额与股数，其余字段原样保留。"""
    out: dict = {}
    for key, value in row.items():
        name = str(key)
        if _RATIO_FIELD.search(name):
            out[key] = value
        elif _SHARE_FIELD.search(name):
            out[key] = format_cn_number(value, unit="股")
        elif _AMOUNT_FIELD.search(name):
            out[key] = format_cn_number(value, unit="元")
        else:
            out[key] = value
    return out


def _as_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(float(value)) else None
    if isinstance(value, str):
        try:
            num = float(value.strip().replace(",", ""))
        except ValueError:
            return None
        return num if math.isfinite(num) else None
    return None
