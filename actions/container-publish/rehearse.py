"""Exercise the shared publisher against a disposable Distribution registry."""

from contextlib import contextmanager
from hashlib import sha256
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from threading import Thread

from publish import Release, publish, verify_bundle
from shipment import OCI_INDEX, OCI_MANIFEST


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


class LocalRegistry:
    def __init__(self, port, archive):
        self.port = port
        self.archive = archive

    def manifest(self, repo, reference, body=None):
        conn = HTTPConnection("127.0.0.1", self.port)
        path = f"/v2/{repo}/manifests/{reference}"
        try:
            if body is None:
                conn.request("GET", path, headers={"Accept": f"{OCI_INDEX}, {OCI_MANIFEST}"})
            else:
                conn.request("PUT", path, body, {"Content-Type": OCI_INDEX})
            response = conn.getresponse()
            data = response.read()
            if response.status == 404 and body is None:
                errors = json.loads(data)["errors"]
                if errors and all(e["code"] in ("MANIFEST_UNKNOWN", "NAME_UNKNOWN") for e in errors):
                    return None
            if response.status != (200 if body is None else 201):
                raise OSError(f"{path}: HTTP {response.status}")
            return data
        finally:
            conn.close()

    def read(self, repo, reference):
        data = self.manifest(repo, reference)
        return None if data is None else "sha256:" + sha256(data).hexdigest()

    def copy(self, repo, tag, digest):
        cmd = ["skopeo", "copy", "--all", "--preserve-digests", "--dest-tls-verify=false",
               "oci-archive:" + str(self.archive), f"docker://127.0.0.1:{self.port}/{repo}:{tag}"]
        if subprocess.run(cmd, stdout=subprocess.DEVNULL).returncode:
            raise OSError("copy failed, check destination before retry")

    def verify(self, repos, subject):
        for repo in repos:
            for digest in [subject["index"], *subject["attestations"],
                           *(child["manifest"] for child in subject["platforms"].values())]:
                if self.read(repo, digest) != digest:
                    raise ValueError(f"{repo}: missing or rewritten descriptor {digest}")

    def attach(self, repo, tag, digest):
        data = self.manifest(repo, digest)
        if data is None or "sha256:" + sha256(data).hexdigest() != digest:
            raise ValueError("index changed before aliasing")
        self.manifest(repo, tag, data)


def exercise(result, registry):
    repos = ("fixture/a", "fixture/b", "fixture/c")
    version = result["expected_version"]
    release = Release(1, version, "a" * 40)
    digest = result["subject"]["index"]

    def attempt():
        receipt = publish(result, repos, registry, release=release, resolve=lambda tag: release)
        print(json.dumps(receipt))
        return receipt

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
