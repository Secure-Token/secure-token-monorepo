"""Authenticated snapshot runner for an isolated Linux worker with Docker and runsc."""
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import ssl
import subprocess
import tempfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from uuid import UUID


def digest(data):
    return hashlib.sha256(data).hexdigest()


def measure(repo, sha, profile):
    image = profile["image"]
    if not re.fullmatch(r"[a-z0-9./:_-]+@sha256:[a-f0-9]{64}", image):
        raise ValueError("image must be pinned")
    # Only the isolated guest receives source. Never mount the checkout or the Docker socket.
    with tempfile.TemporaryFile() as archive:
        subprocess.run(["git", "-C", repo, "archive", "--format=tar", sha],
                       stdout=archive, check=True, timeout=12)
        if archive.tell() > 256 * 1024**2:
            raise ValueError("source too large")
        archive.seek(0)
        name = "snapshot-" + os.urandom(12).hex()
        cmd = ["docker","run","--name",name,"--rm","--pull=never","--runtime=runsc",
               "--network=none","--cap-drop=ALL","--security-opt=no-new-privileges",
               "--user=65534:65534","--read-only","--tmpfs=/work:rw,exec,size=512m,mode=1777",
               "--workdir=/work","--env=HOME=/work","--env=TMPDIR=/work",
               "--cpus=1","--memory=1g","--pids-limit=128","--log-driver=none","-i",image]
        try:
            result = subprocess.run(cmd, stdin=archive, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, timeout=55)
        except subprocess.TimeoutExpired:
            subprocess.run(["docker","rm","-f",name],capture_output=True,timeout=5)
            raise
        # A fixed workload has one aggregate check. Infrastructure errors never score as failures.
        if result.returncode not in (0,1):
            raise RuntimeError("runner infrastructure failure")
        passed = result.returncode == 0
        return dict(schema_version=1,commit_sha=sha,environment_hash=digest(image.encode()),
                    workload_hash=digest((image+"-aggregate-v1").encode()),
                    captured_at=datetime.now(timezone.utc).isoformat(),build_passed=None,
                    tests_total=1,tests_passed=int(passed),log_signatures=[],
                    changed_paths=[],cpu_millis=None,peak_memory_bytes=None,latency_micros=None,
                    artifact_hash=digest((sha+image+str(passed)).encode()))


def execute(job, profiles, cache):
    org, project, request = [str(UUID(job[k])) for k in ("org_id","project_id","request_id")]
    profile = profiles[org+"/"+project+"/"+job["profile"]]
    repo = profile["repository"]
    before, after = job["before"], job["after"]
    for sha in (before,after):
        if not re.fullmatch("[0-9a-f]{40}",sha):
            raise ValueError("invalid revision")
    identity = digest(json.dumps(job,sort_keys=True).encode())
    target = cache/(org+"-"+request+".json")
    if target.exists():
        old = json.loads(target.read_bytes())
        if old["identity"] != identity:
            raise ValueError("request collision")
        return old["result"]
    for base, tip in [(before,after),(after,profile["allowed_ref"])]:
        subprocess.run(["git","-C",repo,"merge-base","--is-ancestor",base,tip],
                       check=True,timeout=5)
    result = {"pre":measure(repo,before,profile),"post":measure(repo,after,profile)}
    tmp=target.with_suffix(".tmp")
    tmp.write_text(json.dumps(dict(identity=identity,result=result)))
    tmp.replace(target)
    return result


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path!="/capture" or not hmac.compare_digest(self.headers.get("Authorization",""),"Bearer "+self.server.secret):
            self.send_error(403)
            return
        try:
            size=int(self.headers["Content-Length"])
            if not 0<size<=4096:
                raise ValueError("bad length")
            job=json.loads(self.rfile.read(size))
            if job["request_id"]!=self.headers.get("Idempotency-Key"):
                raise ValueError("bad request")
            data=json.dumps(execute(job,self.server.profiles,self.server.cache)).encode()
        except (ValueError,KeyError,TypeError,AttributeError,RuntimeError,subprocess.SubprocessError,OSError):
            self.send_error(422)
            return
        self.send_response(200)
        self.send_header("Content-Type","application/json")
        self.send_header("Content-Length",str(len(data)))
        self.end_headers()
        self.wfile.write(data)


if __name__=="__main__":
    os.umask(0o077)
    server=HTTPServer((os.environ["RUNNER_BIND"],9443),Handler)
    server.secret=os.environ["ST_SANDBOX_KEY"]
    if len(server.secret)<32:
        raise ValueError("missing service credential")
    server.profiles=json.loads(Path(os.environ["RUNNER_PROFILES"]).read_bytes())
    server.cache=Path(os.environ["RUNNER_CACHE"])
    server.cache.mkdir(exist_ok=True)
    tls=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(os.environ["RUNNER_CERT"],os.environ["RUNNER_KEY"])
    server.socket=tls.wrap_socket(server.socket,server_side=True)
    server.serve_forever()
