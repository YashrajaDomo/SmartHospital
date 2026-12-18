"""Model access for every agent, behind a provider chain so no single deployment is a hard dependency.

Providers (configuration only, no code change to switch; order = LLM_PROVIDERS, default "azure"):
  azure   Azure OpenAI / AI Foundry: AOAI_ENDPOINT + CHAT_DEPLOYMENT, keyless (managed identity / Entra token)
  openai  any OpenAI-compatible endpoint: OPENAI_BASE_URL (e.g. a local Ollama http://host.docker.internal:11434/v1),
          OPENAI_MODEL, optional OPENAI_API_KEY (read from env / Key Vault, never logged)
A provider that fails is skipped for LLM_PROVIDER_COOLDOWN seconds (circuit breaker) and the next one is tried.
If none answers, LLMError(LLM_UNAVAILABLE) is raised and every agent falls back to its deterministic rules and
flags `fallback: true` - an AI answer is never faked.
Adds the llm.call span (provider, deployment, tokens - never prompt text), sh.llm.tokens / sh.llm.errors metrics,
a per-request token cap and a daily token budget."""
import os
import threading
import time
from datetime import date

from azure.identity import DefaultAzureCredential, get_bearer_token_provider
from langchain_openai import AzureChatOpenAI

from shcommon.errors import AppError
from shcommon.logging import log
from shcommon.telemetry import inc, observe, tracer

MAX_TOKENS = int(os.environ.get("MAX_TOKENS_PER_REQUEST", "1500"))
DAILY_BUDGET = int(os.environ.get("DAILY_TOKEN_BUDGET", "400000"))
DEPLOYMENT = os.environ.get("CHAT_DEPLOYMENT", "chat")


class LLMError(AppError):
    status, code = 503, "LLM_UNAVAILABLE"


_usage = {"day": date.today(), "tokens": 0}
_lock = threading.Lock()
_models: dict[str, object] = {}
COOLDOWN = int(os.environ.get("LLM_PROVIDER_COOLDOWN", "60"))
_state: dict[str, dict] = {}  # provider -> {down_until, last_error, last_ok}


def providers() -> list[str]:
    """Configured providers, in fallback order."""
    out = []
    for p in [x.strip() for x in os.environ.get("LLM_PROVIDERS", "azure").split(",") if x.strip()]:
        if (p == "azure" and os.environ.get("AOAI_ENDPOINT")) or (p == "openai" and os.environ.get("OPENAI_BASE_URL")):
            out.append(p)
    return out


def _token_provider():
    static = os.environ.get("LOCAL_AOAI_TOKEN", "")  # local development only
    if static:
        return lambda: static
    cred = DefaultAzureCredential(managed_identity_client_id=os.environ.get("AZURE_CLIENT_ID") or None)
    return get_bearer_token_provider(cred, "https://cognitiveservices.azure.com/.default")


def chat_model(provider: str = "azure"):
    if provider not in _models:
        if provider == "azure":
            endpoint = os.environ.get("AOAI_ENDPOINT", "")
            if not endpoint:
                raise LLMError("AOAI_ENDPOINT not configured", "CONFIG_ERROR")
            effort = os.environ.get("CHAT_REASONING_EFFORT", "minimal")  # gpt-5 family reasoning models
            kw = {"reasoning_effort": effort} if effort else {"temperature": 0.1}
            _models[provider] = AzureChatOpenAI(azure_endpoint=endpoint, azure_deployment=DEPLOYMENT, api_version="2025-04-01-preview",
                                                azure_ad_token_provider=_token_provider(), max_tokens=MAX_TOKENS, max_retries=1,
                                                timeout=45, **kw)
        elif provider == "openai":
            from langchain_openai import ChatOpenAI
            _models[provider] = ChatOpenAI(base_url=os.environ["OPENAI_BASE_URL"], model=os.environ.get("OPENAI_MODEL", "llama3.2"),
                                           api_key=os.environ.get("OPENAI_API_KEY") or "not-needed", max_tokens=MAX_TOKENS,
                                           temperature=0.1, max_retries=1, timeout=60)
        else:
            raise LLMError(f"Unknown LLM provider {provider}", "CONFIG_ERROR")
    return _models[provider]


def status() -> dict:
    """Provider health for operators (no secrets): configured chain, circuit state, last error class."""
    now = time.time()
    return {"chain": providers(), "providers": {p: {"available": _state.get(p, {}).get("down_until", 0) <= now,
                                                    "last_ok": _state.get(p, {}).get("last_ok"),
                                                    "last_error": _state.get(p, {}).get("last_error")} for p in providers()}}


def status_embeddings() -> dict:
    st = _state.get("embeddings", {})
    on = bool(os.environ.get("EMBED_DEPLOYMENT") and os.environ.get("AOAI_ENDPOINT"))
    return {"configured": on, "available": on and st.get("down_until", 0) <= time.time(), "last_error": st.get("last_error"),
            "fallback": "keyword-only retrieval"}


def probe() -> dict:
    """Active health check: a tiny completion against every configured provider (bypasses the circuit)."""
    res = {}
    for p in providers():
        t0 = time.perf_counter()
        try:
            chat_model(p).invoke([("user", "Reply with OK.")])
            _state.setdefault(p, {}).update(last_ok=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), down_until=0, last_error=None)
            res[p] = {"ok": True, "ms": round((time.perf_counter() - t0) * 1000)}
        except Exception as exc:
            _state.setdefault(p, {}).update(last_error=_classify(exc), down_until=time.time() + COOLDOWN)
            res[p] = {"ok": False, "error": _classify(exc)}
    return {"chain": providers(), "probe": res}


def _budget_check(agent: str) -> None:
    with _lock:
        if _usage["day"] != date.today():
            _usage.update(day=date.today(), tokens=0)
        if _usage["tokens"] >= DAILY_BUDGET:
            inc("sh.llm.errors", code="budget", agent=agent)
            raise LLMError("Daily token budget reached", "LLM_RATE_LIMIT")


def _record(agent: str, usage: dict | None) -> None:
    if not usage:
        return
    tin, tout = usage.get("input_tokens", 0), usage.get("output_tokens", 0)
    inc("sh.llm.tokens", tin, deployment=DEPLOYMENT, kind="prompt", agent=agent)
    inc("sh.llm.tokens", tout, deployment=DEPLOYMENT, kind="completion", agent=agent)
    with _lock:
        _usage["tokens"] += tin + tout


def _classify(exc: Exception) -> str:
    s = f"{type(exc).__name__} {exc}"
    if "429" in s or "RateLimit" in s:
        return "429"
    if "Timeout" in s:
        return "timeout"
    if "content_filter" in s or "ResponsibleAIPolicyViolation" in s:
        return "filter"
    if "DeploymentNotFound" in s or "404" in s:
        return "deployment_not_found"
    return "error"


def _call(provider: str, agent: str, messages: list, schema):
    model = chat_model(provider)
    if schema is not None:
        out = model.with_structured_output(schema, include_raw=True, method="json_schema").invoke(messages)
        raw, parsed = out["raw"], out["parsed"]
        if parsed is None:
            raise LLMError("Model returned unparseable output", "LLM_PARSE_ERROR")
    else:
        raw = model.invoke(messages)
        parsed = raw.content
    return raw, parsed


def invoke(agent: str, messages: list, schema=None):
    """Call the first healthy provider; with `schema` (a Pydantic model) returns the parsed object."""
    _budget_check(agent)
    chain = providers()
    if not chain:
        inc("sh.llm.errors", code="not_configured", agent=agent)
        raise LLMError("No AI model provider is configured", "LLM_UNAVAILABLE")
    errors = []
    for provider in chain:
        st = _state.setdefault(provider, {})
        if st.get("down_until", 0) > time.time():
            errors.append(f"{provider}:circuit_open")
            continue
        with tracer.start_as_current_span("llm.call") as span:
            span.set_attribute("provider", provider)
            span.set_attribute("deployment", DEPLOYMENT if provider == "azure" else os.environ.get("OPENAI_MODEL", ""))
            span.set_attribute("agent", agent)
            t0 = time.perf_counter()
            try:
                raw, parsed = _call(provider, agent, messages, schema)
                usage = getattr(raw, "usage_metadata", None) or {}
                _record(agent, usage)
                span.set_attribute("tokens_in", usage.get("input_tokens", 0))
                span.set_attribute("tokens_out", usage.get("output_tokens", 0))
                observe("sh.llm.latency_ms", (time.perf_counter() - t0) * 1000, deployment=DEPLOYMENT, provider=provider)
                st.update(last_ok=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), last_error=None, down_until=0)
                if provider != chain[0]:
                    log("llm.provider_fallback", 30, agent=agent, resource=provider)
                return parsed
            except LLMError as exc:
                if exc.code == "LLM_PARSE_ERROR":
                    raise
                errors.append(f"{provider}:{exc.code}")
            except Exception as exc:
                code = _classify(exc)
                inc("sh.llm.errors", code=code, agent=agent, provider=provider)
                span.record_exception(exc)
                log("llm.error", 40, error_code="LLM_RATE_LIMIT" if code == "429" else "LLM_TIMEOUT" if code == "timeout" else "LLM_ERROR",
                    agent=agent, reason=code, resource=provider)
                # rate limits clear quickly; hard failures (DNS, auth, deleted deployment) keep the circuit open longer
                st.update(last_error=code, down_until=time.time() + (10 if code == "429" else COOLDOWN))
                errors.append(f"{provider}:{code}")
    raise LLMError(f"AI model unavailable ({', '.join(errors)})", "LLM_UNAVAILABLE")


_emb = None


def embed(text: str) -> list[float] | None:
    """Query embedding for hybrid search (EMBED_DEPLOYMENT); None when not configured or failing."""
    global _emb
    dep = os.environ.get("EMBED_DEPLOYMENT", "")
    st = _state.setdefault("embeddings", {})
    if not dep or not os.environ.get("AOAI_ENDPOINT") or st.get("down_until", 0) > time.time():
        return None  # keyword-only search (or the local KB) is the backup
    try:
        if _emb is None:
            from langchain_openai import AzureOpenAIEmbeddings
            _emb = AzureOpenAIEmbeddings(azure_endpoint=os.environ["AOAI_ENDPOINT"], azure_deployment=dep, api_version="2024-10-21",
                                         azure_ad_token_provider=_token_provider())
        return _emb.embed_query(text[:2000])
    except Exception as exc:
        inc("sh.llm.errors", code=_classify(exc), agent="embeddings")
        st.update(last_error=_classify(exc), down_until=time.time() + COOLDOWN)
        return None
