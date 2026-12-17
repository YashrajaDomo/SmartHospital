"""Pharmacy Safety agent (L1: warnings only; the pharmacist approves or overrides with a reason in the
Pharmacy service). Deterministic checks decide the warnings - allergy class, interactions, daily dose -
and every warning cites a knowledge-base source. The model only writes the short pharmacist summary."""
from agentkit import llm, rag
from agentkit.base import BaseAgent
from agentkit.mcp_tools import tools_for
from shcommon.auth import service_token
from shcommon.http import client
from shcommon.logging import log

agent = BaseAgent()
agent.name, agent.autonomy = "pharmacy-safety", "L1"
agent.description = "Checks prescriptions for allergy conflicts, interactions, dose range and stock; warnings cite sources."

ALLERGY_SOURCE = {"penicillin": "KB-DRUG-004", "nsaid": "KB-DRUG-005", "sulfa": "KB-DRUG-006"}


async def review(prescription_id: str, token: str, use_rest: bool = False) -> dict:
    tools = await tools_for("pharmacy-safety", token, ["emr", "pharmacy"])
    rx = await tools.call("get_prescription", prescription_id=prescription_id)
    if not isinstance(rx, dict) or rx.get("error"):
        return {"error": "prescription not found"}
    allergies = await tools.call("get_allergies", patient_id=rx["patient_id"])
    allergies = allergies if isinstance(allergies, list) else [allergies] if allergies else []
    ids = [i["drug_id"] for i in rx["items"]]
    info = await tools.call("get_drug_info", drug_ids=ids)
    info = {d["id"]: d for d in (info if isinstance(info, list) else [info])}
    inter = await tools.call("check_interactions", drug_ids=ids)
    inter = inter if isinstance(inter, list) else [inter] if isinstance(inter, dict) and inter.get("drugs") else []
    stock = await tools.call("check_stock", drug_ids=ids)
    stock = {s["id"]: s for s in (stock if isinstance(stock, list) else [stock])}
    warnings = []
    for it in rx["items"]:
        d = info.get(it["drug_id"], {})
        cls = d.get("allergen_class")
        if cls and cls in allergies:
            warnings.append({"type": "allergy", "severity": "major", "drug_id": it["drug_id"],
                             "detail": f"{d['name']} belongs to the {cls} class; patient has a recorded {cls} allergy",
                             "source": ALLERGY_SOURCE.get(cls, "KB-DRUG-004")})
        daily = it["dose_mg"] * it["frequency_per_day"]
        if d.get("max_daily_mg") and daily > d["max_daily_mg"]:
            warnings.append({"type": "dose", "severity": "major", "drug_id": it["drug_id"],
                             "detail": f"{daily:.0f} mg/day exceeds the reference maximum of {d['max_daily_mg']:.0f} mg/day",
                             "source": "KB-DRUG-007"})
        s = stock.get(it["drug_id"])
        if s and s["stock"] < it.get("quantity", 1):
            warnings.append({"type": "stock", "severity": "moderate", "drug_id": it["drug_id"],
                             "detail": f"Only {s['stock']} in stock for quantity {it.get('quantity')}", "source": "pharmacy-service /v1/stock"})
    for i in inter:
        warnings.append({"type": "interaction", "severity": i["severity"], "drug_id": "+".join(i["drugs"]),
                         "detail": i["description"], "source": i["source"]})
    passages = rag.retrieve(" ".join(w["detail"] for w in warnings) or "prescription check", category="drug", k=3, agent="pharmacy-safety")
    summary = "No safety issues found by the automated checks."
    if warnings:
        try:
            summary = llm.invoke("pharmacy-safety", [
                ("system", "Summarise these automated prescription warnings for a pharmacist in 2-3 sentences. Use only the "
                           "warnings and reference passages; cite source ids in brackets. Do not recommend a dose."),
                ("user", f"Reference:\n{rag.context_block(passages)}\n\nWarnings: {warnings}")])
        except Exception:
            summary = "; ".join(f"{w['type']}: {w['detail']} [{w['source']}]" for w in warnings)
    return {"prescription_id": prescription_id, "warnings": warnings, "summary": summary,
            "citations": sorted({w["source"] for w in warnings}), "decision_by": "pharmacist (approve / override with reason / reject)"}


@agent.skill("check_prescription", ("pharmacist", "doctor"), "Allergy, interaction, dose and stock check with cited sources")
async def check_prescription(data: dict, caller) -> dict:
    return await review((data.get("input") or data)["prescription_id"], caller.token)


def on_prescription(env):
    import asyncio

    pid = env["data"]["prescription_id"]
    res = asyncio.run(review(pid, service_token()))
    if res.get("error"):
        raise RuntimeError("prescription not yet visible")  # retried with backoff
    for _ in range(10):  # the pharmacy queue item is created by the pharmacy consumer of the same event
        try:
            client("pharmacy").post(f"/v1/pharmacy/prescriptions/{pid}/safety-review", service_auth=True,
                                    json={"warnings": res["warnings"], "summary": res["summary"]})
            log("pharmacy.safety_review_attached", agent="pharmacy-safety", status=len(res["warnings"]))
            return
        except Exception:
            import time
            time.sleep(2)
    raise RuntimeError("pharmacy queue item not found")


CONSUMERS = {"PrescriptionIssued": on_prescription}
