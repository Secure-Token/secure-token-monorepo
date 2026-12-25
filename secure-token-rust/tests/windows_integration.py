"""Launch disposable native dependencies and the full HTTP suite without a provider account."""
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess as sp
import sys
import tempfile
import time
from contextlib import ExitStack

ROOT = Path(__file__).resolve().parents[1]
TOOLS = Path(os.environ.get("ST_TEST_TOOLS", ROOT / ".toolchain"))


def wait_ready(proc, port, log):
    for _ in range(100):
        if proc.poll() is not None:
            raise RuntimeError(f"Service exited. See {log}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=.3):
                return
        except OSError:
            time.sleep(.2)
    raise RuntimeError(f"Service did not start. See {log}")


def stop(proc):
    if proc.poll() is None:
        proc.terminate()
        proc.wait(timeout=15)


def main():
    # Ignore any deployment settings. The fixture only allows its own ephemeral HTTP origin.
    env = {k:v for k,v in os.environ.items() if not k.startswith(("ST_", "MODEL_KEY_", "QDRANT__", "PG"))}
    if "ST_TEST_BIN" in os.environ:
        env["ST_TEST_BIN"] = os.environ["ST_TEST_BIN"]
    env["NO_PROXY"] = "127.0.0.1,localhost"
    for name in ("initdb", "pg_ctl", "psql"):
        if not shutil.which(name):
            raise RuntimeError(f"PostgreSQL utility missing from PATH: {name}")
    redis = next((TOOLS / "testredis").rglob("redis-server.exe"))
    qdrant = TOOLS / "testqdrant-1.20/qdrant.exe"
    with ExitStack() as stack:
        work = Path(tempfile.mkdtemp(prefix="st-task-tests-"))
        print("Disposable services:", work, flush=True)
        with ExitStack() as sockets:
            probes = [sockets.enter_context(socket.socket()) for _ in range(4)]
            for probe in probes:
                probe.bind(("127.0.0.1",0))
            pg,rd,http,grpc = [p.getsockname()[1] for p in probes]
        pw = secrets.token_hex(20)
        secret = work/"pw"
        secret.write_text(pw)
        try:
            sp.run(["initdb","-D","pg","-U","tasktest","-A","scram-sha-256","--pwfile=pw",
                    "-E","UTF8","--locale=C"],cwd=work,env=env,check=True,stdout=sp.DEVNULL)
        finally:
            secret.unlink(missing_ok=True)
        pgctl = ["pg_ctl","-D","pg","-w"]
        sp.run(pgctl+["-l","postgres.log","-o",f"-p {pg} -h 127.0.0.1","start"],
               cwd=work,env=env,check=True)
        stack.callback(sp.run,pgctl+["-m","fast","stop"],cwd=work,env=env,check=True)
        for name, cmd, port in [
            ("redis",[redis,"--bind","127.0.0.1","--port",str(rd)],rd),
            ("qdrant",[qdrant,"--disable-telemetry"],grpc)]:
            log = work/(name+".log")
            out = stack.enter_context(log.open("w"))
            proc = sp.Popen(cmd,cwd=work,stdout=out,stderr=sp.STDOUT,
                            env=dict(env,QDRANT__SERVICE__HOST="127.0.0.1",
                                     QDRANT__SERVICE__HTTP_PORT=str(http),QDRANT__SERVICE__GRPC_PORT=str(grpc)))
            stack.callback(stop,proc)
            wait_ready(proc,port,log)
        env.update(ST_DISPOSABLE_PG_PORT=str(pg),PGPASSWORD=pw,
                   ST_TEST_DATABASE_URL=f"postgres://tasktest:{pw}@127.0.0.1:{pg}/postgres",
                   ST_TEST_REDIS_URL=f"redis://127.0.0.1:{rd}/",
                   ST_TEST_QDRANT_URL=f"http://127.0.0.1:{grpc}")
        sp.run([sys.executable,"tests/e2e.py"],cwd=ROOT,check=True,env=env)

        if mirror := os.environ.get("ST_TEST_GIT_MIRROR"):
            def query(statement):
                return sp.check_output(["psql","-X","-qAt","-v","ON_ERROR_STOP=1","-h","127.0.0.1",
                    "-p",str(pg),"-U","tasktest","-d","postgres","-c",statement],env=env,text=True).strip()
            projects=query("select org_id::text||'/'||(specification->>'project_id') from snapshot_jobs")
            assert projects and "/" in projects
            branch=sp.check_output(["git","--git-dir",mirror,"symbolic-ref","HEAD"],text=True).strip()
            def revision(ref):
                sha=sp.check_output(["git","--git-dir",mirror,"rev-parse","--verify",ref],text=True).strip()
                assert len(sha)==40 and all(c in '0123456789abcdef' for c in sha)
                return sha
            before,after=revision('HEAD^'),revision('HEAD')
            query("update snapshot_jobs set specification=specification||jsonb_build_object("
                  f"'profile','git-metadata','before','{before}','after','{after}')")
            runner=dict(env,ST_GIT_DIRECTORY=mirror,ST_GIT_PROJECTS=projects,ST_GIT_BRANCH=branch,
                        DATABASE_URL=env['ST_TEST_DATABASE_URL'])
            proc=sp.Popen([str(Path(env.get("ST_TEST_BIN", ROOT/"target/debug"))/"st-worker.exe")],env=runner)
            stack.callback(stop,proc)
            for _ in range(80):
                state=query("select state from snapshot_jobs")
                if state!="pending":
                    break
                time.sleep(.5)
            assert state=="complete",state
            rows=query("select kind||'/'||(payload->>'commit_sha') from execution_evidence "
                       "join snapshot_jobs using(org_id,request_id)")
            assert sorted(rows.splitlines())==["post/"+after,"pre/"+before]
            print("PASS Git metadata capture on two real revisions")

        sql = """SELECT count(*),coalesce(sum(delta),0) FROM ledger_entries;
        SELECT state,publish_state,version,spent FROM agent_tasks ORDER BY spent DESC;
        SELECT count(*) FROM agent_tasks WHERE publish_state='published' AND cardinality(memory_ids)=1;"""
        data = sp.check_output(["psql","-X","-At","-h","127.0.0.1","-p",str(pg),"-U","tasktest",
                                "-d","postgres","-c",sql],env=dict(env,PGPASSWORD=pw),text=True)
        rows = data.strip().splitlines()
        print(data)
        assert int(rows[0].split("|")[0])>0 and rows[0].endswith("|0")
        assert rows[-1]=="1" and "accepted|published|2|20" in rows and "accepted|private|1|10" in rows
        print("PASS SQL reconciliation and publication count")


if __name__=="__main__":
    main()
