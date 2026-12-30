"""Revalidate a past qualification before using the existing writer and lock."""

import json
import os
from pathlib import Path
import re

from authority import RID, PUSH, UPDATE, REPO, Unverified, api, decide, file, metadata, require


def recover(env):
    require(env["GITHUB_REPOSITORY"] == REPO and env["GITHUB_REPOSITORY_ID"] == str(RID)
            and env["GITHUB_REF"] == "refs/heads/main"
            and env["GITHUB_EVENT_NAME"] in ("workflow_dispatch", "schedule")
            and env["GITHUB_WORKFLOW_REF"] == f"{REPO}/{UPDATE}@refs/heads/main"
            and env["GITHUB_WORKFLOW_SHA"] == env["GITHUB_SHA"] and not env["REQUEST"],
            "recovery requires a main release check")
    ready = api(f"actions/artifacts/{int(env['RESUME'])}")
    match = re.fullmatch(r"xerabora-ready-(v[0-9]+\.[0-9]+\.[0-9]+)-([0-9]+)-([0-9]+)", ready["name"])
    require(match, "unexpected handoff")
    tag, run_id, attempt = match.groups()
    url = f"actions/runs/{run_id}/attempts/{attempt}"
    run = api(url)
    sha, event = run["head_sha"], run["event"]
    require((event, run["path"], run["workflow_id"]) in (
                ("push", PUSH, 434127384), ("workflow_dispatch", UPDATE, 434127385))
            and run["repository"]["id"] == run["head_repository"]["id"] == RID
            and run["head_branch"] == "main" and run["status"] == "completed"
            and run["id"] == int(run_id) and run["run_attempt"] == int(attempt),
            "wrong producer run")
    jobs = api(url + "/jobs?per_page=100")
    name = "publish / qualify" if event == "push" else "backfill / publish / qualify"
    qualifiers = [j for j in jobs["jobs"] if j["name"] == name]
    require(jobs["total_count"] == len(jobs["jobs"]) and len(qualifiers) == 1
            and qualifiers[0]["conclusion"] == "success", "missing successful qualification")
    job = qualifiers[0]

    def produced(artifact):
        source = artifact["workflow_run"]
        return (not artifact["expired"] and source["id"] == run["id"]
                and source["repository_id"] == source["head_repository_id"] == RID
                and source["head_sha"] == sha and source["head_branch"] == "main"
                and job["started_at"] <= artifact["created_at"] <= job["completed_at"])

    require(produced(ready), "handoff not from qualifying job")
    try:
        publisher = file(env["GITHUB_SHA"], PUSH)
        require(file(sha, PUSH) == publisher, "publisher workflow changed")
        pins = re.findall(rb"treyturner/gha/\.github/workflows/deliver.yml@([a-f0-9]{40})", publisher)
        require(len(pins) == 1 and any(w["sha"] == pins[0].decode() and
                w["path"] == "treyturner/gha/.github/workflows/deliver.yml@" + w["sha"]
                for w in run["referenced_workflows"]), "wrong shared workflow")

        values = metadata(ready, "ready.json")
        shipment = api(f"actions/artifacts/{int(values['shipment'])}")
        require(produced(shipment) and shipment["name"] == f"container-accepted-v1-xerabora-{run_id}-{attempt}"
                and re.fullmatch("[0-9a-f]{64}", values["checksum"]), "wrong accepted shipment")

        original = dict(GITHUB_EVENT_NAME=event, GITHUB_RUN_ID=run_id, PRODUCER_ATTEMPT=attempt,
                        GITHUB_SHA=sha, GITHUB_WORKFLOW_SHA=sha, REQUEST=values["request"],
                        GITHUB_WORKFLOW_REF=f"{REPO}/{run['path']}@refs/heads/main",
                        SHIPMENT=str(shipment["id"]), CHECKSUM=values["checksum"])
        decision = decide(dict(env, **original))
        require(decision.request_run and decision.source.tag == tag, "original release no longer eligible")
    except Unverified as reason:
        # Only a verified handoff may receive a terminal policy block.
        # Transport errors propagate without a marker and can be retried.
        if "GITHUB_OUTPUT" in env:
            Path(env["RUNNER_TEMP"], "delivered.json").write_text(json.dumps(
                dict(status="blocked", ready=ready["id"], reason=str(reason))))
            with open(env["GITHUB_OUTPUT"], "a") as output:
                print(f"delivery=xerabora-blocked-{tag}-{run_id}-{attempt}", file=output)
        raise
    return original


if __name__ == "__main__":
    original = recover(os.environ)
    Path(os.environ["RUNNER_TEMP"], "original.json").write_text(json.dumps(original))
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        print("run=" + original["GITHUB_RUN_ID"], file=output)
        print("shipment=" + original["SHIPMENT"], file=output)
        print("checksum=" + original["CHECKSUM"], file=output)
