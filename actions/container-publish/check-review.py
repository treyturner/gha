"""Read-only coordinator check for a repaired PR. Does not authorize a merge."""

import datetime
import json
import re
import subprocess
import sys

from authority import REPO, connector_review, require


def check(repo, number, head, read, observed_at):
    require(repo in (REPO, "treyturner/openclaw") and re.fullmatch("[0-9a-f]{40}", head),
            "unsupported caller or head")
    path = f"pulls/{int(number)}"
    pr = read(path)
    require(pr["state"] == "open" and not pr["draft"] and pr["head"]["sha"] == head
            and pr["base"]["ref"] == "main" and pr["head"]["repo"]["full_name"] == repo
            and pr["base"]["repo"]["full_name"] == repo, "not the requested open PR")
    commits = read(path + "/commits?per_page=100")
    reviews = read(path + "/reviews?per_page=100")
    require(1 < len(commits) == pr["commits"] < 100 and commits[-1]["sha"] == head
            and len(reviews) < 100, "missing repair or incomplete evidence")
    authors = {c["author"]["id"] for c in commits} | {pr["user"]["id"]}
    decisions = {}
    for item in reviews:
        if item["state"] in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            decisions[item["user"]["id"]] = item["state"]
    require("CHANGES_REQUESTED" not in decisions.values() and
            connector_review(pr, head, authors, reviews, observed_at=observed_at, read=read),
            "missing independent exact-head review or outstanding changes")
    require(read(path)["head"]["sha"] == head, "head moved")


if __name__ == "__main__":
    repo, number, head = sys.argv[1:]

    def read(path):
        return json.loads(subprocess.check_output(["gh", "api", f"repos/{repo}/{path}"]))

    check(repo, number, head, read, datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    print(f"Authenticated Codex review for {repo} #{number} {head}. Check request, delta and CI separately.")
