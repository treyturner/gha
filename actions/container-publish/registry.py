"""OCI index transfer with the runner's Skopeo auth file and strict readback."""

import hashlib
import json
import re
import subprocess


class Registry:
    def __init__(self, archive):
        self.archive = archive

    @staticmethod
    def run(command, *args):
        return subprocess.check_output(["skopeo", command, *args], stderr=subprocess.PIPE)

    def tags(self, repo):
        return json.loads(self.run("list-tags", "docker://" + repo))["Tags"] or []

    def read(self, repo, reference):
        separator = "@" if reference.startswith("sha256:") else ":"
        try:
            raw = self.run("inspect", "--raw", f"docker://{repo}{separator}{reference}")
        except subprocess.CalledProcessError as error:
            # Confirm a missing manifest against the tag list. A timeout,
            # authorization problem or malformed response cannot grant a write.
            if (separator == ":" and b"manifest unknown" in error.stderr.lower().replace(b"_", b" ")
                    and reference not in self.tags(repo)):
                return None
            raise
        return "sha256:" + hashlib.sha256(raw).hexdigest()

    def transfer(self, src, destination):
        try:
            self.run("copy", "--all", "--preserve-digests", src, destination)
        except subprocess.CalledProcessError as error:
            raise OSError("check destination after unsuccessful transfer") from error

    def copy(self, repo, tag, digest):
        self.transfer("oci-archive:" + str(self.archive), f"docker://{repo}:{tag}")

    def attach(self, repo, tag, digest):
        self.transfer(f"docker://{repo}@{digest}", f"docker://{repo}:{tag}")

    def verify(self, repos, subject):
        for repo in repos:
            for digest in [subject["index"], *subject["attestations"],
                           *(child["manifest"] for child in subject["platforms"].values())]:
                if self.read(repo, digest) != digest:
                    raise ValueError(f"{repo}: descriptor readback failed for {digest}")

    def prior_versions(self, repos):
        """Only accept labels backed by a matching immutable version tag."""
        versions = {}
        for repo in repos:
            digest = self.read(repo, "latest")
            if digest is None:
                continue
            source = f"docker://{repo}@{digest}"
            labels = set()
            for arch in ("amd64", "arm64"):
                data = self.run("inspect", "--config", "--override-arch", arch, source)
                labels.add(json.loads(data)["config"]["Labels"]["org.opencontainers.image.version"])
            version, = labels
            if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", version) or self.read(repo, version) != digest:
                raise ValueError("latest lacks matching version evidence")
            versions[digest] = version
        return versions

    def predecessor(self, repos, result):
        """Caller already verified current wrapper under the writer lock."""
        version = result["expected_version"]
        previous = {self.read(repo, version + "-dev") for repo in repos}
        previous -= {None, result["subject"]["index"]}
        if not previous:
            return None
        digest, = previous
        for repo in repos:
            for tag in self.tags(repo):
                match = re.fullmatch(f"candidate-{re.escape(version)}-([0-9]+)-([0-9]+)-[0-9a-f]{{12}}", tag)
                if match and tuple(map(int, match.groups())) > (result["run_id"], result["attempt"]):
                    raise ValueError("a newer candidate exists for this version")
        return digest
