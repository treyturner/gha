"""One pass over version tags for an already qualified, mirrored OCI index."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType


@dataclass(frozen=True)
class TagResult:
    tag: str
    digest: str
    before: Mapping[str, str | None]
    attempted: tuple[str, ...]
    after: Mapping[str, str | None]

    @property
    def complete(self):
        """Every destination must agree before advancing to the next phase."""
        return bool(self.before) and all(self.after.get(repo) == self.digest for repo in self.before)


def version_tag(tag):
    """Permit release versions and versioned runtime variants such as 8.5.13-fpm."""
    return (len(tag) <= 128 and not tag.endswith("-dev")
            and re.fullmatch(r"v?[0-9]+\.[0-9]+\.[0-9]+(?:-[a-z0-9][a-z0-9.-]*)?", tag))


def reconcile_tag(repositories, tag, digest, *, read, attach, replace=False, authorize=None, mutable_version=False):
    """Run under the caller's writer lock after verifying candidate parity.

    read(repo, tag) returns the full index digest, None for confirmed absence,
    or raises on an unknown read. attach(repo, tag, digest) uses the immutable
    subject already present there. Never resolve a mutable dev tag on retry.
    """
    repos = tuple(repositories)
    if not repos or len(set(repos)) != len(repos):
        raise ValueError("expected distinct destinations")
    if mutable_version and not version_tag(tag):
        raise ValueError("expected a mutable version tag")
    if replace and not (mutable_version or tag in ("latest", "dev") or tag.endswith("-dev")):
        raise ValueError("cannot replace an immutable tag")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        raise ValueError("expected a full index digest")

    def snapshot():
        return {repo: read(repo, tag) for repo in repos}

    before = snapshot()
    attempted = []
    # Detect an existing conflict anywhere before creating even one new tag.
    if replace or mutable_version or all(value in (None, digest) for value in before.values()):
        for repo, current in before.items():
            if current == digest:
                continue
            if authorize and not authorize(repo, current):
                break
            attempted.append(repo)
            try:
                attach(repo, tag, digest)
            except OSError:
                # A lost response can conceal a successful write.
                pass
            if read(repo, tag) != digest:
                break
    after = snapshot() if attempted else before
    return TagResult(tag, digest, MappingProxyType(before), tuple(attempted), MappingProxyType(after))


def reconcile_version(repositories, version, digest, *, read, attach):
    if not re.fullmatch(r"v?[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("expected a stable version tag")
    return reconcile_tag(repositories, version, digest, read=read, attach=attach)
