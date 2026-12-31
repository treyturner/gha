"""Main-branch delivery of mutable versions, directly or via run-specific dev tags."""

import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from delivery import login
from publish import DEV_TAG, NUMERIC, STABLE, Release, dev_name, github_release, publish, publish_direct, verify_bundle
from registry import Registry


def stable_tags(upstream, pattern=STABLE):
    # A newly published patch on an old branch need not be the highest version.
    tags = subprocess.check_output([
        "gh", "api", "--paginate", f"repos/{upstream}/releases?per_page=100",
        "--jq", ".[] | select(.draft == false and .prerelease == false) | .tag_name",
    ], text=True).splitlines()
    return set(filter(pattern.fullmatch, tags))


def version_key(tag):
    return tuple(map(int, tag.removeprefix("v").split(".")))


def newest(upstream, pattern=STABLE):
    return github_release(upstream, max(stable_tags(upstream, pattern), key=version_key), pattern=pattern)


def selected_release(upstream, ref, pattern=STABLE):
    if pattern.fullmatch(ref) and ref in stable_tags(upstream, pattern):
        return github_release(upstream, ref, pattern=pattern)
    return None


def check_order(registry, repos, prefix, result, stable=STABLE):
    # The writer lock serializes updates. A delayed older job must not undo them.
    pattern = re.compile(re.escape(prefix) + r"-dev-([0-9]+)\.([0-9]+)")
    published = set()
    for repo in repos:
        for tag in registry.tags(repo):
            if stable.fullmatch(tag):
                published.add(tag)
            match = pattern.fullmatch(tag)
            if match and tuple(map(int, match.groups())) > (result["run_id"], result["attempt"]):
                raise ValueError("a newer shipment already started for this version")
    # A withdrawn upstream release must not turn a backfill into a downgrade.
    return max(published, key=version_key, default=None)


def require_current_push(env):
    # Check the latest push of this workflow, so an ignored README change does
    # not strand a partial transfer. The caller serializes main pushes.
    workflow = env["GITHUB_WORKFLOW_REF"].split("@")[0].split("/")[-1]
    path = (f"repos/{env['GITHUB_REPOSITORY']}/actions/workflows/{workflow}/runs"
            "?event=push&branch=main&per_page=1")
    latest = json.loads(subprocess.check_output(["gh", "api", path]))["workflow_runs"][0]
    if latest["id"] != int(env["GITHUB_RUN_ID"]) or latest["head_sha"] != env["GITHUB_SHA"]:
        raise ValueError("a different push owns the current version")


def deliver(env):
    repo, sha, scope = env["GITHUB_REPOSITORY"], env["GITHUB_SHA"], env["SCOPE"]
    owner = repo.split("/")[0].lower()
    if env["MODE"] not in ("mutable", "direct", "dev-only"):
        raise ValueError("unknown delivery mode")
    dev_only = env["MODE"] == "dev-only"
    direct = env["MODE"] == "direct" or dev_only
    events = ("push",) if direct else ("push", "workflow_dispatch")
    if (env["GITHUB_REF"] != "refs/heads/main" or env["GITHUB_EVENT_NAME"] not in events
            or not re.fullmatch("[a-z0-9][a-z0-9._-]*", scope)
            or (not direct and not re.fullmatch("[0-9a-f]{40}", env["COMMIT"]))):
        raise ValueError("expected a main build with an image name and pinned source")
    root = Path(env["BUNDLE"])
    expected = {
        "repository": repo, "run_id": int(env["GITHUB_RUN_ID"]), "attempt": int(env["PRODUCER_ATTEMPT"]),
        "checkout_sha": sha, "head_sha": sha, "event": env["GITHUB_EVENT_NAME"],
        "workflow_ref": env["GITHUB_WORKFLOW_REF"], "workflow_sha": env["GITHUB_WORKFLOW_SHA"],
        "job": "build-push" if direct else "qualify", "role": scope, "image": scope + ":ci",
        "test_path": env["TEST_PATH"], "expected_version": env["VERSION"],
    }
    if not direct:
        expected["source_commits"] = {"linux/amd64": env["COMMIT"]}
    platforms = ("linux/amd64", "linux/arm64") if dev_only else ("linux/amd64",)
    result = verify_bundle(root, env["CHECKSUM"], expected, platforms=platforms)

    registry = Registry(root / "image.tar")
    hub = not direct and env["RELEASE_FORMAT"] != "pinned-package"
    hosts = ("ghcr.io", "docker.io", "forgejo.treyturner.info") if hub else ("ghcr.io", "forgejo.treyturner.info")
    repos = tuple(f"{host}/{owner}/{scope}" for host in hosts)
    with tempfile.TemporaryDirectory() as temp:
        os.environ["REGISTRY_AUTH_FILE"] = str(Path(temp) / "auth.json")
        login("ghcr.io", env["GITHUB_ACTOR"], env["GH_TOKEN"])
        login("forgejo.treyturner.info", owner, env["FORGEJO_TOKEN"])
        if direct:
            require_current_push(env)
            receipt = publish_direct(result, repos, registry, dev_only=dev_only)
        else:
            if hub:
                login("docker.io", env["HUB_USER"], env["HUB_TOKEN"])
            receipt = stage(env, result, repos, registry)
            receipt.update(source=env["COMMIT"], ref=env["REQUEST"] or env["COMMIT"])
    receipt.update(shipment=int(env["SHIPMENT"]), checksum=env["CHECKSUM"], checkout=sha,
                   version=env["VERSION"])
    print(json.dumps(receipt))
    with open(env["GITHUB_STEP_SUMMARY"], "a") as summary:
        print("```json", json.dumps(receipt, indent=2), "```", sep="\n", file=summary)
    if receipt["status"] not in ("complete", "version-only", "dev-only"):
        raise SystemExit("Incomplete delivery. Rerun the failed publisher to reuse this shipment.")


def require_current_wrapper(env):
    path = f"repos/{env['GITHUB_REPOSITORY']}/commits/main"
    tip = subprocess.check_output(["gh", "api", path, "--jq", ".sha"], text=True)
    if tip.strip() != env["GITHUB_SHA"]:
        raise ValueError("wrapper has been superseded")


def stage_package(env, result, repos, registry):
    """A reviewed wrapper pin is the release authority for an untagged npm project."""
    version, commit, arg = env["VERSION"], env["COMMIT"], env["PIN_ARGUMENT"]
    if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", arg):
        raise ValueError("expected a Dockerfile pin argument")
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[a-zA-Z0-9]+(?:[.-][a-zA-Z0-9]+)*)?", version):
        raise ValueError("invalid package version")

    def contents(repo, path, sha):
        return subprocess.check_output([
            "gh", "api", f"repos/{repo}/contents/{path}?ref={sha}",
            "-H", "Accept: application/vnd.github.raw+json",
        ], text=True)

    # Both files are addressed by immutable commit. Only the wrapper tip can move.
    wrapper = contents(env["GITHUB_REPOSITORY"], "Dockerfile", env["GITHUB_SHA"])
    if re.findall(rf"^ARG {arg}=(.*)$", wrapper, re.MULTILINE) != [commit]:
        raise ValueError("tested commit differs from the wrapper pin")
    if json.loads(contents(env["UPSTREAM"], "package.json", commit))["version"] != version:
        raise ValueError("tested version differs from the pinned package")

    highest = check_order(registry, repos, version, result, NUMERIC)
    stable = NUMERIC.fullmatch(version)
    release = Release(None, version, commit) if stable else None

    def resolve(tag):
        require_current_wrapper(env)
        return release

    if not stable:
        require_current_wrapper(env)
    return publish(result, repos, registry, mutable=True, pattern=NUMERIC,
                   release=release, resolve=resolve, dev_prefix=None if stable else version,
                   hold_latest=bool(stable and highest and version_key(highest) > version_key(version)))


def stage(env, result, repos, registry):
    if env["RELEASE_FORMAT"] == "pinned-package":
        return stage_package(env, result, repos, registry)
    upstream, ref = env["UPSTREAM"], env["REQUEST"]
    pattern = {"v-prefixed": STABLE, "numeric": NUMERIC}[env["RELEASE_FORMAT"]]
    release = selected_release(upstream, ref, pattern)
    if release and (release.commit != env["COMMIT"] or ref != env["VERSION"]):
        raise ValueError("release does not match the tested source")
    prefix = None
    if not release:
        prefix = "ref-" + env["COMMIT"]
        if pattern is NUMERIC or env.get("NAMED_DEV") == "true":
            branch = pattern is STABLE and ref.startswith("refs/heads/")
            source = ref if branch else "refs/tags/" + ref
            prefix = ref if pattern is NUMERIC else dev_name(ref)
            if (ref != env["VERSION"] or not DEV_TAG.fullmatch(prefix)
                    or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_./-]*", ref)):
                raise ValueError("expected the tested upstream ref")
            if ref != prefix and pattern.fullmatch(prefix):
                raise ValueError("dev alias would shadow a stable tag")
            commit = subprocess.check_output([
                "gh", "api", f"repos/{upstream}/commits/{source}", "--jq", ".sha",
            ], text=True).strip()
            if commit != env["COMMIT"]:
                raise ValueError("upstream ref changed after qualification")
    highest = check_order(registry, repos, prefix or ref, result, pattern)
    require_current_wrapper(env)

    def resolve(tag):
        return github_release(upstream, tag, pattern=pattern) if tag else newest(upstream, pattern)

    return publish(result, repos, registry, mutable=True, pattern=pattern,
                   dev_prefix=prefix, release=release, resolve=resolve,
                   hold_latest=bool(release and highest and version_key(highest) > version_key(ref)))


if __name__ == "__main__":
    deliver(os.environ)
