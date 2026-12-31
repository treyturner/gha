"""Reconcile an authorized shipment under the caller's per-image writer lock."""

from dataclasses import dataclass
import json
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "container-build-test"))
from shipment import inventory, sha256
from reconcile import reconcile_tag


STABLE = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+")
NUMERIC = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
DEV_TAG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")


def dev_name(ref):
    name = ref.removeprefix("refs/heads/").lower()
    return re.sub(r"[^a-z0-9._]+", "-", name).strip("-")


@dataclass(frozen=True)
class Release:
    id: int | None  # No GitHub Release ID for reviewed package pins.
    tag: str
    commit: str


def github_release(repository, tag=None, *, pattern=STABLE):
    """Resolve either the selected stable tag or GitHub's current stable release."""
    def get(path):
        return json.loads(subprocess.check_output(["gh", "api", f"repos/{repository}/{path}"]))

    release = get("releases/latest" if tag is None else "releases/tags/" + tag)
    name = release["tag_name"]
    if (release["draft"] or release["prerelease"] or (tag and name != tag)
            or not pattern.fullmatch(name)):
        raise ValueError("not a stable release")
    ref = get("git/ref/tags/" + name)["object"]
    if ref["type"] == "tag":
        ref = get("git/tags/" + ref["sha"])["object"]
    if ref["type"] != "commit" or not re.fullmatch("[0-9a-f]{40}", ref["sha"]):
        raise ValueError("expected a peeled commit")
    return Release(release["id"], name, ref["sha"])


def verify_bundle(directory, checksum, expected, *, platforms=("linux/amd64", "linux/arm64")):
    """Verify job-bound evidence before invoking any destination client."""
    receipt = directory / "result.json"
    if sha256(receipt) != checksum:
        raise ValueError("receipt checksum mismatch")
    result = json.loads(receipt.read_bytes())
    for field, value in expected.items():
        if result.get(field) != value:
            raise ValueError(f"unexpected producer field: {field}")
    if (result["schema"] != "container-result.v1" or result["outcome"] != "passed"
            or result["phase"] != "test" or "failure_class" in result
            or result["platforms"] != dict.fromkeys(platforms, "passed")):
        raise ValueError("shipment lacks passing platform results")
    subject = result["subject"]
    tested = {p: child["manifest"] for p, child in subject["platforms"].items()}
    if set(tested) != set(platforms):
        raise ValueError("archive platform set differs from qualification")
    if inventory(directory / "image.tar", subject["index"], tested) != subject:
        raise ValueError("archive differs from the tested image")
    return result


def publish_direct(result, repositories, registry, *, dev_only=False):
    """Copy the accepted archive straight to each final tag under the caller lock."""
    subject = result["subject"]
    repos = tuple(repositories)
    tag = "dev" if dev_only else result["expected_version"]
    step = reconcile_tag(repos, tag, subject["index"], read=registry.read, attach=registry.copy,
                         replace=dev_only, mutable_version=not dev_only)
    if step.complete:
        registry.verify(repos, subject)
    return dict(status="complete" if step.complete else "version-incomplete",
                index=subject["index"], run_id=result["run_id"], attempt=result["attempt"],
                tag=step.tag, before=dict(step.before), attempted=step.attempted, after=dict(step.after))


def publish(result, repositories, registry, *, release=None, resolve=None, previous=None,
            replace_dev=None, superseded=False, mutable=False, dev_prefix=None, hold_latest=False,
            pattern=STABLE):
    """Return observed receipts. A build report alone can only stage dev.

    The trusted caller supplies any authorized release and prior digest-to-tag
    evidence. Neither is inferred from a report or a mutable registry alias.
    """
    version, digest = result["expected_version"], result["subject"]["index"]
    if dev_prefix is not None:
        named_tag = dev_prefix in (version, dev_name(version)) and DEV_TAG.fullmatch(dev_prefix)
        if release or not mutable or not (named_tag or re.fullmatch(r"ref-[a-f0-9]{40}", dev_prefix)):
            raise ValueError("invalid dev-only prefix")
    elif not pattern.fullmatch(version) or (pattern is NUMERIC and not mutable):
        raise ValueError("expected a stable release tag")
    if release and (release.tag != version or resolve(version) != release):
        raise ValueError("release identity changed")
    repos = tuple(repositories)
    candidate = f"candidate-{version}-{result['run_id']}-{result['attempt']}-{digest[7:19]}"
    if mutable:
        if superseded:
            raise ValueError("cannot resume a superseded mutable version")
        candidate = f"{dev_prefix or version}-dev-{result['run_id']}.{result['attempt']}"
        if len(candidate) > 128:
            raise ValueError("run-specific dev tag is too long")
    history = []

    def record(step):
        history.append(dict(tag=step.tag, before=dict(step.before), attempted=step.attempted,
                            after=dict(step.after), complete=step.complete))
        return step.complete

    def finish(status):
        return dict(status=status, index=digest, candidate=candidate, phases=history,
                    run_id=result["run_id"], attempt=result["attempt"])

    if release and not mutable:
        existing = {repo: registry.read(repo, version) for repo in repos}
        if any(value not in (None, digest) for value in existing.values()):
            return dict(finish("version-conflict"), existing=existing)

    if superseded:
        # A previous pass already verified dev parity and started the immutable
        # version phase. Finish that phase without rolling back newer dev tags.
        if not release or digest not in existing.values() or any(
                registry.read(repo, candidate) != digest for repo in repos):
            return finish("wrapper-superseded")
        registry.verify(repos, result["subject"])
    else:
        if not record(reconcile_tag(repos, candidate, digest, read=registry.read, attach=registry.copy)):
            return finish("candidate-incomplete")
        registry.verify(repos, result["subject"])

        # Mutable callers already checked the run order under the writer lock.
        def allowed(repo, current):
            return mutable or current in (None, digest, replace_dev)

        dev = (dev_prefix or version) + "-dev"
        existing = {repo: registry.read(repo, dev) for repo in repos}
        if not all(allowed(repo, current) for repo, current in existing.items()):
            return dict(finish("dev-protected"), existing=existing)
        if not record(reconcile_tag(repos, dev, digest, read=registry.read,
                                    attach=registry.attach, replace=True, authorize=allowed)):
            return finish("dev-incomplete")
        if release is None:
            return finish("dev-only")
    if resolve(version) != release:
        return finish("release-changed")
    if not record(reconcile_tag(repos, version, digest, read=registry.read, attach=registry.attach,
                                mutable_version=mutable)):
        return finish("version-incomplete")

    if hold_latest:
        return finish("version-only")
    if callable(previous):
        # Historical backfills do not need provenance for an unrelated latest.
        try:
            newest = resolve(None)
        except (OSError, subprocess.CalledProcessError, ValueError):
            return finish("latest-pending")
        if newest != release:
            if newest.tag == version or any(registry.read(r, "latest") == digest for r in repos):
                return finish("latest-pending")
            return finish("version-only")
        previous = previous(repos)

    def older(current):
        if mutable or current in (None, digest):
            return True
        prior = (previous or {}).get(current)
        if not prior or not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", prior):
            return False
        return tuple(map(int, prior[1:].split("."))) < tuple(map(int, version[1:].split(".")))

    existing = {repo: registry.read(repo, "latest") for repo in repos}
    if not all(older(current) for current in existing.values()):
        return dict(finish("latest-protected"), existing=existing)

    reason = "latest-pending"

    def fresh(repo, current):
        nonlocal reason
        try:
            newest = resolve(None)
        except (OSError, subprocess.CalledProcessError, ValueError):
            return False
        if newest != release:
            if newest.tag != version:
                reason = "version-only"
            return False
        return older(current)

    if record(reconcile_tag(repos, "latest", digest, read=registry.read, attach=registry.attach,
                            replace=True, authorize=fresh)):
        return finish("complete")
    return finish("latest-pending" if digest in history[-1]["after"].values() else reason)
