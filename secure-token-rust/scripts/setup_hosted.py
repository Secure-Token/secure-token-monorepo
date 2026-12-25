"""Configure the loopback gateway only. Never sends a generation or embedding request."""
from argparse import ArgumentParser
from getpass import getpass
from json import dumps, loads
from os import environ
from subprocess import check_output
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler
from uuid import uuid4


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--origin", required=True, help="Approved HTTPS origin, without /v1")
    parser.add_argument("--model", required=True, help="Exact provider model ID")
    parser.add_argument("--alias", default="hosted")
    parser.add_argument("--project", required=True)
    parser.add_argument("--commit", default=None)
    parser.add_argument("--rate", type=int, default=0, help="Configured units per million tokens")
    args = parser.parse_args()
    url = urlsplit(args.origin)
    if (url.scheme != "https" or not url.hostname or url.path or url.username or url.password
            or url.query or url.fragment or args.rate < 0):
        parser.error("Provide an HTTPS origin without a path and a nonnegative rate")
    commit = args.commit or check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    if len(commit) != 40 or not all(c in "0123456789abcdef" for c in commit.lower()):
        parser.error("Provide a full Git commit")
    key = environ.get("ST_API_KEY") or getpass("Organization admin key: ")
    opener = build_opener(NoRedirect())

    def api(path, body, method="POST"):
        request = Request("http://127.0.0.1:8080/api/"+path, dumps(body).encode(),
                          {"Content-Type":"application/json", "Authorization":"Bearer "+key},method=method)
        with opener.open(request,timeout=10) as res:
            return loads(res.read() or b"{}")

    api("admin/models", dict(name=args.alias,alias=args.alias,upstream_model=args.model,
                             base_url=args.origin+"/v1",secret_name="MODEL_KEY_HOSTED",
                             quality=0.8,priority=1,cost_per_million=args.rate))
    project = api("projects",dict(team_id=str(uuid4()),name=args.project,commit=commit))
    print("Project",project["id"],"team",project["team_id"],"commit",commit)
    reviewer = str(uuid4())
    api("admin/members",dict(id=reviewer,role="reviewer"))
    api(f"projects/{project['id']}/members/{reviewer}",{},"PUT")
    print("Reviewer",reviewer)
    if input("Display a new reviewer credential in this private terminal? [y/N] ").lower()=="y":
        print("Reviewer key (shown once)",api("keys",{"user_id":reviewer})["key"])


if __name__=="__main__":
    main()
