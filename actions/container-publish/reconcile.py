"""One pass over version tags for an already qualified, mirrored OCI index."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType


@dataclass(frozen=True)
class VersionResult:
    version: str
    digest: str
    before: Mapping[str, str | None]
    attempted: tuple[str, ...]
    after: Mapping[str, str | None]

    @property
    def complete(self):
        """Only a complete version can proceed to the separate freshness check."""
        return bool(self.before) and all(self.after.get(repo) == self.digest for repo in self.before)


def reconcile_version(repositories, version, digest, *, read, attach):
    """Run under the caller's writer lock after verifying candidate parity.

    read(repo, tag) returns the full index digest, None for confirmed absence,
    or raises on an unknown read. attach(repo, tag, digest) uses the immutable
    subject already present there. Never resolve a mutable dev tag on retry.
    """
    repos = tuple(repositories)
    if not repos or len(set(repos)) != len(repos):
        raise ValueError("expected distinct destinations")
    if not re.fullmatch(r"v?[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("expected a stable version tag")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        raise ValueError("expected a full index digest")

    def snapshot():
        return {repo: read(repo, version) for repo in repos}

    before = snapshot()
    attempted = []
    # Detect an existing conflict anywhere before creating even one new tag.
    if all(value in (None, digest) for value in before.values()):
        for repo, current in before.items():
            if current == digest:
                continue
            attempted.append(repo)
            try:
                attach(repo, version, digest)
            except OSError:
                # A lost response can conceal a successful write.
                pass
            if read(repo, version) != digest:
                break
    after = snapshot() if attempted else before
    return VersionResult(version, digest, MappingProxyType(before), tuple(attempted), MappingProxyType(after))
