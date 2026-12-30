"""Test the local images and emit diagnostic evidence, including on build failure."""

import json
import os
from pathlib import Path
import subprocess
import sys


def smoke(image, platform, version, script):
    if version:
        actual = subprocess.check_output(
            ["docker", "image", "inspect", "--platform", platform, "--format",
             '{{ index .Config.Labels "org.opencontainers.image.version" }}', image],
            text=True,
        ).strip()
        if actual != version:
            raise ValueError(f"{platform}: expected version {version}, got {actual!r}")
    subprocess.run(["bash", "--", script, image, platform, version], check=True)


def main():
    env = os.environ
    event = json.loads(Path(env["GITHUB_EVENT_PATH"]).read_text())
    pr = event.get("pull_request", {})
    version = env["EXPECTED_VERSION"]
    image = env["IMAGE"]
    script = env["TEST_PATH"]
    if "\n" in version or "\r" in version:
        raise ValueError("expected-version must be a single line")
    platforms = dict.fromkeys(env["PLATFORMS"].split(","), "skipped")
    build = env["BUILD_OUTCOME"]
    result = {
        "schema": "container-result.v1",
        "repository": env["GITHUB_REPOSITORY"],
        "workflow_ref": env["GITHUB_WORKFLOW_REF"],
        "workflow_sha": env["GITHUB_WORKFLOW_SHA"],
        "event": env["GITHUB_EVENT_NAME"],
        "run_id": int(env["GITHUB_RUN_ID"]),
        "attempt": int(env["GITHUB_RUN_ATTEMPT"]),
        "job": env["GITHUB_JOB"],
        "pr": pr.get("number"),
        "head_sha": pr["head"]["sha"] if pr else env["GITHUB_SHA"],
        "checkout_sha": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        "role": env["SCOPE"],
        "image": image,
        "expected_version": version,
        "test_path": script,
        "platforms": platforms,
        "phase": "build" if build == "failure" else "setup",
        "outcome": "failed",
    }

    if build == "success":
        result["phase"] = "test"
        for platform in platforms:
            print(f"Testing {image} on {platform}", flush=True)
            try:
                smoke(image, platform, version, script)
            except (ValueError, OSError, subprocess.CalledProcessError) as error:
                platforms[platform] = "failed"
                print(error, file=sys.stderr)
                break
            platforms[platform] = "passed"
        else:
            result["outcome"] = "passed"
    elif build == "cancelled":
        result["outcome"] = "cancelled"

    report = Path(env["RUNNER_TEMP"]) / f"container-result-{env['SCOPE']}.json"
    report.write_text(json.dumps(result, indent=2) + "\n")
    with open(env["GITHUB_OUTPUT"], "a") as output:
        print(f"report={report}", file=output)
        if result["outcome"] == "passed":
            print(f"version={version}", file=output)
    return 0 if result["outcome"] == "passed" else 1


if __name__ == "__main__":
    sys.exit(main())
