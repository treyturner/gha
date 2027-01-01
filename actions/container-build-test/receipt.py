"""Common v1 identity and output for loaded and multi-platform builds."""

import json
import os
from pathlib import Path
import re
import subprocess


def identity(platforms, build):
    env = os.environ
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", env["SCOPE"]):
        raise ValueError("invalid result role")
    event = json.loads(Path(env["GITHUB_EVENT_PATH"]).read_text())
    pr = event.get("pull_request", {})
    return {
        "schema": "container-result.v1",
        "repository": env["GITHUB_REPOSITORY"],
        "workflow_ref": env["GITHUB_WORKFLOW_REF"],
        "workflow_sha": env["GITHUB_WORKFLOW_SHA"],
        "event": env["GITHUB_EVENT_NAME"],
        "run_id": int(env["GITHUB_RUN_ID"]),
        "attempt": int(env["GITHUB_RUN_ATTEMPT"]),
        "job": env["GITHUB_JOB"],
        "pr": pr.get("number"),
        "head_sha": pr["head"]["sha"] if pr else env["GITHUB_SHA"],
        "checkout_sha": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        "role": env["SCOPE"],
        "image": env["IMAGE"],
        "expected_version": env["EXPECTED_VERSION"],
        "test_path": env["TEST_PATH"],
        "platforms": platforms,
        "phase": "build" if build == "failure" else "setup",
        "outcome": "failed",
    }


def write(result):
    env = os.environ
    report = Path(env["RUNNER_TEMP"]) / f"container-result-{env['SCOPE']}.json"
    report.write_text(json.dumps(result, indent=2) + "\n")
    with open(env["GITHUB_OUTPUT"], "a") as output:
        print(f"report={report}", file=output)
    return report
