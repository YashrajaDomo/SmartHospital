"""RAG over the Azure AI Search knowledge base (hospital FAQ, policies, triage protocol, drug and lab
reference, tariff and claim rules - all synthetic). Hybrid retrieval: BM25 + vector (text-embedding-3-small)
re-ranked by the semantic ranker. Every passage carries
its source id for citations."""
import json
import math
import os
import re
import time
from pathlib import Path

from azure.identity import DefaultAzureCredential

from shcommon.logging import log
from shcommon.telemetry import inc, observe, tracer

ENDPOINT = os.environ.get("SEARCH_ENDPOINT", "")
INDEX = os.environ.get("SEARCH_INDEX", "kb")
_client = None
# Fallback corpus: the same version-controlled passages that are indexed into AI Search (data/kb/knowledge_base.json).
KB_LOCAL = Path(os.environ.get("KB_LOCAL_PATH", "/app/kb/knowledge_base.json"))
_local: list[dict] | None = None
# Circuit breaker: after a Search failure, use the local KB for RAG_COOLDOWN seconds instead of retrying every request.
COOLDOWN = int(os.environ.get("RAG_COOLDOWN", os.environ.get("LLM_PROVIDER_COOLDOWN", "60")))
_down_until = 0.0
_TOK = re.compile(r"[a-z0-9]+")
_STOP = set("a an the is are was of to in on for and or with at by from my i you your do does can what when how where".split())


def _terms(text: str) -> list[str]:
    return [t for t in _TOK.findall(text.lower()) if t not in _STOP and len(t) > 1]


def local_retrieve(query: str, category: str | None, k: int) -> list[dict]:
    """BM25 keyword retrieval over the local copy of the knowledge base (used when AI Search is unavailable)."""
    global _local
    if _local is None:
        _local = json.loads(KB_LOCAL.read_text(encoding="utf-8")) if KB_LOCAL.exists() else []
        for d in _local:
            d["_terms"] = _terms(f"{d['title']} {d['title']} {d['content']}")
    docs = [d for d in _local if not category or d["category"] == category]
    q = set(_terms(query))
    if not docs or not q:
        return []
    avg = sum(len(d["_terms"]) for d in docs) / len(docs)
    n = len(docs)
    scored = []
    for d in docs:
        tf = {t: d["_terms"].count(t) for t in q}
        score = 0.0
        for t, f in tf.items():
            if f:
                df = sum(1 for x in docs if t in x["_terms"])
                idf = math.log(1 + (n - df + 0.5) / (df + 0.5))
                score += idf * f * 2.2 / (f + 1.2 * (0.25 + 0.75 * len(d["_terms"]) / avg))
        if score > 0:
            scored.append((score, d))
    return [{"source_id": d["source_id"], "title": d["title"], "content": d["content"]}
            for _, d in sorted(scored, key=lambda x: -x[0])[:k]]


def _search_client():
    global _client
    if _client is None:
        from azure.core.credentials import AccessToken
        from azure.search.documents import SearchClient

        static = os.environ.get("SEARCH_AD_TOKEN", "")  # local development only
        if static:
            class _Static:
                def get_token(self, *a, **k):
                    return AccessToken(static, int(time.time()) + 3000)
            cred = _Static()
        else:
            cred = DefaultAzureCredential(managed_identity_client_id=os.environ.get("AZURE_CLIENT_ID") or None)
        _client = SearchClient(ENDPOINT, INDEX, cred)
    return _client


def status() -> dict:
    return {"primary": "azure-ai-search" if ENDPOINT else None, "primary_available": bool(ENDPOINT) and _down_until <= time.time(),
            "fallback": "local-kb" if KB_LOCAL.exists() else None}


def retrieve(query: str, category: str | None = None, k: int = 4, agent: str = "") -> list[dict]:
    global _down_until
    with tracer.start_as_current_span("rag.retrieve") as span:
        span.set_attribute("index", INDEX)
        span.set_attribute("k", k)
        t0 = time.perf_counter()
        hits = []
        try:
            if not ENDPOINT:
                raise RuntimeError("SEARCH_ENDPOINT not configured")
            if _down_until > time.time():
                raise RuntimeError("search circuit open")
            kw = {"top": k, "select": ["id", "source_id", "title", "category", "content"]}
            if category:
                kw["filter"] = f"category eq '{category}'"
            from agentkit.llm import embed

            vec = embed(query)
            if vec:  # hybrid: BM25 + vector, re-ranked by the semantic ranker
                from azure.search.documents.models import VectorizedQuery

                kw["vector_queries"] = [VectorizedQuery(vector=vec, k_nearest_neighbors=k, fields="contentVector")]
            span.set_attribute("mode", "hybrid" if vec else "keyword")
            try:
                res = _search_client().search(query, query_type="semantic", semantic_configuration_name="kb-semantic", **kw)
                hits = [dict(r) for r in res]
            except Exception:
                res = _search_client().search(query, **kw)
                hits = [dict(r) for r in res]
        except Exception as exc:
            if ENDPOINT and _down_until <= time.time():  # a real failure (not "not configured" / already open): open the circuit
                _down_until = time.time() + COOLDOWN
                log("rag.error", 40, error_code="DEP_UNAVAILABLE", agent=agent, reason=type(exc).__name__)
            hits = local_retrieve(query, category, k)  # same passages, keyword-ranked, still cited
            span.set_attribute("mode", "local-fallback")
            inc("sh.rag.fallback", agent=agent or "unknown")
        ms = (time.perf_counter() - t0) * 1000
        span.set_attribute("hits", len(hits))
        span.set_attribute("latency_ms", ms)
        observe("sh.rag.latency_ms", ms, agent=agent or "unknown")
        if not hits:
            inc("sh.rag.empty", agent=agent or "unknown")
        return [{"source": h["source_id"], "title": h["title"], "content": h["content"][:1500]} for h in hits]


def context_block(passages: list[dict]) -> str:
    return "\n\n".join(f"[{p['source']}] {p['title']}\n{p['content']}" for p in passages) or "(no reference passages found)"
