"""Test the local images and emit diagnostic evidence, including on build failure."""

import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile

import receipt
import shipment


class AssertionFailure(Exception):
    pass


def smoke(image, platform, version, script):
    if version:
        actual = subprocess.check_output(
            ["docker", "image", "inspect", "--platform", platform, "--format",
             '{{ index .Config.Labels "org.opencontainers.image.version" }}', image],
            text=True,
        ).strip()
        if actual != version:
            raise ValueError(f"{platform}: expected version {version}, got {actual!r}")
    # Each invocation gets a fresh marker outside the checkout. Never infer
    # an assertion from a command's exit status or text in container logs.
    with tempfile.TemporaryDirectory() as directory:
        marker = Path(directory) / "assertion"
        env = dict(os.environ, CONTAINER_ASSERTION_FILE=str(marker))
        test = subprocess.run(["bash", "--", script, image, platform, version], env=env)
        if test.returncode == 1 and marker.is_file() and marker.read_bytes() == b"assertion\n":
            raise AssertionFailure(f"{platform}: smoke assertion failed")
        test.check_returncode()


def main():
    env = os.environ
    version = env["EXPECTED_VERSION"]
    image = env["IMAGE"]
    script = env["TEST_PATH"]
    if "\n" in version or "\r" in version:
        raise ValueError("expected-version must be a single line")
    platforms = dict.fromkeys(env["PLATFORMS"].split(","), "skipped")
    build = env["BUILD_OUTCOME"]
    result = receipt.identity(platforms, build)
    commit = env.get("UPSTREAM_COMMIT")

    if build == "skipped" and env.get("SOURCE_REJECTED") == "true":
        result.update(phase="build", failure_class="source")
    elif build == "success":
        result["phase"] = "test"
        export = env.get("EXPORT_SHIPMENT") == "true"
        tested = {}
        try:
            if export:
                image = shipment.index_digest(image, env["BUILD_DIGEST"])
            for platform in platforms:
                print(f"Testing {image} on {platform}", flush=True)
                try:
                    if export:
                        tested[platform] = shipment.manifest_digest(image, platform)
                    if commit:
                        actual = subprocess.check_output(
                            ["docker", "run", "--rm", "--network", "none", "--platform", platform,
                             "--entrypoint", "cat", image, env["SOURCE_PATH"]],
                            text=True,
                        ).strip()
                        if actual != commit:
                            raise ValueError(f"{platform}: upstream checkout differs from request")
                        result.setdefault("source_commits", {})[platform] = actual
                    smoke(image, platform, version, script)
                except (AssertionFailure, ValueError, OSError, subprocess.CalledProcessError) as error:
                    if isinstance(error, AssertionFailure):
                        result["failure_class"] = "assertion"
                    platforms[platform] = "failed"
                    print(error, file=sys.stderr)
                    break
                platforms[platform] = "passed"
            else:
                if export:
                    bundle = Path(tempfile.mkdtemp(dir=env["RUNNER_TEMP"]))
                    result["subject"] = shipment.export(bundle / "image.tar", image, tested)
                result["outcome"] = "passed"
        except (ValueError, OSError, subprocess.CalledProcessError, KeyError, tarfile.TarError) as error:
            print(f"Shipment verification failed: {error}", file=sys.stderr)
    elif build == "cancelled":
        result["outcome"] = "cancelled"

    report = receipt.write(result)
    with open(env["GITHUB_OUTPUT"], "a") as output:
        if result["outcome"] == "passed":
            print(f"version={version}", file=output)
            if "subject" in result:
                bundle_receipt = bundle / "result.json"
                bundle_receipt.write_bytes(report.read_bytes())
                print(f"bundle={bundle}", file=output)
                print(f"receipt-sha256={shipment.sha256(bundle_receipt)}", file=output)
    return 0 if result["outcome"] == "passed" else 1


if __name__ == "__main__":
    sys.exit(main())
