"""Narrow Scientist intent and pure, plan-bound evidence gates."""
import re

from carbonkylin.ledger import data_hash

WORKFLOW = "monomer-screening"
PROFILE = "ck2_demo"
NODES = (
    ("ck_screen", "monomer", "ck_screen_monomers", "准备或复核本会话的单体筛选任务"),
    ("ck_analysis", "analyst", "ck_analyze_screen", "复核入模标签并分析下一轮建议"),
)


def intent(messages):
    """Only the latest human turn may choose a run. No model-supplied owner fields."""
    for msg in reversed(messages or []):
        if getattr(msg, "type", "") != "human":
            continue
        text = msg.content
        if isinstance(text, list):
            text = "\n".join(x.get("text", "") for x in text if isinstance(x, dict))
        if not isinstance(text, str):
            return None
        match = re.match(r"^\[CK2:(NEW|ck-[a-f0-9]{16})\](?:\s|$)", text.strip())
        if not match:
            return None
        title = text.strip()[match.end():].strip()[:180] if match[1] == "NEW" else ""
        return {"requested": match[1], "goal": title}
    return None


def node_specs():
    return [{"node_id": key, "agent": role, "title": title,
             "depends_on": [NODES[i - 1][0]] if i else [], "success_hint": key}
            for i, (key, role, _, title) in enumerate(NODES)]


def evidence_ok(kind, state):
    plan = state.get("workflow_plan") or {}
    request = state.get("ck_request") or {}
    summary = state.get("ck_screen") or {}
    if not (plan.get("workflow") == WORKFLOW and request.get("plan_id")
            and plan.get("plan_id") == summary.get("plan_id") == request["plan_id"]
            and summary.get("verified") is True and summary.get("simulation") is True
            and summary.get("terminal_submitted") is False
            and summary.get("rupture_confirmed") is False and summary.get("source_sha256")
            and request.get("requested") in ("NEW", summary.get("run_id"))):
        return False
    rows = summary.get("observations")
    if not isinstance(rows, list) or not rows or not all(isinstance(r, dict) for r in rows):
        return False
    if sum(row.get("bo_eligible") is True for row in rows) != summary.get("accepted"):
        return False
    if kind == "ck_screen":
        # A scientifically correct rejection can be a successful review.
        return summary.get("status") in ("completed", "needs_review")
    feedback = state.get("ck_analysis") or {}
    return bool(kind == "ck_analysis" and feedback.get("verified") is True
                and feedback.get("plan_id") == plan["plan_id"]
                and feedback.get("evidence_sha256") == data_hash(summary)
                and feedback.get("run_id") == summary.get("run_id")
                and feedback.get("stop_code") == summary.get("stop_code")
                and feedback.get("accepted") == summary.get("accepted")
                and feedback.get("terminal_submitted") is False)
