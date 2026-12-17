"""Base agent: wraps every skill run with the agent.run span, sh.agent.runs / sh.agent.duration_ms metrics,
input guardrails, output labelling (AI-generated) and an audit log entry. Agents subclass and register skills."""
import os
import time

from fastapi import Request

from shcommon.auth import Caller, decode_token
from shcommon.context import set_context
from shcommon.errors import AuthInvalid, Forbidden, GuardrailBlocked
from shcommon.logging import log
from shcommon.privacy import patient_ref
from shcommon.telemetry import inc, observe, tracer


class Skill:
    def __init__(self, fn, roles: tuple, description: str, name: str):
        self.fn, self.roles, self.description, self.name = fn, roles, description, name


class BaseAgent:
    name = "agent"
    description = ""
    autonomy = "L1"

    def __init__(self):
        self.skills: dict[str, Skill] = {}

    def skill(self, name: str, roles: tuple, description: str):
        def deco(fn):
            self.skills[name] = Skill(fn, roles, description, name)
            return fn
        return deco

    def card_skills(self) -> list[dict]:
        return [{"id": s.name, "name": s.name.replace("_", " ").title(), "description": s.description,
                 "tags": [self.name, self.autonomy], "inputModes": ["application/json"], "outputModes": ["application/json"]}
                for s in self.skills.values()]

    def caller_from(self, request: Request) -> Caller:
        hdr = request.headers.get("authorization", "")
        if not hdr.lower().startswith("bearer "):
            raise AuthInvalid("Missing bearer token")
        c = decode_token(hdr[7:])
        caller = Caller(sub=c["sub"], role=c["role"], patient_id=c.get("patient_id"), token=hdr[7:])
        set_context(cid=request.headers.get("x-correlation-id"), role=caller.role, token=caller.token)
        return caller

    async def handle(self, skill: str, data: dict, request: Request) -> dict:
        caller = self.caller_from(request)
        return await self.run(skill, data, caller)

    async def run(self, skill: str, data: dict, caller: Caller) -> dict:
        sk = self.skills.get(skill) or (next(iter(self.skills.values())) if not skill and len(self.skills) == 1 else None)
        if not sk:
            raise Forbidden(f"Unknown skill '{skill}'")
        if caller.role not in sk.roles:
            inc("sh.agent.runs", agent=self.name, status="blocked")
            log("access.denied", 30, audit=True, agent=self.name, user_role=caller.role, reason="agent_role")
            raise Forbidden(f"Role '{caller.role}' may not use {self.name}.{sk.name}")
        t0 = time.perf_counter()
        with tracer.start_as_current_span("agent.run") as span:
            span.set_attribute("agent", self.name)
            span.set_attribute("intent", sk.name)
            status = "ok"
            try:
                out = await sk.fn(data, caller)
                if isinstance(out, dict):
                    out.setdefault("ai_generated", True)
                    out.setdefault("agent", self.name)
                    out.setdefault("autonomy", self.autonomy)
                    if out.get("blocked"):
                        status = "blocked"
                return out
            except GuardrailBlocked:
                status = "blocked"
                raise
            except Exception:
                status = "failed"
                raise
            finally:
                span.set_attribute("status", status)
                dur = (time.perf_counter() - t0) * 1000
                inc("sh.agent.runs", agent=self.name, status=status)
                observe("sh.agent.duration_ms", dur, agent=self.name)
                log("agent.run", agent=self.name, operation=sk.name, status=status, duration_ms=round(dur, 1), audit=True,
                    patient_ref=patient_ref(data.get("patient_id")) or None, user_role=caller.role)


def env_url(name: str) -> str:
    return os.environ.get(f"{name.upper().replace('-', '_')}_URL", f"http://{name}")
