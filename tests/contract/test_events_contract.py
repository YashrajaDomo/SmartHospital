"""Event contract tests over events/subscriptions.json (the catalogue every service shares):
- every event type validates as an envelope built by shcommon.events,
- every event type has exactly one producing service (add_event call) and at least one subscriber,
- every subscription is backed by a consumer handler in the subscribing service/agent, and vice versa,
- event payloads carry identifiers only (no names / contact details / clinical free text)."""
import ast
import json
from pathlib import Path

import pytest

from shcommon import events

ROOT = Path(__file__).resolve().parents[2]
CATALOG = json.loads((ROOT / "events" / "subscriptions.json").read_text())
TYPES = sorted({t for ts in CATALOG["topics"].values() for t in ts})
PII_KEYS = {"name", "first_name", "last_name", "phone", "email", "address", "complaints", "diagnosis", "notes", "content"}


def _sources():
    for f in sorted((ROOT / "services").glob("*/app/main.py")):
        yield f.parts[-3].replace("_", "-"), f
    for f in sorted((ROOT / "agents").glob("*/agent.py")):
        yield f.parts[-2].replace("_", "-"), f


def _dict_keys(node):
    return [k.value for k in node.keys if isinstance(k, ast.Constant)] if isinstance(node, ast.Dict) else []


def _scan():
    producers, consumers, payloads = {}, {}, {}
    for name, f in _sources():
        tree = ast.parse(f.read_text(encoding="utf-8"))
        for n in ast.walk(tree):
            if isinstance(n, ast.Call) and getattr(n.func, "id", getattr(n.func, "attr", "")) == "add_event" \
                    and len(n.args) >= 3 and isinstance(n.args[1], ast.Constant):
                producers.setdefault(n.args[1].value, set()).add(name)
                payloads.setdefault(n.args[1].value, set()).update(_dict_keys(n.args[2]))
            if isinstance(n, ast.keyword) and n.arg == "consumers":
                consumers.setdefault(name, set()).update(_dict_keys(n.value))
            if isinstance(n, ast.Assign) and any(getattr(t, "id", "") == "CONSUMERS" for t in n.targets):
                consumers.setdefault(name, set()).update(_dict_keys(n.value))
    return producers, consumers, payloads


PRODUCERS, CONSUMERS, PAYLOADS = _scan()


@pytest.mark.parametrize("etype", TYPES)
def test_sample_envelope_validates(etype):
    data = {k: "X-1" for k in PAYLOADS.get(etype, {"id"})}
    env = events.envelope(etype, data, patient_id="P-1001")
    assert events.validate_envelope(json.dumps(env))["event_type"] == etype
    assert events.TOPIC_OF[etype] in CATALOG["topics"]


@pytest.mark.parametrize("etype", TYPES)
def test_one_producer_and_at_least_one_subscriber(etype):
    assert len(PRODUCERS.get(etype, ())) == 1, f"{etype} producers: {PRODUCERS.get(etype)}"
    subs = [s for s in CATALOG["subscriptions"] if etype in s["types"]]
    assert subs, f"{etype} has no subscriber"
    assert all(s["topic"] == events.TOPIC_OF[etype] for s in subs), "subscription on the wrong topic"


def test_no_uncatalogued_events_are_produced():
    assert set(PRODUCERS) <= set(TYPES), set(PRODUCERS) - set(TYPES)


@pytest.mark.parametrize("sub", CATALOG["subscriptions"], ids=lambda s: f"{s['name']}:{s['topic']}")
def test_subscription_has_consumer_handler(sub):
    assert set(sub["types"]) <= CONSUMERS.get(sub["name"], set()), \
        f"{sub['name']} subscribes to {sub['types']} but handles {CONSUMERS.get(sub['name'])}"


@pytest.mark.parametrize("name", sorted(CONSUMERS))
def test_consumer_handlers_are_subscribed(name):
    subscribed = {t for s in CATALOG["subscriptions"] if s["name"] == name for t in s["types"]}
    assert CONSUMERS[name] <= subscribed, f"{name} handles unsubscribed types {CONSUMERS[name] - subscribed}"


@pytest.mark.parametrize("etype", TYPES)
def test_payload_has_identifiers_only(etype):
    assert not (PAYLOADS.get(etype, set()) & PII_KEYS), PAYLOADS[etype] & PII_KEYS
