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

The action configures Docker's containerd image store, enables arm64 emulation when requested, and loads the built image locally. Each requested platform runs the caller's Bash script with the local tag, platform and expected version as three positional arguments. An optional expected version must match the OCI version label on every platform. Pass a unique cache scope for each invocation in a run. PR writes use branch-specific caches with a fallback to the default branch.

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

### Scope of the publisher

Only the loopback adapter is wired. The release identity in the rehearsal is synthetic. There is no production destination, token, or release trigger. A real caller would need to establish release authority and serialize all writers for the image. An accepted shipment alone permits only dev staging. Replacing an existing dev tag requires a verified predecessor. Existing version tags are immutable. Before each latest write the policy compares the selected release ID, tag and peeled commit with upstream's designated stable release and prevents downgrades using trusted prior version evidence. Missing freshness evidence leaves latest pending. Registry failures require readback and reconciliation against the original subject. Unknown reads stop the pass.

Run `python3 -B -m unittest discover -s tests` for local policy and diagnostic checks. The workflow also exercises real Docker, Skopeo and Distribution transfers. The three repositories share a local registry and do not establish compatibility with any external provider.
