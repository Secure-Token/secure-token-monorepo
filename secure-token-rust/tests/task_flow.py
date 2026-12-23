"""No paid services. The HTTP fixture records what each model alias received."""
import json
import time
from urllib.error import HTTPError
from uuid import uuid4


def exercise(call, base, owner, upstream, received):
    assert 'id="runAgent"' in call(base,None,"/")[0]
    assert "/api/tasks/{id}/reuse" in call(base,None,"/openapi.json")[0]["paths"]
    def api(path, body=None, key=owner, method=None):
        return call(base, key, "/api/" + path, body, method=method)[0]

    def refused(status, path, body=None, key=owner):
        try:
            api(path, body, key)
        except HTTPError as error:
            assert error.code == status, (error.code, path, error.read())
        else:
            raise AssertionError(path + " unexpectedly succeeded")

    for alias in ("build", "continue"):
        api("admin/models", dict(alias=alias, name=alias, upstream_model=alias, base_url=upstream+"/v1",
                                 quality=0.9, priority=1, cost_per_million=1200))
    p = api("projects", dict(team_id=str(uuid4()), name="Exports", commit="a"*40))["id"]
    c = api("contracts", dict(project_id=p, requirements="Improve the exporter",
                              criteria=["Preserve ordering", "Document the change"]))
    api(f"contracts/{c['id']}/1/approve", {"hash": c["body_hash"]})
    uid = str(uuid4())
    api("admin/members", dict(id=uid, role="reviewer"))
    reviewer = api("keys", {"user_id":uid})["key"]
    config = dict(project_id=p, contract_id=c["id"], contract_version=1, token_limit=5000, max_attempts=3)
    run = dict(version=0, model="build", agent="engineer", max_tokens=64, memory_bytes=0)
    path = "tasks/" + api("tasks", config)["id"]
    refused(404, path, key=reviewer)
    api(f"projects/{p}/members/{uid}", {}, method="PUT")
    t = api(path+"/run", run)
    assert t["state"] == "verify" and t["spent"] == 10 and t["artifact"] == "example", t
    refused(409, path+"/run", run)
    v = dict(version=1, artifact_hash=t["artifact_hash"], checks=[True, True], evidence="Both criteria reviewed")
    refused(403, path+"/verify", v)
    refused(400, path+"/verify", dict(v, checks=[True]), reviewer)
    refused(409, path+"/verify", dict(v, artifact_hash="obsolete"), reviewer)
    decision = dict(version=1, artifact_hash=t["artifact_hash"], decision="accept", reason="Meets requirement")
    refused(409, path+"/decide", decision)
    assert api(path+"/verify", v, reviewer)["state"] == "review"
    refused(400, path+"/decide", dict(decision, decision="revise", share_note="unsafe early note"))
    assert api(path+"/decide", dict(decision, decision="revise", reason="revise ordering"))["state"] == "revision"
    t = api(path+"/run", dict(run, version=1))
    assert t["spent"] == 20 and t["cost_micro"] == 24000 and t["artifact"] == "revised stable export"
    assert t["history"][1]["prior_evidence"]["checks"] == [True,True]
    refused(409, path+"/verify", v, reviewer)
    api(path+"/verify", dict(v, version=2, artifact_hash=t["artifact_hash"]), reviewer)
    note = "tie_rule_73 preserve order of equal timestamps"
    accepted = dict(decision, version=2, artifact_hash=t["artifact_hash"], share_note=note)
    refused(403, path+"/decide", accepted, reviewer)
    t = api(path+"/decide", accepted)
    assert t["state"] == "accepted"
    refused(409, path+"/decide", accepted)
    for _ in range(15):
        t = api(path, key=reviewer)
        if t["publication"] == "published":
            break
        time.sleep(0.5)
    assert t["publication"] == "published", t
    query = dict(collection="context", query="tie_rule_73")
    hits = api(f"projects/{p}/memory/search", query, reviewer)["matches"]
    assert len(hits) == 1 and hits[0]["text"] == note and t["id"] in hits[0]["path"]
    print("PASS independent verification, stale version denial, revision accounting, consent and publication")
    # Use a separate key to avoid the per-key rate cap.
    key = api("keys", {})["key"]
    private = "tasks/" + api("tasks", config, key)["id"]
    t = api(private+"/run", dict(run, model="continue", memory_bytes=3000), key)
    assert received[-1]["model"] == "continue" and note in json.dumps(received[-1])
    assert t["history"][0]["memory_ids"] == [hits[0]["id"]]
    api(private+"/verify", v, reviewer)
    assert api(private+"/decide", decision, key)["publication"] == "private"
    low = "tasks/" + api("tasks", dict(config, token_limit=80), key)["id"]
    n = len(received)
    refused(402, low+"/run", run, key)
    assert len(received) == n and api(low, key=key)["state"] == "ready"
    cheap = "tasks/" + api("tasks", dict(config, cost_limit_micro=500), key)["id"]
    refused(402, cheap+"/run", run, key)
    assert len(received) == n
    reused = api(cheap+"/reuse", {"source_id":private.split("/")[-1]}, key)
    assert reused["spent"] == 0 and reused["state"] == "verify" and reused["artifact"] == "example"
    assert len(received) == n
    refused(409, cheap+"/reuse", {"source_id":private.split("/")[-1]}, key)
    failed = api(cheap+"/verify", dict(v, checks=[False, True], evidence="Missing order constraint"), reviewer)
    assert failed["state"] == "revision"
    refused(409, cheap+"/decide", decision, key)
    print("PASS cost cap, zero-call reuse, failure blocks acceptance and duplicate replay denial")
    stale = "tasks/" + api("tasks", config, key)["id"]
    api(f"projects/{p}/commit", dict(expected="a"*40, commit="b"*40), key, "PUT")
    refused(409, stale+"/run", run, key)
    assert not api(f"projects/{p}/memory/search", query, reviewer)["matches"]
    print("PASS cross-alias handoff, private acceptance, preflight budget denial and commit isolation")
