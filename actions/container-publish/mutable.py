"""Main-branch releases with mutable version tags and run-specific dev tags."""

import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from delivery import login
from publish import github_release, publish, verify_bundle
from registry import Registry

STABLE = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+")


def newest(upstream):
    # A newly published patch on an old branch need not be the highest version.
    tags = subprocess.check_output([
        "gh", "api", "--paginate", f"repos/{upstream}/releases?per_page=100",
        "--jq", ".[] | select(.draft == false and .prerelease == false) | .tag_name",
    ], text=True).splitlines()
    highest = max(filter(STABLE.fullmatch, tags), key=lambda tag: tuple(map(int, tag[1:].split("."))))
    return github_release(upstream, highest)


def check_order(registry, repos, prefix, result):
    # The writer lock serializes updates. A delayed older job must not undo them.
    pattern = re.compile(re.escape(prefix) + r"-dev-([0-9]+)\.([0-9]+)")
    for repo in repos:
        for tag in registry.tags(repo):
            match = pattern.fullmatch(tag)
            if match and tuple(map(int, match.groups())) > (result["run_id"], result["attempt"]):
                raise ValueError("a newer shipment already started for this version")


def deliver(env):
    repo, sha, scope = env["GITHUB_REPOSITORY"], env["GITHUB_SHA"], env["SCOPE"]
    owner = repo.split("/")[0].lower()
    if (env["GITHUB_REF"] != "refs/heads/main" or env["GITHUB_EVENT_NAME"] not in ("push", "workflow_dispatch")
            or not re.fullmatch("[a-z0-9][a-z0-9._-]*", scope)
            or not re.fullmatch("[0-9a-f]{40}", env["COMMIT"])):
        raise ValueError("expected a main build with an image name and pinned source")
    root = Path(env["BUNDLE"])
    result = verify_bundle(root, env["CHECKSUM"], {
        "repository": repo, "run_id": int(env["GITHUB_RUN_ID"]), "attempt": int(env["PRODUCER_ATTEMPT"]),
        "checkout_sha": sha, "head_sha": sha, "event": env["GITHUB_EVENT_NAME"],
        "workflow_ref": env["GITHUB_WORKFLOW_REF"], "workflow_sha": env["GITHUB_WORKFLOW_SHA"],
        "job": "qualify", "role": scope, "image": scope + ":ci", "test_path": env["TEST_PATH"],
        "expected_version": env["VERSION"], "source_commits": {"linux/amd64": env["COMMIT"]},
    }, platforms=("linux/amd64",))

    upstream, ref = env["UPSTREAM"], env["REQUEST"]
    release = github_release(upstream, ref) if STABLE.fullmatch(ref) else None
    if release and (release.commit != env["COMMIT"] or ref != env["VERSION"]):
        raise ValueError("release does not match the tested source")
    prefix = None if release else "ref-" + env["COMMIT"]
    registry = Registry(root / "image.tar")
    repos = tuple(f"{host}/{owner}/{scope}" for host in ("ghcr.io", "docker.io", "forgejo.treyturner.info"))
    with tempfile.TemporaryDirectory() as temp:
        os.environ["REGISTRY_AUTH_FILE"] = str(Path(temp) / "auth.json")
        login("ghcr.io", env["GITHUB_ACTOR"], env["GH_TOKEN"])
        login("docker.io", env["HUB_USER"], env["HUB_TOKEN"])
        login("forgejo.treyturner.info", owner, env["FORGEJO_TOKEN"])
        check_order(registry, repos, prefix or ref, result)
        tip = subprocess.check_output(["gh", "api", f"repos/{repo}/commits/main", "--jq", ".sha"], text=True)
        if tip.strip() != sha:
            raise ValueError("wrapper has been superseded")
        receipt = publish(result, repos, registry, mutable=True, dev_prefix=prefix, release=release,
                          resolve=lambda tag: github_release(upstream, tag) if tag else newest(upstream))
    receipt.update(shipment=int(env["SHIPMENT"]), checksum=env["CHECKSUM"], checkout=sha,
                   source=env["COMMIT"], ref=ref, version=env["VERSION"])
    print(json.dumps(receipt))
    with open(env["GITHUB_STEP_SUMMARY"], "a") as summary:
        print("```json", json.dumps(receipt, indent=2), "```", sep="\n", file=summary)
    if receipt["status"] not in ("complete", "version-only", "dev-only"):
        raise SystemExit("Incomplete delivery. Rerun the failed publisher to reuse this shipment.")


if __name__ == "__main__":
    deliver(os.environ)
