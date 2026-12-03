"""DeepResearchOrchestrator: batch dispatch, budget, arbitration, synthesis (#19~#22).

事件流与 general_chat_stream 同构（NDJSON 事件字典生成器）：
1. Batch 1 并行采集（fundamental/technical/capital/sentiment[/industry]）→ board；
2. Batch 2 代码算评分卡 / 目标价 / 风险门，红队从证据快照生成反驳（与估值互不可见）；
3. Batch 3 仲裁规则裁决数值冲突（R1~R4，无 LLM）；
4. Batch 4 Synthesizer 流式输出（唯一面向用户的 LLM 角色）。

降级矩阵（按设计文档第九节）：
- 单维度失败 → 标 failed，其余继续；
- 必做维度全部 missing → 不调 LLM，直接返回数据不足；
- deadline 到点 → 用已有证据出结论；
- LLM 异常 → 回落结构化摘要文本（不发整轮失败）。
"""

from __future__ import annotations

import json
from typing import Any, Iterator

from agents.langchain_runtime.core.events import error_event
from agents.langchain_runtime.deep_research import budget as deep_budget
from agents.langchain_runtime.deep_research.analysts import (
    ANALYST_LABELS,
    run_batch1_analysts,
)
from agents.langchain_runtime.deep_research.arbitration import (
    merge_conclusion_conflicts,
    resolve_conflicts,
)
from agents.langchain_runtime.deep_research.board import EvidenceBoard
from agents.langchain_runtime.deep_research.prompts import (
    DEEP_SYNTHESIZER_PROMPT,
    reviewer_challenges_from_board,
)
from agents.langchain_runtime.deep_research.scoring import (
    format_score_card,
    compute_score_card,
)
from agents.langchain_runtime.deep_research.state import ResearchBrief
from agents.langchain_runtime.deep_research.synthesizer import (
    RiskGateStreamer,
    build_risk_conditions,
    downgrade_buy_words,
    enforce_risk_gate,
    format_risk_section,
)
from agents.langchain_runtime.deep_research.valuation import compute_price_targets
from agents.langchain_runtime.deep_research.state import AnalystResult
from agents.langchain_runtime.llm_factory import create_chat_model
from agents.text_truncation import truncate_at_natural_boundary


def deep_research_stream(
    *,
    code: str,
    question: str,
    user_id: str = "default",
    horizon: str = "mid",
    style: str = "稳健",
    deadline_seconds: int = 180,
) -> Iterator[dict]:
    """深通道唯一入口。产出与快通道同构的 NDJSON 事件字典。"""
    # G3 预算闸门：日配额
    allowed, remaining = deep_budget.check_quota(user_id)
    if not allowed:
        yield error_event(
            "budget_exhausted",
            "今日深度分析次数已用完（每日 10 次），请明天再试或使用快速回答。",
            stage="budget",
        )
        return
    deep_budget.record_usage(user_id)

    deadline = deep_budget.Deadline(deadline_seconds)
    brief = ResearchBrief(
        code=code,
        question=question,
        horizon=horizon if horizon in ("short", "mid", "long") else "mid",
        style=style or "稳健",
        deadline_seconds=deadline.seconds,
    )
    board = EvidenceBoard(brief)

    yield {"type": "status", "stage": "deep_start", "content": f"深度研究启动：{code}（时限 {deadline.seconds}s，今日剩余配额 {remaining} 次）\n"}

    # ---- Batch 1: 并行采集 ----
    dims = list(brief.required_dims) + list(brief.optional_dims)
    yield {
        "type": "trace",
        "stage": "agent",
        "title": "分析师启动",
        "content": "并行启动: " + "、".join(f"{ANALYST_LABELS.get(d, d)}({d})" for d in dims),
        "payload": {"agents": dims, "deadline_seconds": deadline.seconds},
    }
    results = run_batch1_analysts(code, dims, max_workers=deep_budget.MAX_CONCURRENCY)
    for result in results:
        ids = board.write(result.agent, result.evidence)
        result.evidence_ids = ids
        status_label = {"ok": "完成", "partial": "部分完成", "failed": "失败"}[result.status]
        yield {
            "type": "trace",
            "stage": "agent",
            "title": f"{ANALYST_LABELS.get(result.agent, result.agent)}分析师{status_label}",
            "content": f"{result.verdict or '无结论'}（耗时 {result.duration_ms}ms，证据 {len(ids)} 条）",
            "payload": {
                "agent": result.agent,
                "status": result.status,
                "duration_ms": result.duration_ms,
                "evidence_count": len(ids),
                "gaps": result.gaps,
            },
        }
    yield {
        "type": "trace",
        "stage": "evidence",
        "title": "证据黑板更新",
        "content": f"共 {len(board.snapshot())} 条证据写入黑板",
        "payload": {"evidence_count": len(board.snapshot())},
    }

    # 必做维度全部 missing → 不调 LLM（降级矩阵）
    # 必做维度全部不可用 → 不调 LLM（降级矩阵：failed 与 missing 均视为没拿到数据）
    coverage = board.coverage(results)
    if all(coverage.get(d) in ("missing", "failed") for d in brief.required_dims):
        yield error_event(
            "deep_degraded",
            "数据不足，无法出具深度分析：必做维度（基本面/技术面/资金面/舆情）全部不可用。请稍后重试或使用快速回答。",
            stage="deep_degraded",
        )
        return

    # ---- Batch 2: 评分卡 / 目标价 / 风险门（代码计算）+ 红队 ----
    # 采集阶段已超时：不再追加分析，直接用已有证据进入综合阶段
    deadline_expired = deadline.is_expired()
    if deadline_expired:
        yield {
            "type": "status",
            "stage": "deep_deadline",
            "content": f"采集超时（时限 {deadline.seconds}s，已用 {deadline.elapsed():.0f}s），使用已有证据出结论\n",
        }

    fundamental = _result_of(results, "fundamental")
    quote = (fundamental.payload.get("quote") if fundamental else None) or {}
    # 分析师已做 tables→metrics 适配与键名归一，直接读 metrics（无则回落 financial 契约）
    financial = (fundamental.payload.get("metrics") if fundamental else None) or {}
    profile = (fundamental.payload.get("profile") if fundamental else None) or {}
    technical = _result_of(results, "technical")
    klines = ((technical.payload.get("indicators") if technical else None) or {}).get("klines") or []
    signals = (technical.payload.get("signals") if technical else None) or []

    score_card = compute_score_card(financial={"metrics": financial}, quote=_quote_row(quote), signals=signals, profile=_profile_row(profile))
    targets = compute_price_targets(quote=_quote_row(quote), klines=klines, financial={"metrics": financial})
    risk = build_risk_conditions(
        quote=_quote_row(quote),
        klines=klines,
        score_card=score_card,
        targets=targets,
        evidence_count=len(board.snapshot()),
        signals=signals,
    )

    verdicts = [
        {"dim": r.agent, "label": ANALYST_LABELS.get(r.agent, r.agent), "verdict": r.verdict, "confidence": r.confidence, "status": r.status}
        for r in results
    ]
    divergence = merge_conclusion_conflicts(results)
    challenges = reviewer_challenges_from_board(board.snapshot(), verdicts)
    for challenge in challenges:
        yield {
            "type": "trace",
            "stage": "review",
            "title": "红队反驳",
            "content": f"[{challenge['type']}] {challenge['target']}: {challenge['detail']}",
            "payload": challenge,
        }

    yield {
        "type": "trace",
        "stage": "agent",
        "title": "评分与估值完成（代码计算）",
        "content": f"综合评分 {score_card.get('total')}（{score_card.get('tier')}）；目标价{'可算' if targets.get('available') else '不可算'}；风险门：{risk.get('conclusion_level')}",
        "payload": {
            "score_total": score_card.get("total"),
            "score_tier": score_card.get("tier"),
            "targets_available": bool(targets.get("available")),
            "risk_gate": risk.get("conclusion_level"),
        },
    }

    # ---- Batch 3: 仲裁（无 LLM）----
    conflicts = resolve_conflicts(board.detect_conflicts())
    for conflict in conflicts:
        yield {
            "type": "trace",
            "stage": "arbitration",
            "title": "数值冲突裁决",
            "content": f"字段 {conflict.field}: 按 {conflict.rule} 裁决为 {conflict.resolution}",
            "payload": conflict.model_dump(),
        }

    # ---- Batch 4: Synthesizer 流式 ----
    answer_parts: list[str] = []
    llm_ok = True
    # 风险门在流式阶段就生效：正文一旦流出无法回撤，降级必须发生在 yield 之前
    gate = RiskGateStreamer(risk)
    if deadline.is_expired():
        # 到点即降级：不再调 LLM，用已有证据的结构化摘要出结论（文档承诺的降级路径）
        deadline_expired = True
        llm_ok = False
        yield {
            "type": "status",
            "stage": "deep_deadline",
            "content": f"已超时限（{deadline.seconds}s），跳过综合写手，直接用结构化摘要出结论\n",
        }
        fallback = downgrade_buy_words(
            _structured_fallback(score_card, targets, risk, verdicts, conflicts, challenges)
        )
        answer_parts.append(fallback)
        yield {"type": "delta", "content": fallback}
    else:
        yield {"type": "status", "stage": "deep_synthesis", "content": "正在生成深度研究报告...\n"}
        evidence_lines = [
            f"- [{item['id']}] ({item.get('producer', '')}) {item.get('summary', '')}（来源 {item.get('source', '')}，可信度 {item.get('reliability', '')}）"
            for item in board.snapshot()
        ]
        prompt = DEEP_SYNTHESIZER_PROMPT.format(
            brief=f"标的 {brief.code}；周期 {brief.horizon}；风格 {brief.style}；用户命题：{brief.question or '全面深度分析'}",
            score_card=format_score_card(score_card),
            targets=json.dumps(targets, ensure_ascii=False, indent=1)[:1500],
            risk=format_risk_section(risk),
            verdicts="\n".join(f"- {v['label']}（{v['status']}，置信度 {v['confidence']}）: {v['verdict']}" for v in verdicts),
            divergence=json.dumps(divergence, ensure_ascii=False),
            conflicts="\n".join(f"- {c.field}: 裁决值 {c.resolution}（规则 {c.rule}）" for c in conflicts) or "无",
            challenges="\n".join(f"- [{c['type']}] {c['target']}: {c['detail']}" for c in challenges) or "无",
            evidence="\n".join(evidence_lines) or "无",
        )
        try:
            # 推理模型（deepseek-r 系/qwen-thinking 等）会在 reasoning_content 里消耗大量 token，
            # 4096 上限可能被思考链全部吃掉（finish_reason=length，content 为空）。
            # 深度报告篇幅长，显式给足生成额度；LLM_TIMEOUT 兜底时限由 factory 保证 ≥180s。
            llm = create_chat_model(max_tokens=16384, temperature=0.4)
            for chunk in llm.stream(prompt):
                text = chunk.content or ""
                if not text:
                    continue
                gated = gate.feed(text)
                if not gated:
                    continue
                answer_parts.append(gated)
                yield {"type": "delta", "content": gated}
            tail = gate.flush()
            if tail:
                answer_parts.append(tail)
                yield {"type": "delta", "content": tail}
            if not answer_parts:
                # 模型正常返回但正文为空（典型：max_tokens 被 reasoning 耗尽 finish_reason=length）
                raise RuntimeError("模型未输出任何正文（可能为推理模型思考超限或上游返回为空）")
        except Exception as exc:
            llm_ok = False
            # 异常前缓冲区里可能还有未发出的字符，先吐完再降级，避免丢正文
            leftover = gate.flush()
            if leftover:
                answer_parts.append(leftover)
                yield {"type": "delta", "content": leftover}
            # LLM 异常/空回复 → 回落结构化摘要（不静默失败，也不让整轮报废）
            fallback = downgrade_buy_words(
                _structured_fallback(score_card, targets, risk, verdicts, conflicts, challenges)
            )
            yield {"type": "delta", "content": fallback}
            answer_parts.append(fallback)
            yield {"type": "status", "stage": "deep_degraded", "content": f"综合写手模型输出为空或调用失败，已降级为结构化摘要: {exc}\n"}

    # 尾部风险门提示：纯追加，不做长度切片，避免把正文尾部重复发给前端
    _, notice = enforce_risk_gate("".join(answer_parts), risk)
    if notice:
        yield {"type": "delta", "content": notice}

    yield {
        "type": "telemetry",
        "stage": "deep_completed",
        "content": "深度研究完成",
        "payload": {
            "code": code,
            "score_total": score_card.get("total"),
            "score_tier": score_card.get("tier"),
            "risk_gate": risk.get("conclusion_level"),
            "coverage": coverage,
            "conflicts": [c.model_dump() for c in conflicts],
            "challenges": challenges,
            "divergence": divergence.get("divergence"),
            "confidence": divergence.get("confidence"),
            "elapsed_ms": int(deadline.elapsed() * 1000),
            "deadline_expired": deadline_expired,
            "llm_ok": llm_ok,
            "evidence_ids": [item["id"] for item in board.snapshot()],
        },
    }


def _result_of(results: list[AnalystResult], dim: str) -> AnalystResult | None:
    for r in results:
        if r.agent == dim:
            return r
    return None


def _quote_row(quote: dict) -> dict:
    tables = quote.get("tables") or []
    if tables:
        rows = tables[0].get("rows") or []
        if rows:
            return rows[0]
    return {}


def _profile_row(profile: dict) -> dict:
    tables = profile.get("tables") or []
    if tables:
        rows = tables[0].get("rows") or []
        if rows:
            return rows[0]
    return {}


def _structured_fallback(
    score_card: dict,
    targets: dict,
    risk: dict,
    verdicts: list[dict],
    conflicts: list,
    challenges: list[dict],
) -> str:
    lines = ["## 深度研究（结构化摘要）", ""]
    lines.append(format_score_card(score_card))
    lines.append("")
    if targets.get("available"):
        lines.append("**目标价**：" + "；".join(f"{t['tier']} {t['price']}" for t in targets.get("targets", [])))
    lines.append("")
    lines.append(format_risk_section(risk))
    lines.append("")
    lines.append("**各维度结论**")
    lines.extend(f"- {v['label']}（{v['status']}）: {v['verdict']}" for v in verdicts)
    if conflicts:
        lines.append("")
        lines.append("**数值冲突裁决**")
        lines.extend(f"- {c.field} → {c.resolution}（{c.rule}）" for c in conflicts)
    if challenges:
        lines.append("")
        lines.append("**红队反驳（未逐条回应）**")
        lines.extend(f"- {c['detail']}" for c in challenges)
    lines.append("")
    lines.append("> 以上内容仅供参考，不构成投资建议。")
    text = "\n".join(lines)
    return truncate_at_natural_boundary(text, 3000)
