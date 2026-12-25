"""Protected work: before and after comparison, automatic refunds, and every limit on them.

Uses the same disposable stack as console_flow.py.
"""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import threading
import time

from console_flow import COMMIT, Client, Upstream, invite, join, run

# What a small model really printed in Cline instead of calling the tool. It is not valid JSON.
PRINTED = ('To create the file, I will use the `editor` tool.\n{"name": "editor", "arguments": {"path": '
           '"c:\\Users\\X\\src\\hello.py", "new_text": "print("Hello from Secure-Token")"}}')
TOOLS = [{"type": "function", "function": {"name": "editor", "parameters": {"type": "object"}}}]
NO_FILE = {"exists": False, "hash": None, "matches": False}


def seen(text, matches=True):
    return {"exists": True, "hash": sha256(text.encode()).hexdigest(), "matches": matches}


def journey(base, owner_key, stranger_key, upstream, sql):
    owner = Client(base, owner_key).sign_in()
    policy = lambda **change: owner.ok("PUT", "/api/admin/policy", {**change, "reason": "Test run"})
    policy(rpm=5000)
    team = owner.ok("POST", "/api/teams", {"name": "Payments"})["id"]
    project, other = (owner.ok("POST", "/api/projects", {"name": n, "team_id": team, "commit": COMMIT})["id"] for n in ("Checkout", "Refunds"))
    owner.ok("POST", "/api/admin/models", {"alias": "fixture", "name": "Fixture host", "upstream_model": "fixture",
                                           "base_url": upstream + "/v1", "quality": 0.9, "priority": 1})
    asha, ben, ravi = (join(base, invite(owner, name, kind, team, project, 5000)) for name, kind in
                       (("Asha", "developer"), ("Ben", "developer"), ("Ravi", "reviewer")))
    web = asha.sign_in()
    review = ravi.sign_in()

    hello = {"project_id": project, "goal": "Create src/hello.py that prints a greeting", "folder": "BUSI",
             "checks": [{"kind": "exists", "path": "src\\hello.py"}, {"kind": "contains", "path": "src/hello.py", "text": "Hello"}],
             "before": [NO_FILE, NO_FILE]}
    start = lambda who=web, **change: who.ok("POST", "/api/work", {**hello, **change})["id"]
    finish = lambda work, *after, who=web: who.ok("POST", f"/api/work/{work}/finish", {"after": list(after)})
    wallet = lambda who=asha: int(sql(f"SELECT balance FROM accounts WHERE owner_id='{who.id}' AND kind='wallet'"))

    def ask(who=asha, stream=True, message=PRINTED, headers=None, **extra):
        """One ordinary IDE request: the person's key and nothing else."""
        Upstream.message = {"role": "assistant", "content": message} if isinstance(message, str) else message
        try:
            body = {"model": "fixture", "messages": [{"role": "user", "content": "Create src/hello.py"}], "max_tokens": 100, "tools": TOOLS, "stream": stream, **extra}
            status, _, sent = who.send("POST", "/v1/chat/completions", body, headers)
            assert status == 200, status
        finally:
            Upstream.message = None
        request = sent["x-request-id"]
        for _ in range(50):
            if sql(f"SELECT status FROM requests WHERE id='{request}'") != "pending":
                break
            time.sleep(0.1)
        return request
    field = lambda request, name: sql(f"SELECT {name} FROM requests WHERE id='{request}'")

    # Nothing changes for a person without open work
    outside = ask()
    assert field(outside, "contract_id") == "" == field(outside, "tool_outcome")

    # The whole journey: no project, contract or request ID anywhere
    full = wallet()
    work = start()
    inside = [ask(), ask(stream=False)]
    assert all(field(r, "project_id") == project and field(r, "contract_id") for r in inside)
    assert [field(r, "tool_outcome") for r in inside] == ["printed", "printed"]
    now = web.ok("GET", f"/api/work/{work}")
    assert now["requests"] == 2 and now["charged"] == 20 and now["covering"] and wallet() == full - 20
    done = finish(work, NO_FILE, NO_FILE)
    assert (done["state"], done["result"]["reason"], done["refunded"], done["result"]["model_seen_failing"]) == ("failed", "refunded", 20, True), done
    assert wallet() == full
    case = web.ok("GET", f"/api/claims/{done['claims'][0]['id']}/detail")
    assert case["state"] == "settled" and case["decision"]["automatic"] and case["ledger_event"]["amount"] == 10
    assert {e["origin"] for e in case["evidence"]} == {"developer_submitted", "computed"}
    web.refused(409, "POST", f"/api/work/{work}/finish", {"after": [NO_FILE, NO_FILE]})
    web.refused(409, "DELETE", f"/api/work/{work}")
    assert field(ask(), "contract_id") == "", "coverage must end with the work"
    print("PASS an IDE failure is covered, compared and refunded once without any ID")

    # Good work, partial work and nothing recorded
    work = start(); ask(message="done")
    before = wallet()
    done = finish(work, seen("print('Hello')"), seen("print('Hello')"))
    assert (done["state"], done["refunded"], done["claims"]) == ("passed", 0, []) and wallet() == before
    work = start(); ask(message="done")
    done = finish(work, seen("print()", False), seen("print()", False))
    assert (done["state"], done["result"]["passed"], done["refunded"]) == ("failed", 1, 5), done
    assert finish(start(), NO_FILE, NO_FILE)["result"]["reason"] == "no_requests"
    print("PASS good work keeps its charge, half-done work returns half and no request returns nothing")

    # Input rules
    bad = lambda **change: web.refused(400, "POST", "/api/work", {**hello, **change})
    bad(checks=[]), bad(goal=" "), bad(before=[NO_FILE]), bad(before=[seen("x"), seen("x")])
    one = lambda path: bad(checks=[{"kind": "exists", "path": path}], before=[NO_FILE])
    one("/etc/passwd"), one("C:\\x"), one("../x")
    bad(checks=[{"kind": "contains", "path": "a", "text": "sk-st-" + "a" * 64}], before=[NO_FILE])
    web.refused(404, "POST", "/api/work", {**hello, "project_id": other})
    Client(base, stranger_key).sign_in().refused(404, "POST", "/api/work", hello)

    # Isolation: one at a time, and only the owner's own requests
    work = start()
    web.refused(409, "POST", "/api/work", hello)
    for someone in (ben, ravi, owner):
        someone.refused(404, "GET", f"/api/work/{work}")
        someone.refused(409, "POST", f"/api/work/{work}/finish", {"after": [NO_FILE, NO_FILE]})
        someone.refused(409, "DELETE", f"/api/work/{work}")
    assert field(ask(ben), "contract_id") == ""
    owner.ok("PUT", f"/api/projects/{other}/members/{asha.id}")
    elsewhere = ask(headers={"x-team-id": team, "x-project-id": other, "x-commit-sha": COMMIT})
    assert field(elsewhere, "project_id") == other and field(elsewhere, "contract_id") == "", "headers for another project win"
    web.ok("DELETE", f"/api/work/{work}")
    assert web.ok("GET", f"/api/work/{work}")["state"] == "cancelled" and field(ask(), "contract_id") == ""
    work = start()
    sql(f"UPDATE protected_work SET opened_at=now()-interval '13 hours' WHERE id='{work}'")
    assert field(ask(), "contract_id") == "" and not web.ok("GET", f"/api/work/{work}")["covering"]
    web.ok("DELETE", f"/api/work/{work}")
    print("PASS input rules, one open work each, owner only, other projects, cancelling and expiry")

    # A reviewer decides when the person declined the edit, or when an administrator wants that
    work = start()
    ask(messages=[{"role": "user", "content": "Create it"}, {"role": "tool", "tool_call_id": "1", "content": "The user denied this operation."}])
    done = finish(work, NO_FILE, NO_FILE)
    assert (done["result"]["reason"], done["refunded"], done["claims"][0]["state"]) == ("edit_declined", 0, "review")
    finding = {"signals": {"tests": 1, "semantic": 0, "static_analysis": 0, "delta": 0, "confidence": 0.9, "build_failed": False, "critical_finding": False},
               "fault": "model", "rationale": "Compared the files."}
    claim = done["claims"][0]["id"]
    assert review.ok("GET", f"/api/claims/{claim}/detail")["can_review"]
    assert review.ok("POST", f"/api/claims/{claim}/review", finding)["credited"] == 10
    owner.refused(400, "PUT", "/api/admin/policy", {"auto_refund": "always", "reason": "x"})
    policy(auto_refund="off")
    work = start(); ask()
    assert finish(work, NO_FILE, NO_FILE)["claims"][0]["state"] == "review"
    policy(auto_refund="verified")
    work = start(); ask(message="Done, I created the file.")
    assert finish(work, NO_FILE, NO_FILE)["result"]["reason"] == "review"
    call = {"role": "assistant", "content": None, "tool_calls": [{"index": 0, "id": "1", "type": "function", "function": {"name": "editor", "arguments": "{}"}}]}
    work = start(); assert field(ask(message=call), "tool_outcome") == "called"
    assert finish(work, NO_FILE, NO_FILE)["result"]["reason"] == "review"
    work = start(); ask()
    assert finish(work, NO_FILE, NO_FILE)["refunded"] == 10
    policy(auto_refund="comparison")
    print("PASS declined edits and stricter modes go to a reviewer, who can pay them")

    # Limits
    spent = int(sql(f"SELECT sum(credited) FROM claims WHERE user_id='{asha.id}' AND decision @> '{{\"automatic\":true}}'"))
    policy(auto_refund_daily=spent + 10)
    work = start(); ask(), ask()
    done = finish(work, NO_FILE, NO_FILE)
    assert (done["result"]["reason"], done["refunded"], sorted(c["state"] for c in done["claims"])) == ("daily_limit", 10, ["review", "settled"]), done
    policy(auto_refund_daily=50000, projected_payout=10**9)
    work = start(); ask()
    done = finish(work, NO_FILE, NO_FILE)
    assert (done["result"]["reason"], done["refunded"], done["claims"][0]["state"]) == ("reserve_low", 0, "settlement_blocked")
    policy(projected_payout=0, claim_cap=4)
    assert review.ok("POST", f"/api/claims/{done['claims'][0]['id']}/review", finding)["credited"] == 4
    policy(claim_cap=50000, monthly_claim_cap=0)
    work = start(); ask()
    assert finish(work, NO_FILE, NO_FILE)["claims"][0]["state"] == "settlement_blocked"
    policy(monthly_claim_cap=100000)
    print("PASS daily limit, reserve, claim cap and monthly limit")

    # Races: no result while the AI runs, and a double click pays once
    work = start()
    Upstream.gate = threading.Event()
    with ThreadPoolExecutor(1) as pool:
        running = pool.submit(ask)
        for _ in range(50):
            if web.ok("GET", f"/api/work/{work}")["running"]:
                break
            time.sleep(0.1)
        web.refused(409, "POST", f"/api/work/{work}/finish", {"after": [NO_FILE, NO_FILE]})
        Upstream.gate.set()
        running.result()
    Upstream.gate = None
    before = wallet()
    with ThreadPoolExecutor(6) as pool:
        codes = sorted(r[0] for r in pool.map(lambda _: web.send("POST", f"/api/work/{work}/finish", {"after": [NO_FILE, NO_FILE]}), range(6)))
    assert codes == [200] + [409] * 5 and wallet() == before + 10, codes
    books = owner.ok("GET", "/api/admin/treasury")
    assert books["mismatched_accounts"] == 0 and books["signed_sum"] == 0
    assert owner.ok("GET", "/api/admin/audit/verify")["verified"]
    print("PASS a running request blocks the result, a double click pays once and the books balance")


if __name__ == "__main__":
    run(journey)
