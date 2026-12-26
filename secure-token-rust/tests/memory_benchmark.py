"""Measure retrieval and preparation on a declared, generated dataset. Prints one JSON report.

The embedding server is a fixture (hashed words, 256 dimensions), so recall says how the service filters,
ranks and packs. It says nothing about the quality of a real embedding model. Use a release build:
ST_TEST_BIN=target/release python tests/memory_benchmark.py
"""
from concurrent.futures import ThreadPoolExecutor
import json
import os
import platform
import random
import statistics
import subprocess
import time

from console_flow import Client
import memory_flow
from memory_flow import DIMENSIONS, Model, ask, build, embed, indexed, run

NAMES = ["billing", "refund", "invoice", "ledger", "export", "import", "search", "mailer", "webhook", "session", "profile", "catalog", "basket", "coupon", "shipping", "tax",
         "quota", "backup", "archive", "report", "alert", "metrics", "gateway", "scheduler", "uploader"]
ASPECTS = ["retry", "timeout", "batch", "concurrency", "retention", "cooldown", "payload", "queue", "cache", "burst"]
K = (1, 5, 10)


def spread(values):
    ordered = sorted(values)
    at = lambda q: round(ordered[min(len(ordered) - 1, int(q * len(ordered)))], 1)
    return {"p50": at(0.5), "p95": at(0.95), "samples": len(ordered)}


def measure(w):
    build(w)
    draw = random.Random(7)
    pairs = [(n, a) for n in NAMES for a in ASPECTS]
    draw.shuffle(pairs)
    known, unknown = pairs[:200], pairs[200:240]
    text = lambda n, a, value: f"The {n} {a} limit is {value}. It was agreed for the {n} service after load tests of the {a} path."
    team = lambda who, team_id, n, a, value: who.ok("POST", f"{w.p}/documents", {"scope": "team", "team_id": team_id, "kind": "note", "title": f"{n} {a}", "body": text(n, a, value)})
    begun = time.monotonic()
    answers = {}

    def fill(item):
        i, (n, a) = item
        # The other team keeps a rival statement about every topic, so a leak would look like an answer.
        team(w.cy_web, w.front, n, a, f"foreign{i}")
        value = f"value{i}"
        if i % 4 == 0:
            made = w.bob_web.ok("POST", f"{w.p}/documents", {"scope": "group", "group_id": w.group, "kind": "note", "title": f"{n} {a}", "body": text(n, a, value)})
        elif i % 4 == 1:
            made = w.bob_web.ok("POST", f"{w.p}/documents", {"scope": "individual", "kind": "note", "title": f"{n} {a}", "body": text(n, a, value)})
        else:
            made = team(w.bob_web, w.back, n, a, f"outdated{i}" if i % 4 == 2 else value)
            if i % 4 == 2:
                w.bob_web.ok("POST", f"/api/documents/{made['id']}/versions", {"expected": 1, "title": f"{n} {a}", "body": text(n, a, value)})
        answers[(n, a)] = value

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(fill, enumerate(known)))
    written = time.monotonic() - begun
    indexed(w)
    bulk = time.monotonic() - begun
    lag = []
    for i in range(10):
        made = w.bob_web.ok("POST", f"{w.p}/documents", {"scope": "individual", "kind": "note", "title": f"lag {i}", "body": f"lagcheck{i}"})
        start = time.monotonic()
        while w.sql(f"SELECT state FROM memory_jobs WHERE subject='{made['id']}'") != "ready":
            time.sleep(0.02)
        lag.append((time.monotonic() - start) * 1000)

    choice = {"team_id": w.back, "group_id": w.group, "individual": True}
    hits, leaked, stale, naive = dict.fromkeys(K, 0), 0, 0, 0
    rest = Client(w.env["ST_TEST_QDRANT_HTTP"])
    allowed = {f"team:{w.back}", f"group:{w.group}", f"user:{w.bob.id}", f"individual:{w.bob.id}"}
    for n, a in known:
        question = f"What is the {n} {a} limit?"
        found = [m["text"] for m in w.bob_web.ok("POST", f"{w.p}/scoped-search", {"query": question, **choice})["matches"]]
        for k in K:
            hits[k] += any(f"is {answers[(n, a)]}." in t for t in found[:k])
        leaked += any("foreign" in t for t in found)
        stale += any("outdated" in t for t in found)
        # What filtering after a top-1 vector search would have lost.
        top = rest.ok("POST", "/collections/scoped_memory/points/search", {"vector": embed(question), "limit": 1, "with_payload": True})["result"]
        naive += not top or top[0]["payload"]["audience"] not in allowed

    # The same questions through the gateway: what the model received.
    supported, packets, chat_leaks, unsupported = 0, [], 0, 0
    base = Client(w.base, w.bob.key).send("POST", "/v1/chat/completions", {"model": "coder", "max_tokens": 16, "messages": [{"role": "user", "content": "warm up"}]})
    assert base[0] == 200
    calls = len(Model.embedded)
    for n, a in known[:100]:
        raw = ask(w.bob, w, f"What is the {n} {a} limit?", group=w.group)[3]["raw"]
        supported += f"is {answers[(n, a)]}." in raw
        chat_leaks += "foreign" in raw or "outdated" in raw
        packets.append(len(raw.encode()))
    first = len(Model.embedded) - calls
    for n, a in known[:100]:
        ask(w.bob, w, f"What is the {n} {a} limit?", group=w.group)
    again = len(Model.embedded) - calls - first
    for n, a in unknown:
        evidence = ask(w.bob, w, f"What is the {n} {a} limit?", group=w.group)[3]
        unsupported += not evidence["evidence"]

    prepared = "SELECT extract(epoch FROM ((s.stages->-1->>'at')::timestamptz-(s.stages->0->>'at')::timestamptz))*1000 FROM context_manifests s WHERE created_at>=now()-interval '{} seconds'"
    ms = {}
    for users in (1, 8):
        w.sql("DELETE FROM context_manifests")

        def one(i):
            n, a = known[i % 200]
            headers = {"x-team-id": w.back, "x-project-id": w.project, "x-group-id": w.group}
            start = time.monotonic()
            status = Client(w.base, w.bob.key).send("POST", "/v1/chat/completions", {"model": "coder", "max_tokens": 16,
                            "messages": [{"role": "user", "content": f"Round {users}: explain the {n} {a} limit"}]}, headers)[0]
            assert status == 200
            return (time.monotonic() - start) * 1000
        with ThreadPoolExecutor(users) as pool:
            whole = list(pool.map(one, range(200)))
        ms[f"{users} at a time"] = {"preparation_ms": spread([float(x) for x in w.sql(prepared.format(600)).split()]), "whole_request_ms": spread(whole)}

    slip, delay = 0, []
    for _ in range(20):
        w.member(w.group, w.bob, False)
        start = time.monotonic()
        slip += ask(w.bob, w, "What is the limit?", group=w.group)[0] != 403
        delay.append((time.monotonic() - start) * 1000)
        w.member(w.group, w.bob)
    cpu = next((l.split(":", 1)[1].strip() for l in open("/proc/cpuinfo", encoding="utf8") if l.startswith("model name")), platform.processor())
    print("REPORT " + json.dumps({
        "dataset": {"seed": 7, "documents": int(w.sql("SELECT count(*) FROM memory_documents")), "versions": int(w.sql("SELECT count(*) FROM memory_versions")),
                    "readable_by_the_asker": 210, "answerable_questions": 200, "unanswerable_questions": 40},
        "machine": {"cpu": cpu, "threads": os.cpu_count(), "note": "model, embedding server, stores and client share this machine"},
        "settings": {"embedding": f"fixture, hashed words, {DIMENSIONS} dimensions", "context_budget_bytes": 4096, "binary": os.environ.get("ST_TEST_BIN", "target/debug")},
        "search": {**{f"recall_at_{k}": hits[k] / 200 for k in K}, "with_text_of_another_team": leaked, "with_superseded_text": stale, "top_1_then_filter_would_miss": naive},
        "sent_to_the_model": {"answer_present": f"{supported} of 100", "with_foreign_or_superseded_text": chat_leaks, "unanswerable_with_no_evidence_sent": f"{unsupported} of 40",
                              "context_bytes": {"median": statistics.median(packets), "largest": max(packets)}, "context_tokens_estimated_median": round(statistics.median(packets) / 4),
                              "embedding_calls_first_time": f"{first} for 100", "embedding_calls_repeated_within_a_minute": f"{again} for 100"},
        "latency": ms, "indexing": {"write_seconds": round(written, 1), "all_ready_after_seconds": round(bulk, 1), "single_document_ms": spread(lag)},
        "revocation": {"requests_allowed_after_removal": f"{slip} of 20", "time_to_refusal_ms": spread(delay)}}, indent=1))


if __name__ == "__main__":
    memory_flow.PAUSE = 0.01  # a release build outruns the slower reset that the checks use
    run(measure)
