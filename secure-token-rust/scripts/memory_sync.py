"""Bring project memory to the integrated branch.

Reads files from a remote-tracking ref in Git, never from the working tree. The project stays on its
previous commit until every file of the new one is indexed. Set ST_API_KEY to an administrator's key.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from uuid import UUID

import project_memory
import task_bridge

CODE = {".rs": "rust", ".java": "java", ".ts": "typescript", ".tsx": "tsx", ".py": "python"}
TEXT = {".md", ".txt", ".toml", ".yml", ".yaml", ".sql", ".sh", ".ps1", ".js", ".mjs", ".cjs", ".jsx", ".go",
        ".c", ".h", ".cpp", ".cs", ".kt", ".rb", ".php", ".swift", ".html", ".css", ".proto", ".graphql"}
NAMES = {"Dockerfile", "Makefile", "LICENSE", "CODEOWNERS"}
OVERVIEW = "PROJECT_MEMORY.md"
LIMIT = 250_000
BATCH = 600_000


class Behind(Exception):
    """The ref is older than the project. A late or repeated event is not a reason to go back."""


def api(base, path, body=None, method=None):
    for _ in range(10):
        try:
            return task_bridge.api(base, path, body, method)
        except HTTPError as error:
            if error.code != 429:
                detail = error.read().decode(errors="replace")
                raise RuntimeError(f"{error.code} from /api/{path}: {detail}") from None
            time.sleep(int(error.headers.get("Retry-After", "60")) / 4)
    raise RuntimeError("the key's request limit was reached; try again later")


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args])


def remote_of(root, ref):
    """The remote behind a remote-tracking ref. A local branch is not evidence of integration."""
    full = git(root, "rev-parse", "--symbolic-full-name", "--end-of-options", ref).decode().split()[-1]
    parts = full.split("/", 3)
    if len(parts) != 4 or parts[:2] != ["refs", "remotes"]:
        raise ValueError(f"{ref} is not a remote-tracking ref such as origin/main")
    url = git(root, "remote", "get-url", parts[2]).decode().strip()
    if url.startswith("git@") and ":" in url:
        host, path = url[4:].split(":", 1)
        url = f"https://{host}/{path}"
    else:
        parsed = urlsplit(url)
        if parsed.scheme == "ssh":
            url = f"https://{parsed.hostname}{parsed.path}"
        elif parsed.scheme == "https":
            url = f"https://{parsed.hostname}{':%d' % parsed.port if parsed.port else ''}{parsed.path}"
    return parts[2], parts[3], url


def related(root, old, new):
    return subprocess.run(["git", "-C", str(root), "merge-base", "--is-ancestor", old, new],
                          stderr=subprocess.DEVNULL, check=False).returncode == 0


def tree(root, commit):
    """Every file of the commit as (path, blob, size). Submodules and links have no text of their own."""
    files = []
    for entry in git(root, "ls-tree", "-r", "-l", "-z", commit, "--", ".").decode("utf8", "surrogateescape").split("\0"):
        if entry:
            facts, path = entry.split("\t", 1)
            mode, kind, blob, size = facts.split()
            if kind == "blob" and mode != "120000":
                files.append((path, blob, int(size)))
    return files


def describe(path, blob, size):
    suffix = Path(path).suffix.lower()
    file = {"path": path, "blob": blob}
    if any(0xD800 <= ord(c) <= 0xDFFF or ord(c) < 32 for c in path):
        return {"path": path.encode("utf8", "backslashreplace").decode(), "blob": blob, "skip": "unreadable name"}
    if size > LIMIT:
        file["skip"] = "too large"
    elif suffix in CODE:
        file["language"] = CODE[suffix]
    elif suffix not in TEXT and Path(path).name not in NAMES:
        file["skip"] = "unsupported type"
    return file


def batches(files):
    group, size = [], 0
    for file in files:
        weight = len(json.dumps(file))
        if group and (size + weight > BATCH or len(group) == 400):
            yield group
            group, size = [], 0
        group.append(file)
        size += weight
    if group:
        yield group


def sync(base, project, root, ref, rewrite=False, timeout=1800):
    path = f"projects/{UUID(str(project))}/sync"
    _, branch, repository = remote_of(root, ref)
    commit = git(root, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode().strip()
    status = api(base, path)
    current = status["commit"]
    active = any(p["state"] == "active" and p["commit"] == commit for p in status["projections"])
    if active and current == commit:
        print("Already current", commit)
        return commit
    if current != commit and not related(root, current, commit):
        if related(root, commit, current):
            raise Behind(f"{ref} at {commit} is older than the project at {current}")
        if not rewrite:
            raise ValueError(f"{commit} does not contain the project's commit {current}. "
                             "If the branch was rewritten on purpose, run again with --rewritten")
    files = [describe(*entry) for entry in tree(root, commit) if entry[0] != OVERVIEW]
    overview = project_memory.render(root, commit)
    raw = overview.encode()
    files.append({"path": OVERVIEW, "blob": hashlib.sha1(b"blob %d\0" % len(raw) + raw).hexdigest()})
    api(base, path, {"commit": commit, "base": current, "repository": repository, "branch": branch, "files_total": len(files)})
    needed = set()
    for group in batches(files):
        needed.update(api(base, f"{path}/{commit}/files", {"files": group})["needed"])

    def contents():
        for file in files:
            if file["path"] == OVERVIEW and OVERVIEW in needed:
                yield {**file, "text": overview}
            elif file["path"] in needed:
                try:
                    yield {**file, "text": git(root, "cat-file", "blob", file["blob"]).decode("utf8")}
                except UnicodeDecodeError:
                    yield {**file, "skip": "binary"}

    for group in batches(contents()):
        api(base, f"{path}/{commit}/files", {"files": group})
    print(f"{commit}: {len(files)} files, {len(needed)} new or changed", flush=True)
    deadline, pause = time.monotonic() + timeout, 1
    while time.monotonic() < deadline:
        status = api(base, path)
        staged = next(p for p in status["projections"] if p["commit"] == commit)
        if staged["state"] == "abandoned":
            raise RuntimeError("a newer sync replaced this one")
        if status["failed"]:
            raise RuntimeError(f"indexing failed for {status['failed']}; the project stays on {status['commit']}. "
                               "Repair the jobs on the Memory page, then run this again")
        if not staged["files"].get("queued") and not staged["files"].get("needed"):
            api(base, f"{path}/{commit}/promote", {})
            print("Project memory is now at", commit, flush=True)
            return commit
        time.sleep(pause)
        pause = min(pause * 1.5, 15)
    raise TimeoutError("indexing did not finish in time; the project stays on its previous commit")


def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument("project", type=UUID)
    cli.add_argument("--base", default="http://127.0.0.1:8080")
    cli.add_argument("--root", type=Path, default=Path.cwd(), help="repository, or the folder in it to index")
    cli.add_argument("--ref", default="origin/main")
    cli.add_argument("--fetch", action="store_true", help="fetch the remote first")
    cli.add_argument("--rewritten", action="store_true", help="accept a branch that no longer contains the current commit")
    cli.add_argument("--watch", type=int, metavar="SECONDS", help="keep checking; missed events are caught up here")
    args = cli.parse_args()
    if "ST_API_KEY" not in os.environ:
        cli.error("set ST_API_KEY to an administrator's key")
    root = args.root.resolve()
    while True:
        try:
            if args.fetch:
                remote, branch, _ = remote_of(root, args.ref)
                git(root, "fetch", "--quiet", remote, branch)
            sync(args.base, args.project, root, args.ref, args.rewritten)
        except Behind as reason:
            print("Nothing to do:", reason)
        except (RuntimeError, ValueError, TimeoutError, subprocess.CalledProcessError, OSError) as error:
            print("Sync stopped:", error, file=sys.stderr, flush=True)
            if not args.watch:
                return 1
        if not args.watch:
            return 0
        time.sleep(max(args.watch, 10))


if __name__ == "__main__":
    sys.exit(main())
