"""Request-to-credit integration check. Requires Docker and a debug st-api binary."""

import json
import os
from pathlib import Path
import socket
import statistics
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

class Model(BaseHTTPRequestHandler):
    received = []
    message = None  # a test can choose the next answers

    def log_message(self, *_):
        pass

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        output = {
            "id": "test-model",
            "model": "test",
            "choices": [{"message": {"role": "assistant", "content": "example"},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 7, "completion_tokens": 3},
        }
        if self.path == "/api/embed":
            output = {"embeddings": [[1.0, 0.0, 0.0]]}
        else:
            Model.received.append(payload)
            if "Review the preceding plan" in json.dumps(payload):
                output["choices"][0]["message"]["content"] = "checked plan"
            if "revise ordering" in json.dumps(payload):
                output["choices"][0]["message"]["content"] = "revised stable export"
        if self.message and self.path != "/api/embed":
            output["choices"][0]["message"] = self.message
        if payload.get("stream"):
            frames = [
                {"id":"test-model","choices":[{"delta":self.message or {"role":"assistant","content":"example"},"finish_reason":None}]},
                {"id":"test-model","choices":[{"delta":{},"finish_reason":"stop"}]},
                {"id":"test-model","choices":[],"usage":output["usage"]},
            ]
            response = "".join("data: " + json.dumps(frame) + "\n\n" for frame in frames).encode() + b"data: [DONE]\n\n"
            content_type = "text/event-stream"
        else:
            response = json.dumps(output).encode()
            content_type = "application/json"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)


def call(base, key, path, body=None, method=None, headers=None):
    payload = None if body is None else json.dumps(body).encode()
    request_headers = {"Content-Type": "application/json", **(headers or {})}
    if key:
        request_headers["Authorization"] = "Bearer " + key
    with urlopen(Request(base + path, payload, request_headers, method=method), timeout=10) as response:
        raw = response.read()
        if response.headers.get_content_type() in ("text/event-stream", "text/html"):
            return raw.decode(), response.headers
        return (json.loads(raw) if raw else None), response.headers


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def ready(base):
    for _ in range(80):
        try:
            call(base, None, "/health/ready")
            return
        except OSError:
            time.sleep(0.25)
    raise RuntimeError("API did not become ready")


def scenario(base, admin, upstream, check_memory):
    team = str(uuid4())
    commit = "0" * 40
    project, _ = call(base, admin, "/api/projects",
                      {"name": "Verification", "team_id": team, "commit": commit})
    draft, _ = call(base, admin, "/api/contracts",
                    {"project_id": project["id"], "requirements": "Return valid output",
                     "criteria": ["All declared checks pass"]})
    call(base, admin, f"/api/contracts/{draft['id']}/1/approve", {"hash": draft["body_hash"]})
    call(base, admin, "/api/admin/models",
         {"alias": "test", "name": "Loopback fixture", "upstream_model": "test",
          "base_url": upstream + "/v1", "quality": 0.9, "priority": 1})
    reviewer_id = str(uuid4())
    call(base, admin, "/api/admin/members", {"id": reviewer_id, "role": "reviewer"})
    reviewer, _ = call(base, admin, "/api/keys", {"user_id": reviewer_id})
    request = {"model": "test", "max_tokens": 64, "messages": [{"role": "user", "content": "test output"}]}
    scope = {"x-team-id": team, "x-project-id": project["id"],
             "x-contract-id": draft["id"], "x-contract-version": "1", "x-session-id": "verification"}
    # Allocate the second key before the first key reaches its rolling limit.
    supplemental, _ = call(base, admin, "/api/keys", {})
    measured = []
    for _ in range(5):
        start = time.perf_counter()
        call(upstream, None, "/v1/chat/completions", request)
        direct = time.perf_counter() - start
        start = time.perf_counter()
        _, headers = call(base, admin, "/v1/chat/completions", request, headers=scope)
        measured.append((time.perf_counter() - start - direct) * 1000)
    request_id = headers["x-request-id"]
    wallet_before, _ = call(base, admin, "/api/usage")
    assert wallet_before["wallet"] == 950
    snapshot = {
        "schema_version": 1, "commit_sha": commit, "environment_hash": "env",
        "workload_hash": "tests", "captured_at": "2026-01-01T12:00:00Z",
        "build_passed": True, "tests_passed": 2, "tests_total": 2,
        "log_signatures": [], "changed_paths": [], "artifact_hash": "baseline"
    }
    call(base, admin, f"/api/requests/{request_id}/snapshots/pre", snapshot, method="PUT")
    snapshot.update(artifact_hash="post", tests_passed=0, build_passed=False)
    call(base, admin, f"/api/requests/{request_id}/snapshots/post", snapshot, method="PUT")
    body = {"request_id":request_id,"statement":"Change breaks the build"}
    claim, _ = call(base, admin, "/api/claims", body)
    duplicate, _ = call(base, admin, "/api/claims", body)
    assert duplicate["id"] == claim["id"]
    claim_path = f"/api/claims/{claim['id']}"
    for _ in range(10):
        stored, _ = call(base, admin, claim_path)
        if stored["state"] == "review":
            break
        time.sleep(1)  # Polling uses the same per-minute key limit as the requests below.
    else:
        raise RuntimeError("claim worker did not prepare evidence")
    decision, _ = call(base, reviewer["key"], claim_path + "/review", {
        "signals": {"tests": 0.0, "semantic": 0.0, "static_analysis": 0.5,
                    "delta": 0.0, "confidence": 0.9, "build_failed": True, "critical_finding": False},
        "fault": "model", "rationale": "Matching workload passes before and fails after the proposed change.",
    })
    assert decision["credited"] == 10 and decision["state"] == "settled", decision
    wallet_after, _ = call(base, admin, "/api/usage")
    assert wallet_after["wallet"] == 960 and wallet_after["reserve"] == 990
    chain, _ = call(base, admin, "/api/admin/audit/verify")
    assert chain["verified"]
    analytics, _ = call(base, admin, "/api/analytics")
    assert analytics["spend"] and analytics["quality"]
    assert analytics["reserve_health"]["balance"] == 990
    try:
        call(base, admin, "/v1/chat/completions", request, headers=scope)
    except HTTPError as error:
        assert error.code == 409
    else:
        raise AssertionError("covered thread accepted spend while paused")
    call(base, admin, "/api/sessions/verification/resume", {})
    stream, _ = call(base, admin, "/v1/chat/completions", {**request,"stream":True}, headers=scope)
    assert "example" in stream and 'data: [DONE]' in stream and '"completion_tokens":3' in stream
    memory_scope = {**scope,"x-team-memory":"reuse"}
    _, first = call(base, admin, "/v1/chat/completions", request, headers=memory_scope)
    call(base, admin, f"/api/requests/{first['x-request-id']}/accept", {})
    cached, cache_headers = call(base, admin, "/v1/chat/completions", request, headers=memory_scope)
    assert cache_headers["x-team-memory"] == "hit"
    assert cached["usage"]["total_tokens"] == 0
    admin = supplemental["key"]
    log = "compiling a dependency\n" * 80 + "error: missing export"
    history = request["messages"] + [
        {"role": "assistant", "tool_calls": [{"id": "t1", "type": "function",
         "function": {"name": "shell", "arguments": '{"command":"cargo build"}'}}]},
        {"role": "tool", "tool_call_id": "t1", "content": log}]
    reply, metrics = call(base, admin, "/v1/chat/completions", {**request, "messages": history})
    assert int(metrics["x-estimated-input-tokens-saved"]) > 0
    result = Model.received[-1]["messages"][-1]
    assert result["tool_call_id"] == "t1" and "missing export" in result["content"]
    assert len(result["content"]) < len(log) and reply["usage"]["completion_tokens"] == 3
    helper = Path(os.environ.get("ST_TEST_BIN", "target/debug")) / ("rtk-oss.exe" if os.name == "nt" else "rtk-oss")
    if helper.is_file():
        log = "".join(f"test case_{i} ... ok\n" for i in range(60)) + "test result: ok. 60 passed; 0 failed"
        history[1]["tool_calls"][0]["function"]["arguments"] = '{"command":"cargo test"}'
        history[2]["content"] = log
        _, metrics = call(base, admin, "/v1/chat/completions", {**request, "messages": history, "stream": True})
        compact = Model.received[-1]["messages"][-1]["content"]
        assert "60 passed" in compact and len(compact) < len(log) // 2
        print("RTK streamed tool result bytes", len(log), "->", len(compact),
              "estimated input tokens saved", metrics["x-estimated-input-tokens-saved"])
    print(f"Median added gateway latency across 5 loopback pairs: {statistics.median(measured):.2f} ms")
    if check_memory:
        path = f"/api/projects/{project['id']}/memory"
        added, _ = call(base, admin, path,
                        {"collection": "code", "path": "src/lib.rs", "language": "rust",
                         "text": "fn verification_fixture() {}"})
        matches, _ = call(base, admin, path + "/search",
                          {"collection": "code", "query": "verification_fixture"})
        assert matches["matches"][0]["id"] == added["ids"][0]
        assert matches["matches"][0]["commit"] == commit
        other, _ = call(base, admin, "/api/projects",
                        {"name":"Other team","team_id":str(uuid4()),"commit":commit})
        matches, _ = call(base, admin, f"/api/projects/{other['id']}/memory/search",
                          {"collection":"code","query":"verification_fixture"})
        assert not matches["matches"]
        call(base, admin, f"/api/projects/{project['id']}/commit",
             {"expected": commit, "commit": "1" * 40}, method="PUT")
        matches, _ = call(base, admin, path + "/search",
                          {"collection": "code", "query": "verification_fixture"})
        assert not matches["matches"]


def run_application(database_url, redis_url, qdrant_url=""):
    binaries = Path(os.environ.get("ST_TEST_BIN", "target/debug"))
    with ThreadingHTTPServer(("127.0.0.1", 0), Model) as model:
        threading.Thread(target=model.serve_forever, daemon=True).start()
        upstream = f"http://127.0.0.1:{model.server_port}"
        port = free_port()
        base = f"http://127.0.0.1:{port}"
        env = {**os.environ, "ST_SANDBOX_ENABLED":"true", "ST_SANDBOX_URL":"", "DATABASE_URL":database_url, "REDIS_URL":redis_url,
               "ST_BIND":f"127.0.0.1:{port}","ST_MODEL_ORIGINS":json.dumps({upstream:None}),
               "ST_QDRANT_URL":qdrant_url, "ST_EMBED_URL":upstream + "/api/embed",
               "ST_EMBED_MODEL":"fixture", "ST_EMBED_DIMENSIONS":"3", "ST_EMBED_MODE":"local"}
        def binary(service):
            suffix = ".exe" if os.name == "nt" else ""
            return str((binaries / f"st-{service}{suffix}").resolve())

        bootstrap = subprocess.run([binary("cli"),"bootstrap","--organization","Integration test",
                                    "--wallet","1000","--reserve","1000"],env=env,check=True,
                                   text=True,capture_output=True)
        admin = next(line.rsplit(" ",1)[-1] for line in bootstrap.stdout.splitlines() if "shown once" in line)
        with subprocess.Popen([binary("api")],env=env) as api, subprocess.Popen([binary("worker")],env=env) as worker:
            try:
                ready(base)
                scenario(base,admin,upstream,bool(qdrant_url))
                if qdrant_url:
                    from task_flow import exercise
                    bootstrap = subprocess.run([binary("cli"), "bootstrap", "--organization", "Workflow test",
                                                "--wallet", "50000", "--reserve", "1000"], env=env,
                                               check=True, text=True, capture_output=True)
                    owner = next(line.rsplit(" ", 1)[-1] for line in bootstrap.stdout.splitlines() if "shown once" in line)
                    exercise(call, base, owner, upstream, Model.received)
            finally:
                worker.terminate()
                api.terminate()
                model.shutdown()


def run():
    if database_url := os.environ.get("ST_TEST_DATABASE_URL"):
        run_application(database_url, os.environ["ST_TEST_REDIS_URL"], os.environ.get("ST_TEST_QDRANT_URL",""))
        return

    from testcontainers.core.container import DockerContainer
    from testcontainers.core.waiting_utils import wait_for_logs
    from testcontainers.postgres import PostgresContainer

    with (PostgresContainer("postgres:16-alpine", driver=None) as postgres,
          DockerContainer("redis:7-alpine").with_exposed_ports(6379) as redis,
          DockerContainer("qdrant/qdrant:v1.20.0").with_exposed_ports(6333, 6334) as qdrant):
        wait_for_logs(redis, "Ready to accept connections")
        qdrant_base = f"http://{qdrant.get_container_host_ip()}:{qdrant.get_exposed_port(6333)}"
        for attempt in range(80):
            try:
                call(qdrant_base, None, "/collections")
                break
            except OSError:
                if attempt == 79:
                    raise
                time.sleep(0.25)
        run_application(postgres.get_connection_url(),
                        f"redis://{redis.get_container_host_ip()}:{redis.get_exposed_port(6379)}/",
                        f"http://{qdrant.get_container_host_ip()}:{qdrant.get_exposed_port(6334)}")


if __name__ == "__main__":
    run()
