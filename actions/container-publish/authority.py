"""GitHub evidence for xeRAbora. The accepted image itself grants no authority."""

import base64
from dataclasses import dataclass
from functools import lru_cache
import hashlib
from io import BytesIO
import json
import re
import subprocess
import zipfile

from publish import Release, github_release

REPO = "treyturner/docker-xeRAbora"
RID = 1475998998
OWNER = 1878152
UPSTREAM = "hacan359/xerabora"
UPDATE = ".github/workflows/update-check.yml"
PUSH = ".github/workflows/publish-dev.yml"
# Exact authorized request producer. Re-review when these inputs change.
PRODUCER = {
    UPDATE: "06654170d738c52ec680786275822ec62510815c85452218c4b8b1f1c3ac00e2",
    ".github/scripts/pending-delivery.py": "ba5b5a0eac9b2ef07302b398b58694b1aeb8849845367819c752a74b76c25294",
    ".github/scripts/update-release.sh": "02192fde778cb7761acbbb85428f281fe53162f3a615669a83d596bbbab1fa34",
}


class Unverified(ValueError):
    pass


def require(ok, reason):
    if not ok:
        raise Unverified(reason)


def raw(path):
    return subprocess.check_output(["gh", "api", f"repos/{REPO}/{path}"])


def api(path):
    return json.loads(raw(path))


@lru_cache
def file(ref, name="Dockerfile"):
    return base64.b64decode(api(f"contents/{name}?ref={ref}")["content"])


def pin(source):
    matches = re.findall(rb"^ARG UPSTREAM_REF=(.*)$", source, re.M)
    require(len(matches) == 1 and re.fullmatch(rb"v[0-9]+\.[0-9]+\.[0-9]+", matches[0]),
            "expected one stable Dockerfile pin")
    return matches[0].decode()


def version(tag):
    require(re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag), "invalid stable tag")
    return tuple(map(int, tag[1:].split(".")))


def pin_change(base, head):
    before, after = file(base), file(head)
    old, new = pin(before), pin(after)
    commit = api(f"commits/{head}")
    require([p["sha"] for p in commit["parents"]] == [base]
            and [(f["filename"], f["status"]) for f in commit["files"]] == [("Dockerfile", "modified")]
            and version(old) < version(new)
            and before.replace(b"ARG UPSTREAM_REF=" + old.encode(), b"ARG UPSTREAM_REF=" + new.encode(), 1) == after,
            "initial proposal is not a single increasing pin")
    return new


def metadata(artifact, filename):
    require(not artifact["expired"] and artifact["workflow_run"]["repository_id"] == RID
            and artifact["size_in_bytes"] < 65536, "unusable request artifact")
    data = raw(f"actions/artifacts/{artifact['id']}/zip")
    require(artifact["digest"] == "sha256:" + hashlib.sha256(data).hexdigest(), "request digest mismatch")
    with zipfile.ZipFile(BytesIO(data)) as archive:
        info, = archive.infolist()
        require(info.filename == filename and info.file_size < 16384, "unexpected request contents")
        return json.loads(archive.read(info))


def request(artifact):
    run_id = artifact["workflow_run"]["id"]
    req = metadata(artifact, "request.json")
    attempt = req["attempt"]
    require(type(attempt) is int and attempt > 0 and req["run"] == run_id
            and req["repository"] == str(RID), "wrong request owner")
    url = f"actions/runs/{run_id}/attempts/{attempt}"
    run = api(url)
    require(run["repository"]["id"] == run["head_repository"]["id"] == RID
            and run["id"] == run_id and run["run_attempt"] == attempt
            and run["workflow_id"] == 434127385 and run["path"] == UPDATE
            and run["head_branch"] == "main" and run["head_sha"] == req["producer"]
            and run["event"] == req["event"] and run["event"] in ("schedule", "workflow_dispatch")
            and run["actor"]["id"] == run["triggering_actor"]["id"] == OWNER, "unexpected updater run")
    for path, digest in PRODUCER.items():
        require(hashlib.sha256(file(req["producer"], path)).hexdigest() == digest, "unreviewed updater")
    jobs = api(url + "/jobs?per_page=100")
    prepare = [j for j in jobs["jobs"] if j["name"] == "prepare"]
    require(jobs["total_count"] == len(jobs["jobs"]) and len(prepare) == 1
            and prepare[0]["conclusion"] == "success"
            and prepare[0]["started_at"] <= artifact["created_at"] <= prepare[0]["completed_at"],
            "request not from the successful prepare job")
    return req


CONNECTOR = 199175422
CONNECTOR_APP = 1144995
CLEAN = "<!-- codex-review-receipt:v1 -->\n\nCodex Review: Didn't find any major issues."


def connector_review(pr, head, authors, reviews, *, observed_at=None, read=None):
    """Authenticate the owner-requested App result for this PR and full head."""
    cutoff = pr["merged_at"] if observed_at is None else observed_at
    if CONNECTOR in authors:
        return False
    comments = (read or api)(f"issues/{pr['number']}/comments?per_page=100")
    if len(comments) >= 100:
        return False
    requested = max((c["created_at"] for c in comments
                     if c["user"]["id"] == OWNER and c["created_at"] == c["updated_at"]
                     and c["body"].strip() in ("@codex review",
                         f"@codex review\n\n<!-- upstream-merge-review:{head} -->")), default=None)
    if not requested:
        return False
    bot = [c for c in comments if c["user"]["id"] == CONNECTOR and c["user"]["type"] == "Bot"
           and (c.get("performed_via_github_app") or {}).get("id") == CONNECTOR_APP]
    summaries = [c for c in bot if c["body"].startswith("<!-- codex-pull-request-review-summary -->")]
    if len(summaries) != 1:
        return False
    summary, = summaries
    states = re.findall(r"^<!-- codex-review-state:v1 (.+) -->$", summary["body"], re.M)
    if len(states) != 1 or not requested <= summary["updated_at"] < cutoff:
        return False
    try:
        state = json.loads(states[0])["code_review"]
    except (ValueError, TypeError, KeyError):
        return False
    if (not isinstance(state, dict) or state.get("commit_sha") != head or state.get("status") != "completed"
            or state.get("has_any_findings") is not False or state.get("has_unresolved_findings") is not False):
        return False
    # The connector prints a shortened SHA in the receipt. Only the summary
    # establishes the full identity. Both pieces must agree before merge.
    receipts = [c for c in bot if c["body"].startswith("<!-- codex-review-receipt:v1 -->")
                and requested <= c["created_at"] < cutoff]
    if not receipts:
        return False
    last = receipts[-1]  # GitHub lists issue comments in ascending ID order.
    if not last["body"].startswith(CLEAN) or last["created_at"] != last["updated_at"]:
        return False
    refs = re.findall(r"^\*\*Reviewed commit:\*\* `([0-9a-f]{10,40})`$", last["body"], re.M)
    return (len(refs) == 1 and head.startswith(refs[0])
            and not any(r["commit_id"] == head and r["user"]["id"] == CONNECTOR
                        and r["state"] in ("COMMENTED", "DISMISSED", "CHANGES_REQUESTED")
                        and (r["submitted_at"] or "") >= last["created_at"] for r in reviews))


def reviewed(pr, head, authors):
    reviews = api(f"pulls/{pr['number']}/reviews?per_page=100")
    require(len(reviews) < 100, "incomplete reviews")
    decisions = {}
    for item in reviews:
        if item["state"] in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            decisions[item["user"]["id"]] = item
    changes_requested = False
    for user, review in decisions.items():
        if (user not in authors and review["commit_id"] == head
                and review["state"] in ("APPROVED", "CHANGES_REQUESTED")
                and review["submitted_at"] < pr["merged_at"] and review["user"]["type"] == "User"):
            role = api(f"collaborators/{review['user']['login']}/permission")
            if role["permission"] in ("admin", "write"):
                if review["state"] == "APPROVED":
                    return True
                changes_requested = True
    return not changes_requested and connector_review(pr, head, authors, reviews)


def delta(base, head):
    def tree(ref):
        response = api(f"git/trees/{ref}?recursive=1")
        require(response["truncated"] is False, "incomplete tree")
        return {i["path"]: (i["mode"], i["sha"]) for i in response["tree"] if i["type"] != "tree"}

    left, right = tree(base), tree(head)
    return {k: (left.get(k), right.get(k)) for k in left.keys() | right.keys()
            if left.get(k) != right.get(k)}


def checked_actors(pr, head):
    runs = api(f"actions/workflows/434104758/runs?event=pull_request&head_sha={head}")
    actors = {r["actor"]["id"] for r in runs["workflow_runs"]
              if r["head_repository"]["id"] == RID and r["head_sha"] == head
              and r["head_branch"] == pr["head"]["ref"] and r["conclusion"] == "success"
              and r["updated_at"] <= pr["merged_at"]}
    require(actors, "no successful PR workflow for the merged head")
    return actors


def merged_request(sha):
    associated = api(f"commits/{sha}/pulls")
    require(len(associated) == 1, "need one associated PR")
    number = associated[0]["number"]
    pr = api(f"pulls/{number}")
    require(pr["merged"] and pr["merge_commit_sha"] == sha and pr["base"]["ref"] == "main"
            and pr["base"]["repo"]["id"] == pr["head"]["repo"]["id"] == RID
            and pr["user"]["id"] == OWNER, "not a merged same-repository updater PR")
    commits = api(f"pulls/{number}/commits?per_page=100")
    require(0 < len(commits) == pr["commits"] < 100, "incomplete PR history")
    initial, head = commits[0]["sha"], commits[-1]["sha"]
    require(pr["head"]["sha"] == head, "PR head changed")
    name = f"container-request-v1-pr-{number}-{initial}"
    matches = api("actions/artifacts?name=" + name)
    require(matches["total_count"] == len(matches["artifacts"]) > 0, "missing or incomplete original requests")
    requests = [request(a) for a in matches["artifacts"] if a["name"] == name]
    require(requests and all((r["pr"], r["head"], r["base"], r["release"]) ==
                             (number, initial, requests[0]["base"], requests[0]["release"]) for r in requests),
            "ambiguous release identity")
    req = max(requests, key=lambda r: (r["run"], r["attempt"]))
    release = Release(**req["release"])
    base = req["base"]
    squash = api("git/commits/" + sha)
    require(len(squash["parents"]) == 1, "expected a squash")
    parent = squash["parents"][0]["sha"]
    if parent == base:
        require(squash["tree"]["sha"] == commits[-1]["commit"]["tree"]["sha"], "unexpected squash tree")
    else:
        require(api(f"compare/{base}...{parent}")["merge_base_commit"]["sha"] == base
                and delta(base, head) == delta(parent, sha), "squash changed the reviewed delta")
    require(pin_change(base, initial) == pin(file(sha)) == release.tag
            and pr["head"]["ref"] == "automation/xerabora-" + release.tag, "squash differs from authorized change")
    actors = checked_actors(pr, head)
    if initial != head:
        authors = actors | {pr["user"]["id"]}
        for commit in commits[1:]:
            for role in ("author", "committer"):
                require(commit[role] is not None, "unidentified repair contributor")
                authors.add(commit[role]["id"])
        require(api(f"compare/{initial}...{head}")["merge_base_commit"]["sha"] == initial
                and reviewed(pr, head, authors), "missing independent approval on the exact repair")
        require(file(base, PUSH) == file(sha, PUSH), "repair changed the publisher")
    return req


@dataclass(frozen=True)
class Decision:
    source: Release
    request_run: int | None = None
    request_attempt: int | None = None


def decide(env):
    sha = env["GITHUB_SHA"]
    event = env["GITHUB_EVENT_NAME"]
    require(env["GITHUB_REPOSITORY"] == REPO and env["GITHUB_REPOSITORY_ID"] == str(RID)
            and env["GITHUB_REF"] == "refs/heads/main", "wrong caller")
    workflow = UPDATE if event == "workflow_dispatch" else PUSH
    require(env["GITHUB_WORKFLOW_REF"] == f"{REPO}/{workflow}@refs/heads/main"
            and env["GITHUB_WORKFLOW_SHA"] == sha, "wrong initiating workflow")
    if event == "workflow_dispatch":
        artifact_id = int(env["REQUEST"])
        artifact = api(f"actions/artifacts/{artifact_id}")
        req = request(artifact)
        require(req["event"] == event and req["base"] == req["producer"] == sha and req["run"] == int(env["GITHUB_RUN_ID"])
                and not req["pr"] and not req["head"]
                and artifact["name"] == f"container-request-v1-backfill-{req['run']}-{req['attempt']}",
                "invalid backfill")
        require(version(req["release"]["tag"]) <= version(pin(file(sha))), "newer release requires a PR")
    else:
        require(event == "push" and not env["REQUEST"], "unexpected delivery event")
        try:
            req = merged_request(sha)
        except Unverified as reason:
            print(f"Dev only: {reason}", flush=True)
            return Decision(github_release(UPSTREAM, pin(file(sha))))
    source = Release(**req["release"])
    require(github_release(UPSTREAM, source.tag) == source, "release identity changed")
    return Decision(source, req["run"], req["attempt"])
