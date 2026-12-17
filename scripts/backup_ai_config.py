"""Back up everything needed to rebuild the AI layer on any provider, independent of Azure AI Foundry:
agent cards (skills, roles, autonomy) read live from each running agent, the Foundry-hosted billing agent definition
(instructions + tool schema), the model/provider settings (variable NAMES only - never values), the AI Search index
schema and the knowledge-base passages it is built from.
Output: agents/config/ai-backup.json (version-controlled). Usage (local stack running):
  python scripts/backup_ai_config.py
Restore: the KB/index -> python data/kb/index_kb.py; Foundry agent -> python scripts/create_foundry_agent.py;
models -> set LLM_PROVIDERS / AOAI_ENDPOINT / OPENAI_BASE_URL (see agents/agentkit/llm.py)."""
import ast
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AGENTS = ["orchestrator", "concierge", "triage", "clinical-docs", "lab-results", "pharmacy-safety", "billing-insurance", "operations"]


def card(name: str) -> dict:
    """Agent card served by the running agent itself (A2A /.well-known/agent-card.json)."""
    code = f"import urllib.request,sys;sys.stdout.write(urllib.request.urlopen('http://{name}:8000/.well-known/agent-card.json',timeout=10).read().decode())"
    r = subprocess.run(["docker", "compose", "exec", "-T", "orchestrator", "python", "-c", code], capture_output=True, text=True, cwd=ROOT)
    return json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else {"error": r.stderr.strip()[-200:]}


def const(path: Path, name: str):
    """Read a literal constant (e.g. INSTRUCTIONS) from a script without executing it."""
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == name for t in node.targets):
            return ast.literal_eval(node.value)
    return None


def main():
    foundry = ROOT / "scripts/create_foundry_agent.py"
    out = {
        "exported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "agent_cards": {a: card(a) for a in AGENTS},
        "foundry_agents": [{"name": const(foundry, "NAME"), "model_deployment": "chat", "instructions": const(foundry, "INSTRUCTIONS"),
                            "tools": [{"type": "function", "name": "get_invoice", "description": "Fetch an itemised invoice by id",
                                       "parameters": {"type": "object", "properties": {"invoice_id": {"type": "string"}},
                                                      "required": ["invoice_id"]}}],
                            "rebuild": "python scripts/create_foundry_agent.py"}],
        "model_providers": {"order_env": "LLM_PROVIDERS", "azure": ["AOAI_ENDPOINT", "CHAT_DEPLOYMENT", "CHAT_REASONING_EFFORT", "EMBED_DEPLOYMENT"],
                            "openai_compatible": ["OPENAI_BASE_URL", "OPENAI_MODEL", "OPENAI_API_KEY"],
                            "limits": ["MAX_TOKENS_PER_REQUEST", "DAILY_TOKEN_BUDGET", "LLM_PROVIDER_COOLDOWN"],
                            "deployed_on_azure_before_2026-12-17": {"account": "foundry-yashraj-codeguard", "chat": "gpt-5-nano 2025-08-07",
                                                                     "embed": "text-embedding-3-small (1536)"}},
        "prompts_and_tools_source": "Agent system prompts and MCP tool allow-lists are version-controlled in agents/<agent>/agent.py "
                                    "and agents/agentkit (guardrails.py, mcp.py); this file holds the runtime contract.",
        "retrieval": {"index_name": "kb", "schema_source": "data/kb/index_kb.py", "semantic_config": "kb-semantic",
                      "vector": {"field": "contentVector", "dimensions": 1536, "algorithm": "hnsw"},
                      "local_fallback": "agents/agentkit/rag.py local_retrieve() over data/kb/knowledge_base.json (BM25)"},
        "knowledge_base": json.loads((ROOT / "data/kb/knowledge_base.json").read_text(encoding="utf-8")),
    }
    dest = ROOT / "agents/config/ai-backup.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")
    ok = sum(1 for c in out["agent_cards"].values() if "error" not in c)
    print(f"wrote {dest.relative_to(ROOT)}: {ok}/{len(AGENTS)} agent cards, {len(out['knowledge_base'])} KB passages")


if __name__ == "__main__":
    main()
