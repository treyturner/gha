# Container build and test

Use `treyturner/gha/actions/container-build-test` from an Ubuntu x64 GitHub-hosted job after checking out the caller and pinning the action to a reviewed commit.

```yaml
- uses: treyturner/gha/actions/container-build-test@<full-commit-sha>
  id: image
  with:
    image: example:ci
    cache-scope: example
    platforms: linux/amd64,linux/arm64
    expected-version: v1.0.0
    test-path: tests/smoke.sh
```

The action configures Docker's containerd image store, enables arm64 emulation when requested, and loads the built image locally. Each requested platform runs the caller's Bash script with the local tag, platform and expected version as three positional arguments. An optional expected version must match the OCI version label on every platform. Pass a unique cache scope for each invocation in a run. PR writes use branch-specific caches with a fallback to the default branch. Set `fresh: 'true'` for builds that intentionally refresh floating dependencies. This pulls the current base, disables layer reuse and skips cache import and export.

The `version` output is available after all tests pass. The [v1 diagnostic report](contracts/container-result.v1.schema.json) is available as `result-path` and as an Actions artifact named `container-result-v1-<scope>-<run>-<attempt>` with ID `result-id`. A failed build or test fails the action and records remaining platforms as skipped. An interrupted job may have no report. Verify run, attempt, PR and job independently before using a report for diagnosis. The report carries no release authority.

The action uses read-only repository access and needs no registry credentials. Run `python3 -m unittest discover -s tests` for failure-path tests. [CI](.github/workflows/test.yml) exercises the real multi-platform image and outputs.


## Explicit failure evidence

A caller can provide an executable `source-check` path relative to its checkout. It receives the expected version before Docker setup. Only when the check proves incompatible source should it write `incompatible=true` to `$GITHUB_OUTPUT` and fail. The action requires a failed check and a skipped build to report `failure_class: source`. Docker build failures remain unclassified.

After successfully observing a behavioral mismatch, a smoke script may write the line `assertion` to `$CONTAINER_ASSERTION_FILE` and exit 1. This yields `failure_class: assertion` for that platform. Never write the marker for timeouts, transport failures or failed commands. Each platform gets a fresh file. Without explicit evidence, the optional field is absent. These signals are diagnostic and require independent caller and run verification.

## Staged delivery rehearsal

[The reusable workflow](.github/workflows/container.yml) exercises two jobs on Ubuntu 24.04 with a stable `vX.Y.Z` version and both Linux architectures. [The fixture caller](.github/workflows/test.yml) shows the inputs. Keep both action pins in sync with the reviewed action commit when changing the actions. For external calls pin the workflow to a commit that contains those pins.

1. The qualification job checks out the caller without persisted credentials. With `shipment: 'true'` the build action compares the Buildx index with Docker's local descriptor. The smoke script receives that digest in place of the local tag. Docker saves the same index after both platforms pass. The optional report subject records the root, runnable child and config digests, attestation references and archive checksum. Attestation references identify content and convey no trust on their own.
2. The rehearsal job has no repository permissions or checkout. It downloads one accepted artifact by ID, checks the original job's report hash, identity, platform results and archive inventory, then starts a disposable loopback registry. Skopeo copies the entire index with digest preservation into three test repositories. The job reads back the root and child manifests and writes the original index bytes for each alias. It simulates a release interrupted at the third version tag, checks that latest waits for agreement, retries the missing tag and verifies that replay needs no writes. The registry disappears when the job ends.

The archive uses normal Actions retention and costs one upload and download per qualification. A rerun of just the rehearsal should reuse the successful job's artifact ID, checksum and producer attempt. A fresh rehearsal starts with an empty registry and repeats the interruption scenario. The default build action keeps the existing report-only behavior.

### Delivery for the xeRAbora pilot

[deliver.yml](.github/workflows/deliver.yml) is a separate entry point. Its qualification job resolves the requested tag and peeled commit, checks out the caller without persisted credentials, and builds once with both pins. For each platform the shared action reads the source commit from the image at `source-path` before running the caller's smoke script. This is evidence from the reviewed wrapper, not an independent signature.

The fresh delivery job has no caller checkout. It rechecks authority under the per-image writer lock and verifies the same-run shipment. It installs Skopeo, authenticates to the two fixed destinations using a temporary auth file, copies all descriptors with digest preservation and reconciles each alias by digest. It never runs the shipped code. The rehearsal and interruption test run only in fixture CI.

[The pilot policy](actions/container-publish/authority.py) checks the initiating repository, branch, event and workflow, original prepare job and artifact, producer file hashes, PR and release identity. Update the producer file hashes only after reviewing changes to the caller's updater. A repaired PR must retain the original request, pass checks on the final head and squash with the exact reviewed delta. An ordinary push lacking a trusted release request is dev-only. A backfill uses the current main wrapper. Unverifiable dispatches stop.

For a repair, an independent write-level approval or a clean owner-requested Codex review must cover the final head before merge. The latter requires both the authenticated OpenAI App summary with the full SHA and a matching unedited clean receipt on that PR. GitHub verifies the App identity but cannot distinguish individual Codex tasks. This policy only reads existing evidence. It neither requests reviews nor merges repairs. Both paths still require the same two-platform qualification.

Qualification of an authorized release stores a small immutable handoff tying the accepted artifact ID to the checksum and original request. Normal checks can resume a retained incomplete handoff. The recovery job checks the original caller and pinned workflow, successful qualifying job, run, attempt and artifact metadata, and verifies authority again before transferring the original bytes. Recovery skips qualification and uses the same writer lock. A terminal receipt records successful delivery or a policy block. Native delivery-only rerun remains available. A newer wrapper blocks starting an old shipment. A partial immutable version can still finish if both retained candidates match and at least one version already matches. An existing different version digest stops delivery. The latest alias requires the designated stable upstream release and verifiable non-regression. See the delivery job summary for observed digests and writes.

Run `python3 -B -m unittest discover -s tests` for offline policy and diagnostic checks. The fixture uses three namespaces in a disposable Distribution registry. External authentication and provider behavior require separate verification.

### Mutable stable releases

For an amd64 image such as Beets, run the build action in a read-only `qualify` job with `shipment: 'true'`, the source commit, a version label and the caller smoke script. A separate main-branch job with a per-image writer lock and no checkout calls `container-publish` with `mode: mutable`. Pass the accepted artifact ID, checksum, original producer attempt, upstream repository, requested ref, upstream commit, expected version, test path and cache scope (image name). Only the publisher receives registry credentials.

The publisher verifies the exact platform, source, run and shipment, then stages the run-specific dev tag on GHCR, Docker Hub and Forgejo under the repository owner. A stable GitHub release matching the tested tag and commit can replace the version tag. Only the highest numeric stable release can advance `latest`, after version agreement. Non-release refs have a separate commit-based dev namespace. Rerun the failed delivery job to reuse the retained shipment. A newer run-specific tag for that version or a superseded wrapper blocks stale writers. The two-platform pilot retains its immutable-version policy.

For a v-prefixed caller that already publishes branch aliases, set
`named-dev: 'true'` and use the same ref for `request` and `expected-version`.
Use bare tags or `refs/heads/<branch>`. The writer rechecks the exact Git ref
and preserves lowercased aliases such as `feature-test-dev`. Branches cannot
claim a release-shaped alias. Only a bare stable tag can advance beyond dev.

For an upstream npm project with no release tags, `mode: mutable` and
`release-format: pinned-package` use the current main wrapper as release
authority. Set `pin-argument` to the Dockerfile ARG containing the full
upstream commit. Pass that SHA, the upstream repository and the package
version at the pin. The caller must compare the installed package version
with the expected version in its smoke. The writer verifies both immutable
files and publishes only to GHCR and Forgejo. Prereleases stop at dev.
Numeric versions can be refreshed, and a higher published version holds
`latest` back. No upstream branch lookup or Docker Hub token is needed.

For bare numeric releases such as DCSS, explicitly set `release-format: numeric`
in the mutable writer. This selects published `X.Y.Z` releases instead of the
default `vX.Y.Z`. Only the selected format participates in numeric ordering.
A verified tag without a matching stable release stops at `<tag>-dev`.
The caller keeps branch and commit tests out of the delivery job. Existing
single-platform manifests and indexes need no migration or version label.
The writer checks the published version tags and the upstream releases,
then replaces aliases with the exact verified index.

### Direct version tags

Use `mode: direct` for a versioned amd64 image published on a main push to GHCR and Forgejo under the repository owner. The read-only `build-push` job runs the shared build action with a version label such as `8.5.13-fpm`, a matching smoke script, a cache scope equal to the image name and local tag `<scope>:ci`. Enable shipment only on pushes. PRs and manual tests need no image transfer.

Serialize main pushes. A fresh job without checkout passes the shipment ID, receipt checksum, original producer attempt, scope, expected version, test path and Forgejo token to the publisher. Give it Actions read access to check the latest main push for that workflow and packages write for GHCR. It reconciles the exact tested index at both version tags, without intermediate aliases. Rerun just the failed publication job to fill missing destinations while the accepted shipment is retained. Another push to the workflow supersedes the old run. Ignored paths and manual checks do not consume the retry.

### Same-runner native images

Use `actions/container-load` for an amd64 image that must stay in the
caller's Docker store for integration tests or dependent builds. Keep
the builder and local tests in the caller. After tests and registry login,
pass the tested tag as `candidate-ref`, the load step's `imageid` and
newline-delimited destination `refs` to `actions/container-push`.
It verifies the local identity and returns a registry digest after checking
each push. Use that digest for dependent builds. For ordered registry
phases, pass the first phase's digest as `expected-digest` to the next.
This path does not export an archive or supply registry credentials.
