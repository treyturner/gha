"""Resolve without write access, then independently verify under the writer lock."""

from dataclasses import asdict
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from authority import api, decide, file, pin, version, UPSTREAM
from publish import github_release, publish, verify_bundle
from registry import Registry

REPOS = ("ghcr.io/treyturner/xerabora", "forgejo.treyturner.info/treyturner/xerabora")
SCRIPT = ".github/actions/build-test/smoke-test.sh"


def current_wrapper(sha, decision, event):
    tip = api("commits/main")["sha"]
    if tip == sha:
        return True
    # A newer, pin-only release may have landed while this one was building.
    delta = api(f"compare/{sha}...{tip}")
    old, new = file(sha), file(tip)
    return (event == "push" and decision.request_run is not None and delta["status"] == "ahead"
            and [f["filename"] for f in delta["files"]] == ["Dockerfile"]
            and version(pin(old)) < version(pin(new))
            and old.replace(b"ARG UPSTREAM_REF=" + pin(old).encode(),
                            b"ARG UPSTREAM_REF=" + pin(new).encode(), 1) == new)


def login(host, user, token):
    subprocess.run(["skopeo", "login", "--username", user, "--password-stdin", host],
                   input=token, text=True, check=True, stdout=subprocess.DEVNULL)


def deliver(env, decision):
    root = Path(env["BUNDLE"])
    expected = {
        "repository": env["GITHUB_REPOSITORY"], "run_id": int(env["GITHUB_RUN_ID"]),
        "attempt": int(env["PRODUCER_ATTEMPT"]), "checkout_sha": env["GITHUB_SHA"],
        "head_sha": env["GITHUB_SHA"], "event": env["GITHUB_EVENT_NAME"],
        "workflow_ref": env["GITHUB_WORKFLOW_REF"], "workflow_sha": env["GITHUB_WORKFLOW_SHA"],
        "job": "qualify", "role": "xerabora", "image": "xerabora:ci", "test_path": SCRIPT,
        "expected_version": decision.source.tag,
        "source_commits": {p: decision.source.commit for p in ("linux/amd64", "linux/arm64")},
    }
    result = verify_bundle(root, env["CHECKSUM"], expected)
    current = current_wrapper(env["GITHUB_SHA"], decision, env["GITHUB_EVENT_NAME"])
    registry = Registry(root / "image.tar")
    with tempfile.TemporaryDirectory() as temp:
        os.environ["REGISTRY_AUTH_FILE"] = str(Path(temp) / "auth.json")
        login("ghcr.io", env["GITHUB_ACTOR"], env["GH_TOKEN"])
        login("forgejo.treyturner.info", env["FORGEJO_USER"] or "treyturner", env["FORGEJO_TOKEN"])
        release = decision.source if decision.request_run else None
        receipt = publish(result, REPOS, registry, release=release,
                          resolve=lambda tag: github_release(UPSTREAM, tag),
                          previous=registry.prior_versions,
                          superseded=not current,
                          replace_dev=registry.predecessor(REPOS, result) if current else None)
    receipt.update(shipment=int(env["SHIPMENT"]), checksum=env["CHECKSUM"],
                   checkout=env["GITHUB_SHA"], authority=asdict(decision))
    print(json.dumps(receipt))
    with open(env["GITHUB_STEP_SUMMARY"], "a") as summary:
        print("```json", json.dumps(receipt, indent=2), "```", sep="\n", file=summary)
    blocked = receipt["status"] in ("version-conflict", "wrapper-superseded", "release-changed",
                                     "dev-protected", "latest-protected")
    if release and (blocked or receipt["status"] in ("complete", "version-only")):
        kind = "blocked" if blocked else "delivered"
        Path(env["RUNNER_TEMP"], "delivered.json").write_text(json.dumps(receipt))
        with open(env["GITHUB_OUTPUT"], "a") as output:
            print(f"delivery=xerabora-{kind}-{release.tag}-{result['run_id']}-{result['attempt']}", file=output)
    if blocked:
        sys.exit("Delivery blocked by policy. Inspect the existing digests and authority.")
    if receipt["status"] not in ("complete", "version-only", "dev-only"):
        sys.exit("Delivery incomplete. The next release check can reconcile this shipment.")


if __name__ == "__main__":
    env = dict(os.environ)
    if env.get("RESUME"):
        env.update(json.loads(Path(env["RUNNER_TEMP"], "original.json").read_text()))
    decision = decide(env)
    if env.get("RESUME") and not decision.request_run:
        sys.exit("Recovery no longer authorized")
    if sys.argv[1] == "resolve":
        with open(env["GITHUB_OUTPUT"], "a") as out:
            if decision.request_run:
                print("authorized=true", file=out)
            print("version=" + decision.source.tag, file=out)
            print("commit=" + decision.source.commit, file=out)
            print("attempt=" + env["GITHUB_RUN_ATTEMPT"], file=out)
    elif sys.argv[1] == "deliver":
        deliver(env, decision)
    else:
        sys.exit("Unexpected operation")
