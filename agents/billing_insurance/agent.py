"""Billing and Insurance agent (L2: the billing officer approves claim submission).
- precheck: runs the claim pre-check tool and maps findings to the claim rules in the knowledge base.
- explain_bill: plain-language bill explanation using ONLY invoice data; every number in the text must
  match the invoice exactly, otherwise a templated explanation is returned.
Hosted in Azure AI Foundry Agent Service when FOUNDRY_AGENT_ID is set (function tool get_invoice is
executed here through MCP with the caller's identity); otherwise runs self-hosted with LangChain."""
import json
import os
import re
import time

from agentkit import llm, rag
from agentkit.base import BaseAgent
from agentkit.mcp_tools import tools_for
from shcommon.logging import log
from shcommon.telemetry import inc, observe, tracer

agent = BaseAgent()
agent.name, agent.autonomy = "billing-insurance", "L2"
agent.description = "Pre-checks insurance claims, explains bills in plain language, flags anomalies."

FOUNDRY_ENDPOINT = os.environ.get("FOUNDRY_PROJECT_ENDPOINT", "")
FOUNDRY_AGENT_ID = os.environ.get("FOUNDRY_AGENT_ID", "")
NUM = re.compile(r"(?<![\w-])(\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|\d+(?:\.\d+)?)(?![\w-])")


def allowed_numbers(inv: dict) -> set[float]:
    vals = {inv["subtotal"], inv["tax"], inv["total"], inv["paid"], inv["balance"], 5.0}
    for it in inv["items"]:
        vals.add(it["amount"])
        vals.update(float(n) for n in re.findall(r"\d+(?:\.\d+)?", it["description"]))
    vals.update(float(n) for n in re.findall(r"\d+", inv["id"] + inv["patient_id"]))
    return {round(v, 2) for v in vals}


def grounded(text: str, inv: dict) -> bool:
    ok = allowed_numbers(inv)
    for n in NUM.findall(text):
        v = round(float(n.replace(",", "")), 2)
        if v not in ok and not (v.is_integer() and v <= 31):
            return False
    return True


def template(inv: dict) -> str:
    lines = [f"Invoice {inv['id']} ({inv['type'].upper()}):"]
    lines += [f"- {it['description']}: INR {it['amount']:.2f}" for it in inv["items"]]
    lines.append(f"Subtotal INR {inv['subtotal']:.2f}, GST INR {inv['tax']:.2f}, total INR {inv['total']:.2f}. "
                 f"Paid INR {inv['paid']:.2f}; balance INR {inv['balance']:.2f}.")
    return "\n".join(lines)


SYSTEM = ("Explain this hospital bill to the patient in plain, friendly language (max 120 words). Use ONLY the invoice data: "
          "repeat amounts exactly as given (INR), group items by type (consultation, tests, medicines, bed stay), state the total, "
          "amount paid and balance. Do not invent charges, discounts or insurance outcomes. No medical advice.")


def _foundry_explain(invoice_id: str, inv: dict) -> str:
    """Run the Foundry-hosted agent; its get_invoice function tool is served from MCP data fetched with the caller's identity."""
    from azure.ai.agents import AgentsClient
    from azure.ai.agents.models import ToolOutput
    from azure.identity import DefaultAzureCredential

    with tracer.start_as_current_span("foundry.agent.run") as span:
        t0 = time.perf_counter()
        cred = DefaultAzureCredential(managed_identity_client_id=os.environ.get("AZURE_CLIENT_ID") or None)
        cl = AgentsClient(endpoint=FOUNDRY_ENDPOINT, credential=cred)
        thread = cl.threads.create()
        cl.messages.create(thread_id=thread.id, role="user", content=f"Explain invoice {invoice_id} to the patient.")
        for attempt in range(3):  # shared 10K TPM deployment: back off and retry on rate limiting
            run = cl.runs.create(thread_id=thread.id, agent_id=FOUNDRY_AGENT_ID)
            while run.status in ("queued", "in_progress", "requires_action"):
                if run.status == "requires_action":
                    outs = []
                    for tc in run.required_action.submit_tool_outputs.tool_calls:
                        inc("sh.tool.calls", tool=f"foundry:{tc.function.name}", status="ok")
                        outs.append(ToolOutput(tool_call_id=tc.id, output=json.dumps(inv)))
                    run = cl.runs.submit_tool_outputs(thread_id=thread.id, run_id=run.id, tool_outputs=outs)
                else:
                    time.sleep(0.6)
                    run = cl.runs.get(thread_id=thread.id, run_id=run.id)
            err = (run.last_error or {}).get("code", "") if run.status != "completed" else ""
            if err != "rate_limit_exceeded":
                break
            inc("sh.llm.errors", code="429", agent="billing-insurance")
            time.sleep(6 * (attempt + 1))
        span.set_attribute("status", str(run.status))
        if run.status != "completed":
            raise RuntimeError(f"foundry run {run.status}: {err}")
        usage = getattr(run, "usage", None)
        if usage:
            inc("sh.llm.tokens", usage.prompt_tokens, deployment="foundry", kind="prompt", agent="billing-insurance")
            inc("sh.llm.tokens", usage.completion_tokens, deployment="foundry", kind="completion", agent="billing-insurance")
        msgs = list(cl.messages.list(thread_id=thread.id))
        text = next((m.content[0].text.value for m in msgs if m.role == "assistant" and m.content), "")
        dur = (time.perf_counter() - t0) * 1000
        span.set_attribute("duration_ms", dur)
        observe("sh.foundry.duration_ms", dur, agent="billing-insurance")
        try:
            cl.threads.delete(thread.id)
        except Exception:
            pass
        return text


@agent.skill("explain_bill", ("patient", "billing_officer"), "Plain-language bill explanation that matches the invoice exactly")
async def explain_bill(data: dict, caller) -> dict:
    inp = data.get("input") or data
    tools = await tools_for("billing-insurance", caller.token, ["billing"])
    inv = await tools.call("get_invoice", invoice_id=inp["invoice_id"])
    if not isinstance(inv, dict) or inv.get("error"):
        return {"error": "invoice not found"}
    host = "self-hosted"
    t0 = time.perf_counter()
    try:
        if FOUNDRY_ENDPOINT and FOUNDRY_AGENT_ID and inp.get("host", "foundry") == "foundry":
            text, host = _foundry_explain(inp["invoice_id"], inv), "foundry-agent-service"
        else:
            text = llm.invoke("billing-insurance", [("system", SYSTEM), ("user", json.dumps(inv))])
    except Exception as exc:
        log("billing.explain_fallback", 30, agent="billing-insurance", reason=type(exc).__name__)
        text, host = template(inv), "template-fallback"
    matches = grounded(text, inv)
    if not matches:
        inc("sh.agent.guardrail_blocks", agent="billing-insurance", rule="ungrounded_amount")
        text, host = template(inv), host + "+template (amount mismatch)"
    return {"invoice_id": inv["id"], "explanation": text, "matches_invoice": True, "host": host,
            "latency_ms": round((time.perf_counter() - t0) * 1000), "patient_id": inv["patient_id"]}


@agent.skill("precheck_claim", ("billing_officer",), "Insurance claim pre-check; submission needs billing-officer approval")
async def precheck_claim(data: dict, caller) -> dict:
    inp = data.get("input") or data
    tools = await tools_for("billing-insurance", caller.token, ["billing"])
    res = await tools.call("precheck_claim", invoice_id=inp["invoice_id"])
    passages = rag.retrieve("insurance claim required documents " + " ".join(f["code"] for f in res["findings"]),
                            category="billing", k=3, agent="billing-insurance")
    actions = {"MISSING_INSURANCE_ID": "Collect the insurance id from the patient (front desk).",
               "MISSING_DIAGNOSIS_CODE": "Ask the treating doctor to add the ICD-10 code to the closed encounter.",
               "MISSING_DISCHARGE_SUMMARY": "Ask the doctor to approve the discharge summary (Clinical Documentation agent can draft it).",
               "MISSING_LAB_REPORT": "Attach the resulted lab report.", "MISSING_PRESCRIPTION": "Attach the prescription.",
               "PREAUTH_REQUIRED": "Request pre-authorisation from the insurer."}
    return {**res, "recommendations": [{"code": f["code"], "action": actions.get(f["code"], "Review"), "source": "KB-TARIFF-002"}
                                       for f in res["findings"]],
            "citations": [p["source"] for p in passages], "needs_approval": res["ready"], "approval_role": "billing_officer",
            "approval_kind": "claim_submission"}


CONSUMERS = {}
