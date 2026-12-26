"""Observe a local candidate and submit a pinned snapshot job for an agent task."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import time
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler
from uuid import UUID



class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def api(base, path, body=None, method=None):
    parsed = urlsplit(base)
    local = parsed.hostname in ("127.0.0.1", "localhost", "::1")
    if not (parsed.scheme == "https" or (local and parsed.scheme == "http")) or parsed.username or parsed.query or parsed.fragment:
        raise ValueError("Use a trusted HTTPS origin or loopback HTTP")
    request = Request(base.rstrip("/") + "/api/" + path,
                      data=None if body is None else json.dumps(body).encode(),
                      headers={"Authorization": "Bearer " + os.environ["ST_API_KEY"],
                               "Content-Type": "application/json"}, method=method)
    with build_opener(NoRedirect).open(request, timeout=60) as response:
        return json.loads(response.read() or b"{}")


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


def revision(root, ref):
    return git(root, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}")


def require_ancestor(root, old, new):
    if not all(re.fullmatch("[0-9a-f]{40}", h) for h in (old, new)) or old == new:
        raise ValueError("Expected two distinct full Git revisions")
    git(root, "merge-base", "--is-ancestor", old, new)


def watch(args):
    path = "tasks/" + str(args.task)
    task = api(args.base, path)
    if task["state"] != "verify":
        raise ValueError("A generated candidate is required")
    before = task["commit"]
    while True:
        after = revision(args.root, args.ref)
        if after != before:
            break
        time.sleep(3)
    require_ancestor(args.root, before, after)
    payload = dict(version=task["version"], artifact_hash=task["artifact_hash"],
                   after=after, profile=args.profile)
    result = api(args.base, path + "/capture", payload)
    print("Snapshot job", result, flush=True)
    if not args.integrated_ref:
        return
    deadline = time.monotonic() + args.timeout
    while time.monotonic() < deadline:
        current = api(args.base, path)
        if current["version"] != task["version"] or current["state"] in ("rejected","revision","blocked"):
            raise ValueError("Task was superseded or rejected")
        evidence = current.get("snapshot") or {}
        if evidence.get("state") == "failed":
            raise RuntimeError("Snapshot reproduction failed")
        if current["state"] == "accepted" and evidence.get("state") == "complete" and evidence.get("after") == after:
            integrated = revision(args.root, args.integrated_ref)
            # A merge that changes the tested tree requires a new review.
            if git(args.root, "rev-parse", integrated+"^{tree}") == git(args.root, "rev-parse", after+"^{tree}"):
                if integrated != after:
                    require_ancestor(args.root, after, integrated)
                project = "projects/" + str(UUID(task["project_id"]))
                if any(p["state"] == "active" for p in api(args.base, project+"/sync")["projections"]):
                    # This project's memory follows the branch, so its files move with the commit.
                    import memory_sync
                    memory_sync.sync(args.base, task["project_id"], args.root, args.integrated_ref)
                else:
                    api(args.base, project+"/commit", dict(expected=before,commit=integrated), "PUT")
                print("Advanced project revision", integrated)
                return
        time.sleep(10)
    raise TimeoutError("Review or integration pending")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task", type=UUID)
    parser.add_argument("--base", default="http://127.0.0.1:8080")
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--ref", required=True, help="Dedicated local candidate branch")
    parser.add_argument("--profile", required=True)
    parser.add_argument("--integrated-ref", help="Opt in to publishing a matching trusted branch")
    parser.add_argument("--timeout", type=int, default=3600)
    watch(parser.parse_args())
