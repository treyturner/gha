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
