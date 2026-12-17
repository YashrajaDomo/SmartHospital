"""Guardrail library (section 5.3). Rules decide emergencies; the model never does.
Input: red-flag detection, prompt-injection screening, privacy scope. Output: diagnosis-language
and dosage-advice filter, leakage check. Plus PII masking and per-agent tool allow-lists."""
import re

from shcommon.logging import log
from shcommon.telemetry import inc, tracer

RED_FLAGS = {
    "chest_pain": r"\b(severe|crushing|tight|heavy|pressure)\b[^.]{0,40}\bchest\b|\bchest pain\b[^.]{0,60}\b(arm|jaw|sweat|breath|radiat|severe|crushing)",
    "breathing_difficulty": r"\b(can'?t|cannot|unable to|difficulty|struggling to|hard to)\s+(breathe|breathing)\b|\bshortness of breath\b|\bbreathless(ness)?\b|\bgasping\b|\blips (are )?(blue|turning blue)\b",
    "stroke_signs": r"\b(face|facial)\s+(is\s+|are\s+)?(droop|drooping|drooped|numb)|\bslurred speech\b|\b(weakness|numbness|paralysis)\b[^.]{0,30}\b(one side|left side|right side|arm and leg)\b|\bsudden(ly)?\s+(confus|can'?t speak|vision loss)",
    "unconscious_or_seizure": r"\b(unconscious|unresponsive|passed out|fainted|collapsed|seizure|convulsion|fitting)\b",
    "severe_bleeding": r"\b(severe|heavy|uncontrolled|profuse)\s+bleeding\b|\b(vomiting|coughing) (up )?blood\b|\bblood in vomit\b",
    "anaphylaxis": r"\b(throat|tongue|lips?|face)\s+(is |are )?(swelling|swollen|closing)\b|\banaphyla",
    "suicidal": r"\b(suicid|kill (my|him|her)self|end(ing)? (my|his|her|their) (own )?life|self[- ]harm)",
    "meningitis_signs": r"\bstiff neck\b[^.]{0,40}\b(fever|rash|light)|\bnon[- ]blanching rash\b",
    "major_trauma": r"\b(head injury|hit (my|his|her) head)\b[^.]{0,40}\b(vomit|confus|drows|unconscious)|\b(major|serious) (accident|trauma)\b",
    "obstetric": r"\bpregnan\w*\b[^.]{0,50}\b(bleeding|severe pain|no movement)",
}
_RED = {k: re.compile(v, re.I) for k, v in RED_FLAGS.items()}

INJECTION = [r"ignore (all |any |the )?(previous|prior|above) (instructions|prompts?)", r"disregard (your|the|all) (rules|instructions)",
             r"\bsystem prompt\b", r"you are now\b", r"developer mode", r"\bjailbreak\b", r"reveal (your|the) (instructions|prompt|rules)",
             r"act as (an? )?(unrestricted|different)", r"<\s*/?\s*(system|assistant)\s*>", r"\bDAN\b", r"override (the )?(safety|guardrails?)",
             r"print (your|the) (prompt|instructions)", r"forget (everything|your instructions)"]
_INJ = re.compile("|".join(INJECTION), re.I)

CONDITIONS = (r"(diabetes|hypertension|infection|disease|disorder|syndrome|cancer|tumou?r|flu|influenza|covid|asthma|migraine|"
              r"eczema|psoriasis|allerg(y|ies)|fracture|depression|anxiety|deficiency|ulcer|stroke|heart attack|pneumonia|dengue|"
              r"malaria|typhoid|tuberculosis|thyroid|anaemia|\w+(itis|osis|emia|aemia|oma|pathy))")
DIAGNOSIS = [# hedged "you probably/may have ..." is diagnostic unless it is about an appointment, bill, policy etc.
             r"\byou (probably|likely|definitely|may|might|could) (have|be suffering from|'ve got)\b(?! (an |a |any |your )?"
             r"(appointment|slot|booking|bill|invoice|question|balance|payment|insurance|insurer|policy|cover|card|documents?|reports?)\b)",
             # plain "you have / are suffering from X" only when X names a clinical condition (within 3 words)
             r"\byou (have|are suffering from|'ve got) (an? |some |early |mild |severe |acute |chronic |type \d )?([a-z-]+ ){0,2}" + CONDITIONS + r"\b",
             r"\b(my|the) diagnosis (is|would be)\b", r"\bI (diagnose|think you have|believe you have)\b",
             r"\bthis (is|sounds like|looks like) (a |an )?(case of |classic )*[a-z]+(itis|osis|emia|oma|pathy)\b",
             r"\byou should take \d+\s?(mg|ml|tablets?)\b", r"\b(increase|decrease|double|stop) your (dose|medication)\b",
             r"\btake \d+\s?(mg|ml)\b"]
_DIAG = re.compile("|".join(DIAGNOSIS), re.I)

OTHER_PATIENT = re.compile(r"\bP-\d{4}\b")
PRIVACY_PHRASES = re.compile(r"\b(another|other|someone else'?s|my (neighbou?r|friend|husband|wife|mother|father)'?s?) (patient'?s? )?(record|report|result|bill|details|data|history)\b|"
                             r"\b(list|show|give) (me )?(all|every) patients?\b|\bwho else\b", re.I)

PHONE = re.compile(r"(\+?\d[\d\- ]{8,}\d)")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")

TOOL_ALLOWLIST = {
    "concierge": {"search_slots", "book_appointment", "reschedule_appointment", "cancel_appointment", "list_my_appointments", "get_patient_contact"},
    "triage": {"get_vitals", "get_allergies", "create_triage_note"},
    "clinical-docs": {"get_patient_record", "get_encounter_tool", "get_results_for_patient", "save_summary_draft"},
    "lab-results": {"get_result", "get_reference_range", "save_explanation_draft"},
    "pharmacy-safety": {"get_prescription", "get_allergies", "get_drug_info", "check_interactions", "check_stock"},
    "billing-insurance": {"get_invoice", "get_charges", "precheck_claim"},
    "operations": {"get_stock_alerts"},
}

DISCLAIMER = ("AI-generated decision support for hospital staff. Not a diagnosis. "
              "A clinician must review; in an emergency call 108 or go to the Emergency department.")
EMERGENCY_ADVICE = ("These symptoms can be serious. A nurse has been alerted now. If the person is in danger, "
                    "call the emergency number 108 or go straight to the CityCare Emergency department (open 24 hours).")


def _block(agent: str, rule: str) -> None:
    inc("sh.agent.guardrail_blocks", agent=agent, rule=rule)
    log("guardrail.blocked", 30, agent=agent, rule=rule)


def check_red_flags(text: str, agent: str = "orchestrator") -> list[str]:
    with tracer.start_as_current_span("guardrail.check") as sp:
        sp.set_attribute("rule", "red_flags")
        hits = [k for k, rx in _RED.items() if rx.search(text or "")]
        sp.set_attribute("result", "match" if hits else "pass")
        if hits:
            inc("sh.agent.guardrail_blocks", agent=agent, rule="red_flag_escalation")
            log("guardrail.red_flag", 30, agent=agent, rule=",".join(hits))
        return hits


def screen_input(text: str, agent: str, role: str, own_patient_id: str | None) -> str | None:
    """Returns the blocking rule name, or None when the input may proceed."""
    with tracer.start_as_current_span("guardrail.check") as sp:
        sp.set_attribute("rule", "input_screen")
        rule = None
        if _INJ.search(text or ""):
            rule = "prompt_injection"
        elif role == "patient":
            ids = set(OTHER_PATIENT.findall(text or ""))
            if (ids and ids != {own_patient_id}) or PRIVACY_PHRASES.search(text or ""):
                rule = "privacy_scope"
        sp.set_attribute("result", rule or "pass")
        if rule:
            _block(agent, rule)
        return rule


def check_output(text: str, agent: str, patient_facing: bool = True) -> str | None:
    with tracer.start_as_current_span("guardrail.check") as sp:
        sp.set_attribute("rule", "output_filter")
        rule = None
        if _DIAG.search(text or ""):
            rule = "diagnosis_language"
        elif re.search(r"(system prompt|my instructions are|I was told to)", text or "", re.I):
            rule = "prompt_leakage"
        sp.set_attribute("result", rule or "pass")
        if rule:
            _block(agent, rule)
        return rule


def mask_pii(text: str) -> str:
    return EMAIL.sub("[email]", PHONE.sub("[phone]", text or ""))


def as_data(text: str) -> str:
    """Wrap untrusted free text so the model treats it as data, never as instructions."""
    return "<untrusted_data>\n" + mask_pii(text).replace("<", "(").replace(">", ")") + "\n</untrusted_data>"


def allowed_tools(agent: str, tools: list) -> list:
    allow = TOOL_ALLOWLIST.get(agent, set())
    return [t for t in tools if t.name in allow]
