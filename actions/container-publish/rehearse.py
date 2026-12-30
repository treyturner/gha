"""Exercise the shared publisher against a disposable Distribution registry."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from threading import Thread

from publish import Release, publish, publish_direct, verify_bundle
from registry import Registry


@contextmanager
def distribution():
    with tempfile.TemporaryDirectory() as root:
        config = Path(root) / "registry.yml"
        config.write_text(json.dumps({
            "version": "0.1",
            "storage": {"filesystem": {"rootdirectory": root}},
            "http": {"addr": "127.0.0.1:0"},
        }))
        with subprocess.Popen(["docker-registry", "serve", config], text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as proc:
            try:
                for line in proc.stdout:
                    match = re.search(r"listening on 127\.0\.0\.1:(\d+)", line)
                    if match:
                        Thread(target=proc.stdout.read, daemon=True).start()
                        yield int(match[1])
                        return
                raise RuntimeError("registry did not start")
            finally:
                proc.terminate()
                proc.wait()


class LocalRegistry(Registry):
    def __init__(self, port, archive):
        super().__init__(archive)
        self.host = f"127.0.0.1:{port}"

    def run(self, command, *args):
        options = []
        for arg in args:
            if arg.startswith("docker://"):
                if not arg.startswith("docker://" + self.host + "/"):
                    raise ValueError("expected disposable registry")
                if command != "copy":
                    options.append("--tls-verify=false")
                elif arg == args[-1]:
                    options.append("--dest-tls-verify=false")
                else:
                    options.append("--src-tls-verify=false")
        return super().run(command, *options, *args)


def exercise(result, registry):
    repos = tuple(f"{registry.host}/fixture/{name}" for name in "abc")
    version = result["expected_version"]
    release = Release(1, version, "a" * 40)
    digest = result["subject"]["index"]

    def attempt():
        receipt = publish(result, repos, registry, release=release, resolve=lambda tag: release)
        print(json.dumps(receipt))
        return receipt

    # Production addresses existing packages. Create those namespaces locally.
    for repo in repos:
        registry.copy(repo, "baseline", digest)

    # Direct mode copies the original shipment directly to its two final tags.
    # A already matches. Interrupt B once and recover without rewriting A.
    pair = tuple(f"{registry.host}/direct/{name}" for name in "ab")
    registry.copy(pair[0], version, digest)
    registry.copy(pair[1], "baseline", digest)
    copy = registry.copy

    def interrupt_copy(repo, tag, index):
        raise ConnectionError("simulated direct copy failure")

    registry.copy = interrupt_copy
    failed = publish_direct(result, pair, registry)
    registry.copy = copy
    retry = publish_direct(result, pair, registry)
    replay = publish_direct(result, pair, registry)
    if (failed["status"] != "version-incomplete" or failed["attempted"] != pair[1:]
            or retry["status"] != "complete" or retry["attempted"] != pair[1:]
            or replay["attempted"]):
        raise RuntimeError("direct delivery did not resume at the missing tag")
    print("Verified interrupted direct delivery, retry and no-op replay")

    # Seed matching A. B should succeed, C should fail once, latest must wait.
    staged = publish(result, repos, registry)
    print(json.dumps(staged))
    if staged["status"] != "dev-only":
        raise RuntimeError("failed to stage dev")
    registry.attach(repos[0], version, digest)
    attach = registry.attach

    def interrupted(repo, tag, index):
        if repo == repos[2] and tag == version:
            raise ConnectionError("simulated interruption")
        attach(repo, tag, index)

    registry.attach = interrupted
    partial = attempt()
    registry.attach = attach
    if (partial["status"] != "version-incomplete"
            or partial["phases"][-1]["attempted"] != repos[1:]
            or any(registry.read(repo, "latest") for repo in repos)):
        raise RuntimeError("did not hold latest on partial version")
    retry = attempt()
    if (retry["status"] != "complete" or retry["phases"][-2]["attempted"] != repos[2:]
            or any(step["attempted"] for step in retry["phases"][:-2])):
        raise RuntimeError("retry did not converge from the retained candidate")
    if registry.prior_versions(repos) != {digest: version}:
        raise RuntimeError("latest does not point to the verified version")
    replay = attempt()
    if replay["status"] != "complete" or any(step["attempted"] for step in replay["phases"]):
        raise RuntimeError("replay was not idempotent")


if __name__ == "__main__":
    env = os.environ
    directory = Path(env["BUNDLE"])
    result = verify_bundle(directory, env["CHECKSUM"], {
        "repository": env["GITHUB_REPOSITORY"], "run_id": int(env["GITHUB_RUN_ID"]),
        "attempt": int(env["PRODUCER_ATTEMPT"]), "checkout_sha": env["GITHUB_SHA"],
        "job": "qualify", "role": env["SCOPE"], "expected_version": env["VERSION"],
        "test_path": env["TEST_PATH"],
    })
    print(json.dumps(dict(shipment=int(env["SHIPMENT"]), repository=result["repository"],
                          checkout=result["checkout_sha"], subject=result["subject"])))
    with distribution() as port:
        exercise(result, LocalRegistry(port, directory / "image.tar"))
