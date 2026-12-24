"""Generate local project evidence from committed Git objects only."""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile
import time

def render(root, ref):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(root), *args], text=True, encoding="utf8")
    commit = git("rev-parse", "--verify", "--end-of-options", ref+"^{commit}").strip()
    files = git("ls-tree","-r","--name-only","-z",commit,"--",".").split("\0")
    markers = {"Cargo.toml":"Rust", "package.json":"JavaScript", "pyproject.toml":"Python",
               "Dockerfile":"Docker", "docker-compose.yml":"Compose"}
    counts = {v:sum(f.split("/")[-1]==k for f in files) for k,v in markers.items()}
    history = git("log","-20","--first-parent","--format=%cs %H %P",commit,"--",".")
    lines = ["# Project memory", "", "Source revision `"+commit+"`", "",
             "## Build evidence", ""]
    lines += [f"- {name} ({n} manifest files)" for name,n in counts.items() if n]
    lines += ["", "## Components", ""]
    for f in sorted(files):
        parts=f.split("/")
        if len(parts)==3 and parts[0]=="crates" and parts[-1]=="Cargo.toml":
            name=parts[1]
            if name.replace("-","").replace("_","").isalnum():
                lines.append("- `"+name+"`")
    lines += ["", "## Recent first-parent changes in this directory", ""]
    for entry in history.splitlines():
        date,sha,*parents=entry.split()
        lines.append(f"- {date} `{sha}`"+(" (merge)" if len(parents)>1 else ""))
    return "\n".join(lines)+"\n"

def main():
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--root", type=Path, default=Path.cwd())
    cli.add_argument("--ref",default="HEAD")
    cli.add_argument("--watch",action="store_true",help="Refresh every ten seconds while running")
    args=cli.parse_args()
    root=args.root.resolve()
    out=root/"PROJECT_MEMORY.generated.md"
    if out.exists() and not out.read_bytes().startswith(b"# Project memory\n\nSource revision "):
        cli.error("Output is occupied by a different document")
    while True:
        body=render(root,args.ref).encode()
        if not out.exists() or out.read_bytes()!=body:
            with tempfile.NamedTemporaryFile(dir=root,delete=False) as tmp:
                tmp.write(body)
            os.replace(tmp.name,out)
        if not args.watch:
            break
        time.sleep(10)

if __name__=="__main__":
    main()
