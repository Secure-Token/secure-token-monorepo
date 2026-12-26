"""Upgrade rehearsal: data written by the previous release, read by this one, then rolled back.

Needs the stack variables of console_flow.py, pg_dump on the path, and ST_OLD_BIN with the previous
release's st-api and st-cli. The database named in ST_TEST_DATABASE_URL must be empty.
"""
import atexit
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer

from console_flow import Client, Upstream, invite, join
from e2e import free_port, ready
from memory_flow import wait


def main():
    database = os.environ["ST_TEST_DATABASE_URL"]
    old, new = (Path(os.environ.get(name, "target/debug")).resolve() for name in ("ST_OLD_BIN", "ST_TEST_BIN"))
    sql = lambda query, url=database: subprocess.check_output(["psql", "-X", "-At", "-v", "ON_ERROR_STOP=1", url, "-c", query], text=True).strip()
    with ThreadingHTTPServer(("127.0.0.1", 0), Upstream) as model, tempfile.TemporaryDirectory() as folder:
        threading.Thread(target=model.serve_forever, daemon=True).start()
        upstream, port = f"http://127.0.0.1:{model.server_port}", free_port()
        base = f"http://127.0.0.1:{port}"
        env = {**os.environ, "DATABASE_URL": database, "REDIS_URL": os.environ["ST_TEST_REDIS_URL"], "ST_QDRANT_URL": os.environ["ST_TEST_QDRANT_URL"],
               "ST_BIND": f"127.0.0.1:{port}", "ST_MODEL_ORIGINS": json.dumps({upstream: None}), "ST_EMBED_URL": upstream + "/api/embed",
               "ST_EMBED_MODEL": "fixture", "ST_EMBED_DIMENSIONS": "3", "ST_EMBED_MODE": "local", "ST_SANDBOX_URL": "", "ST_SANDBOX_ENABLED": "false"}

        def start(folder, url=database):
            process = subprocess.Popen([str(folder / "st-api")], env={**env, "DATABASE_URL": url})
            atexit.register(process.kill)  # also after a failed check
            ready(base)
            return process

        def stop(process):
            process.terminate()
            process.wait()

        output = subprocess.check_output([str(old / "st-cli"), "bootstrap", "--organization", "Upgrade test", "--wallet", "900000", "--reserve", "1000"], env=env, text=True)
        key = next(line.rsplit(" ", 1)[-1] for line in output.splitlines() if "shown once" in line)
        service = start(old)
        owner = Client(base, key).sign_in()
        team = owner.ok("POST", "/api/teams", {"name": "Core"})["id"]
        project = owner.ok("POST", "/api/projects", {"team_id": team, "name": "Checkout", "commit": "a" * 40})["id"]
        p = f"/api/projects/{project}"
        owner.ok("POST", "/api/admin/models", {"alias": "coder", "name": "Fixture", "upstream_model": "fixture", "base_url": upstream + "/v1", "quality": 0.9, "priority": 1})
        ana, bob, rev = (join(base, invite(owner, name, role, team, project, 50000)) for name, role in (("Ana", "developer"), ("Bob", "developer"), ("Rev", "reviewer")))
        a, b, r = ana.sign_in(), bob.sign_in(), rev.sign_in()
        group = owner.ok("POST", f"{p}/groups", {"name": "Squad"})["id"]
        owner.ok("POST", f"{p}/feature-members", {"group_id": group, "user_id": ana.id, "active": True})
        owner.ok("POST", f"{p}/memory", {"collection": "context", "path": "docs/a.md", "text": "old_record_marker applies"})

        def draft():
            contract = a.ok("POST", "/api/contracts", {"project_id": project, "requirements": "Improve export", "criteria": ["Order is kept"]})
            a.ok("POST", f"/api/contracts/{contract['id']}/1/approve", {"hash": contract["body_hash"]})
            path = "/api/tasks/" + a.ok("POST", "/api/tasks", {"project_id": project, "contract_id": contract["id"], "contract_version": 1, "token_limit": 9000, "max_attempts": 3})["id"]
            return path, a.ok("POST", path + "/run", {"version": 0, "model": "coder", "agent": "engineer", "max_tokens": 64, "memory_bytes": 0})

        path, task = draft()
        r.ok("POST", path + "/verify", {"version": 1, "artifact_hash": task["artifact_hash"], "checks": [True], "evidence": "Read it"})
        a.ok("POST", path + "/decide", {"version": 1, "artifact_hash": task["artifact_hash"], "decision": "accept", "reason": "Good"})
        for scope, to, text in (("individual", None, "old_private_note"), ("group", group, "old_group_note"), ("team", None, "old_team_note")):
            a.ok("POST", path + "/decision-notes", {"scope": scope, "group_id": to, "body": text, "artifact_hash": task["artifact_hash"]})
        waiting, waiting_task = draft()  # in the middle of a review while the upgrade happens
        balances = "SELECT string_agg(row_to_json(a)::text,',' ORDER BY a.id) FROM accounts a"
        before = [sql(balances), sql("SELECT count(*) FROM requests")]
        stop(service)
        dump = Path(folder) / "before.dump"
        subprocess.run(["pg_dump", "-Fc", "-f", str(dump), database], check=True)
        print("PASS data written by the previous release, and a backup taken")

        began = time.monotonic()
        service = start(new)
        print(f"  first start on the old data, including the migration: {time.monotonic() - began:.1f} s")
        a, b, r, owner = ana.sign_in(), bob.sign_in(), rev.sign_in(), Client(base, key).sign_in()
        texts = lambda who: {who.ok("GET", f"/api/documents/{d['id']}")["body"] for d in who.ok("GET", f"{p}/documents")["rows"]}
        assert texts(a) == {"old_private_note", "old_group_note", "old_team_note"}, texts(a)
        for who in (b, r, owner):
            assert texts(who) == {"old_team_note"}, texts(who)
        mine = {d["scope"]: d for d in a.ok("GET", f"{p}/documents")["rows"]}
        assert mine["individual"]["data_class"] == "local_only" and all(d["author"] == "Ana" and d["version_state"] == "recorded" for d in mine.values())
        groups = a.ok("GET", f"{p}/memory-scopes")["teams"][0]["groups"]
        assert [g["id"] for g in groups] == [group], "groups join the project's own team"
        wait(lambda: {d["indexing"]["state"] for d in a.ok("GET", f"{p}/documents")["rows"]} == {"ready"}, what="indexing old notes")
        find = lambda who, words, **choice: json.dumps(who.ok("POST", f"{p}/scoped-search", {"query": words, "team_id": team, **choice})["matches"])
        assert "old_record_marker applies" in find(b, "old_record_marker") and "old_team_note" in find(b, "old_team_note")
        assert "old_group_note" in find(a, "old_group_note", group_id=group) and "old_private_note" not in find(b, "old_private_note")
        r.ok("POST", waiting + "/verify", {"version": 1, "artifact_hash": waiting_task["artifact_hash"], "checks": [True], "evidence": "Read it"})
        done = a.ok("POST", waiting + "/decide", {"version": 1, "artifact_hash": waiting_task["artifact_hash"], "decision": "accept", "reason": "Good",
                    "outcomes": [{"scope": "team", "team_id": team, "body": "after_upgrade"}]})
        assert done["state"] == "accepted" and "after_upgrade" in texts(b)
        assert [sql(balances), sql("SELECT count(*) FROM requests")] == before
        assert owner.ok("GET", "/api/admin/audit/verify")["verified"]
        stop(service)
        service = start(new)  # a second start migrates nothing and copies nothing again
        assert len(ana.sign_in().ok("GET", f"{p}/documents")["rows"]) == 4
        stop(service)
        print("PASS old notes, groups, records, balances and a task in review carry over to the same readers")

        # The previous release refuses the new schema, so going back means restoring the backup.
        refused = subprocess.run([str(old / "st-api")], env=env, capture_output=True, text=True, timeout=30, check=False)
        assert refused.returncode, "the previous release must not run on the new schema"
        sql("CREATE DATABASE restored")
        restored = database.rsplit("/", 1)[0] + "/restored"
        subprocess.run(["pg_restore", "-d", restored, str(dump)], check=True)
        service = start(old, restored)
        a = ana.sign_in()
        assert {n["body"] for n in a.ok("GET", f"{p}/decision-notes")["notes"]} == {"old_private_note", "old_group_note", "old_team_note"}
        stop(service)
        print("PASS the previous release refuses the new schema and works again on the restored backup")
        model.shutdown()


if __name__ == "__main__":
    main()
