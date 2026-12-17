"""Lab Results agent. L3: on CriticalLabValueDetected it notifies the ordering doctor at once and records
delivery (sh.lab.critical_alerts status=sent). L2: drafts a patient-friendly explanation of abnormal results,
which a doctor must release (approval queue). Explanations never diagnose."""
import os

from agentkit import a2a, llm, rag
from agentkit.base import BaseAgent, env_url
from agentkit.guardrails import as_data, check_output
from agentkit.mcp_tools import tools_for
from shcommon.auth import Caller, service_token
from shcommon.http import client
from shcommon.logging import log
from shcommon.privacy import patient_ref

agent = BaseAgent()
agent.name, agent.autonomy = "lab-results", "L3 alert / L2 explanation"
agent.description = "Flags abnormal results, alerts critical values to the doctor, drafts patient explanations for doctor release."


async def draft_explanation(order_id: str, token: str) -> dict:
    tools = await tools_for("lab-results", token, ["lab"])
    order = await tools.call("get_result", order_id=order_id)
    if not isinstance(order, dict) or order.get("error"):
        return {"error": "order not found"}
    abnormal = [r for r in order.get("results", []) if r["flag"] != "normal"]
    facts = "; ".join(f"{r['name']}: {r['value']} {r['unit']} (reference {r['range']}, flagged {r['flag']})" for r in order["results"])
    passages = rag.retrieve(" ".join(r["name"] for r in abnormal) + " result meaning", category="lab", k=3, agent="lab-results")
    try:
        text = llm.invoke("lab-results", [
            ("system", "Write a short, calm, plain-language explanation of these lab results for the PATIENT, to be reviewed "
                       "by their doctor before release. Explain what each test measures and whether it is within range, using "
                       "the reference passages (cite ids like [KB-LAB-001]). Do NOT diagnose, do NOT suggest treatment; say the "
                       "doctor will discuss next steps. Max 120 words."),
            ("user", f"Reference:\n{rag.context_block(passages)}\n\nResults: {as_data(facts)}")])
    except Exception:
        text = (f"Your test results are ready. {len(abnormal)} value(s) are outside the usual range. Your doctor will review them "
                "and explain what they mean for you.")
    if check_output(text, "lab-results"):
        text = "Your results are ready and have been reviewed for safety. Your doctor will explain what they mean at your next visit."
    await tools.call("save_explanation_draft", order_id=order_id, content=text)
    return {"order_id": order_id, "patient_id": order["patient_id"], "content": text, "abnormal": [r["code"] for r in abnormal],
            "citations": [p["source"] for p in passages], "needs_approval": True, "approval_role": "doctor",
            "approval_kind": "lab_explanation"}


@agent.skill("explain_result", ("doctor",), "Draft a patient-friendly explanation of a lab order (doctor releases it)")
async def explain_result(data: dict, caller) -> dict:
    return await draft_explanation((data.get("input") or data)["order_id"], caller.token)


async def _queue_approval(draft: dict) -> None:
    """Place the explanation in the doctor's approval queue at the orchestrator."""
    await a2a._http.post(f"{env_url('orchestrator')}/v1/approvals", headers={"authorization": f"Bearer {service_token()}"},
                         json={"agent": "lab-results", "kind": "lab_explanation", "role": "doctor", "ref": draft["order_id"],
                               "patient_id": draft["patient_id"], "payload": {"content": draft["content"],
                                                                               "citations": draft.get("citations", [])}})


def on_critical(env):
    """L3 action within strict rules: page the ordering doctor now and record delivery."""
    import asyncio

    d = env["data"]
    alerts = client("lab").get("/v1/lab/critical-alerts", params={"status": "raised"}, service_auth=True)["items"]
    for a in [x for x in alerts if x["order_id"] == d["order_id"]]:
        client("notification").post("/v1/notifications/staff", service_auth=True, json={
            "recipient_type": "doctor", "recipient_id": d.get("doctor_id") or "on-call", "template": "critical_lab_value",
            "source_event_id": env["event_id"],
            "params": {"order_id": d["order_id"], "test": d["test"]}})
        client("lab").post(f"/v1/lab/critical-alerts/{a['id']}/sent", service_auth=True)
        log("lab.critical_alert_sent", 30, agent="lab-results", patient_ref=patient_ref(d.get("patient_id")), status="sent")
    draft = asyncio.run(draft_explanation(d["order_id"], service_token()))
    if not draft.get("error"):
        asyncio.run(_queue_approval(draft))


def on_result(env):
    import asyncio

    d = env["data"]
    if d.get("abnormal") and not d.get("critical"):
        draft = asyncio.run(draft_explanation(d["order_id"], service_token()))
        if not draft.get("error"):
            asyncio.run(_queue_approval(draft))


CONSUMERS = {"CriticalLabValueDetected": on_critical, "LabResultReady": on_result}
