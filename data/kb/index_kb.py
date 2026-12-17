"""Build the RAG knowledge base in Azure AI Search (index 'kb'): BM25 + vector field + semantic config.
Each passage keeps its source_id for citations. Auth: Entra ID token of the deployer (no API keys).
Usage: SEARCH_ENDPOINT=... AOAI_ENDPOINT=... EMBED_DEPLOYMENT=embed python data/kb/index_kb.py"""
import json
import os
import subprocess
from pathlib import Path

import httpx

SEARCH = os.environ["SEARCH_ENDPOINT"].rstrip("/")
AOAI = os.environ.get("AOAI_ENDPOINT", "").rstrip("/")
EMBED = os.environ.get("EMBED_DEPLOYMENT", "embed")
INDEX = os.environ.get("SEARCH_INDEX", "kb")


def token(resource: str) -> str:
    return subprocess.check_output(["az", "account", "get-access-token", "--resource", resource, "--query", "accessToken",
                                    "-o", "tsv"], text=True, shell=os.name == "nt").strip()


def main():
    docs = json.loads((Path(__file__).parent / "knowledge_base.json").read_text(encoding="utf-8"))
    st = {"authorization": f"Bearer {token('https://search.azure.com')}", "content-type": "application/json"}
    schema = {
        "name": INDEX,
        "fields": [
            {"name": "id", "type": "Edm.String", "key": True, "filterable": True},
            {"name": "source_id", "type": "Edm.String", "filterable": True, "retrievable": True},
            {"name": "category", "type": "Edm.String", "filterable": True, "facetable": True},
            {"name": "title", "type": "Edm.String", "searchable": True},
            {"name": "content", "type": "Edm.String", "searchable": True, "analyzer": "en.microsoft"},
            {"name": "contentVector", "type": "Collection(Edm.Single)", "searchable": True, "dimensions": 1536,
             "vectorSearchProfile": "kb-hnsw", "retrievable": False},
        ],
        "vectorSearch": {"algorithms": [{"name": "hnsw", "kind": "hnsw"}],
                         "profiles": [{"name": "kb-hnsw", "algorithm": "hnsw"}]},
        "semantic": {"configurations": [{"name": "kb-semantic", "prioritizedFields": {
            "titleField": {"fieldName": "title"}, "prioritizedContentFields": [{"fieldName": "content"}]}}]},
    }
    r = httpx.put(f"{SEARCH}/indexes/{INDEX}?api-version=2024-07-01", headers=st, json=schema, timeout=60)
    r.raise_for_status()
    vectors = {}
    if AOAI:
        at = {"authorization": f"Bearer {token('https://cognitiveservices.azure.com')}", "content-type": "application/json"}
        r = httpx.post(f"{AOAI}/openai/deployments/{EMBED}/embeddings?api-version=2024-10-21", headers=at,
                       json={"input": [f"{d['title']}\n{d['content']}" for d in docs]}, timeout=120)
        r.raise_for_status()
        vectors = {i: e["embedding"] for i, e in enumerate(sorted(r.json()["data"], key=lambda x: x["index"]))}
    batch = [{"@search.action": "mergeOrUpload", "id": d["source_id"], **d, **({"contentVector": vectors[i]} if i in vectors else {})}
             for i, d in enumerate(docs)]
    r = httpx.post(f"{SEARCH}/indexes/{INDEX}/docs/index?api-version=2024-07-01", headers=st, json={"value": batch}, timeout=120)
    r.raise_for_status()
    ok = sum(1 for x in r.json()["value"] if x["status"])
    print(f"indexed {ok}/{len(docs)} passages into '{INDEX}' (vectors: {bool(vectors)})")


if __name__ == "__main__":
    main()
