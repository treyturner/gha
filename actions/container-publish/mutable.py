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


def stable_tags(upstream):
    # A newly published patch on an old branch need not be the highest version.
    tags = subprocess.check_output([
        "gh", "api", "--paginate", f"repos/{upstream}/releases?per_page=100",
        "--jq", ".[] | select(.draft == false and .prerelease == false) | .tag_name",
    ], text=True).splitlines()
    return set(filter(STABLE.fullmatch, tags))


def version_key(tag):
    return tuple(map(int, tag[1:].split(".")))


def newest(upstream):
    return github_release(upstream, max(stable_tags(upstream), key=version_key))


def selected_release(upstream, ref):
    if STABLE.fullmatch(ref) and ref in stable_tags(upstream):
        return github_release(upstream, ref)
    return None


def check_order(registry, repos, prefix, result):
    # The writer lock serializes updates. A delayed older job must not undo them.
    pattern = re.compile(re.escape(prefix) + r"-dev-([0-9]+)\.([0-9]+)")
    published = set()
    for repo in repos:
        for tag in registry.tags(repo):
            if STABLE.fullmatch(tag):
                published.add(tag)
            match = pattern.fullmatch(tag)
            if match and tuple(map(int, match.groups())) > (result["run_id"], result["attempt"]):
                raise ValueError("a newer shipment already started for this version")
    # A withdrawn upstream release must not turn a backfill into a downgrade.
    return max(published, key=version_key, default=None)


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
    release = selected_release(upstream, ref)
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
        highest = check_order(registry, repos, prefix or ref, result)
        tip = subprocess.check_output(["gh", "api", f"repos/{repo}/commits/main", "--jq", ".sha"], text=True)
        if tip.strip() != sha:
            raise ValueError("wrapper has been superseded")
        receipt = publish(result, repos, registry, mutable=True, dev_prefix=prefix, release=release,
                          hold_latest=bool(release and highest and version_key(highest) > version_key(ref)),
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
