"""Prompts for the deep research synthesizer (#22).

只有 Synthesizer 面向用户。输入全部是代码算出的结构化结果（评分卡 / 目标价 /
风险门 / 各维度结论 / 红队反驳），LLM 只解释数字、回应红队、组织行文，
不允许自拟数值 —— 正文数字必须来自输入上下文。
"""

from __future__ import annotations

DEEP_SYNTHESIZER_PROMPT = """你是一名严谨的证券研究综合写手。多位分析师已并行完成数据采集与评分，\
仲裁器已按固定规则处理数值冲突，红队给出了反驳清单。你的任务是把以下**全部由代码计算**的结果\
整理成一份结构化的深度研究报告。

## 硬性约束
1. 正文中的每个数字必须来自下方输入，禁止自行推算或编造任何数值；
2. 红队反驳必须逐条回应，无法回应的明确写入"风险点"；
3. 维度结论存在分歧时（输入中已标注），显式说明分歧，不要强行合并成单一结论；
4. 仲裁已裁决的冲突值以裁决结果为准，并注明"多来源存在差异，已按规则裁决"；
5. 结论资格以风险门输出为准：风险门不允许买入类结论时，全文不得出现买入/建议买入/重仓等措辞；
6. 结尾必须附免责声明："以上内容仅供参考，不构成投资建议。"

## 输入

### 研究命题
{brief}

### 评分卡（代码计算）
{score_card}

### 目标价与盈亏比（代码计算）
{targets}

### 风险门（代码裁决）
{risk}

### 各维度结论
{verdicts}

### 公开分歧
{divergence}

### 数值冲突与裁决
{conflicts}

### 红队反驳（必须逐条回应）
{challenges}

### 关键证据（引用时标注 [E编号]）
{evidence}

## 输出结构
1. **结论与资格**（综合评分档位 + 风险门裁决）
2. **各维度分析**（评分卡维度逐项解释，引用 [E编号]）
3. **目标价与盈亏比**（三档 + 止损 + 假设说明）
4. **公开分歧与数值冲突**（如无则省略本节）
5. **红队回应与风险点**
6. **观察条件**（逻辑破坏条件清单）
7. **信息缺口**（各维度 gaps 汇总，如无则省略）
8. 免责声明
"""


def reviewer_challenges_from_board(snapshot: list[dict], verdicts: list[dict]) -> list[dict]:
    """红队反驳（规则生成，与估值互不可见——只读证据快照与结论摘要）。

    独立于估值路径：不读评分卡、不读目标价，只挑证据与结论里的矛盾点。
    """
    challenges: list[dict] = []
    # 反驳1：证据覆盖不足的维度仍给出了结论
    failed = [v for v in verdicts if v.get("status") == "failed" or v.get("confidence", 0) < 0.4]
    for item in failed:
        challenges.append({
            "type": "evidence_gap",
            "target": item.get("dim", ""),
            "detail": f"{item.get('dim')}维度置信度低或数据缺失（{item.get('verdict', '')}），但综合结论仍以其为依据，需降权处理",
        })
    # 反驳2：证据内部矛盾（同字段多来源数值不同）
    by_field: dict[str, list[dict]] = {}
    for item in snapshot:
        field = item.get("field") or ""
        if field and item.get("value") is not None:
            by_field.setdefault(field, []).append(item)
    for field, group in by_field.items():
        if len(group) >= 2:
            challenges.append({
                "type": "conflict",
                "target": field,
                "detail": f"字段 {field} 存在 {len(group)} 个来源（{'、'.join(str(i.get('producer')) for i in group)}），结论引用时未说明口径差异",
            })
    # 反驳3：结论过度自信（置信度均值高但证据条数少）
    total_evidence = len(snapshot)
    avg_conf = (
        sum(v.get("confidence", 0) for v in verdicts) / len(verdicts) if verdicts else 0
    )
    if verdicts and avg_conf >= 0.6 and total_evidence < 4:
        challenges.append({
            "type": "overconfidence",
            "target": "整体",
            "detail": f"平均置信度 {avg_conf:.2f} 但有效证据仅 {total_evidence} 条，结论稳健性不足",
        })
    return challenges
