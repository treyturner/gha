"""Keep Docker's containerd-backed image index intact across Actions jobs."""

import hashlib
import json
from pathlib import Path
import re
import subprocess
import tarfile


OCI_INDEX = "application/vnd.oci.image.index.v1+json"
OCI_MANIFEST = "application/vnd.oci.image.manifest.v1+json"


def sha256(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def inspect(image, *options):
    return subprocess.check_output(
        ["docker", "image", "inspect", *options, "--format", "{{.Descriptor.digest}}", image],
        text=True,
    ).strip()


def index_digest(image, built):
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", built) or inspect(image) != built:
        raise ValueError("local image does not match the Buildx index")
    return built


def manifest_digest(index, platform):
    return inspect(index, "--platform", platform)


def inventory(path, index, tested):
    """Bind the runtime descriptors to the saved root. Never extract archive paths."""
    with tarfile.open(path, "r:") as archive:
        def document(digest):
            with archive.extractfile("blobs/sha256/" + digest.removeprefix("sha256:")) as stream:
                raw = stream.read()
            if "sha256:" + hashlib.sha256(raw).hexdigest() != digest:
                raise ValueError("incorrect OCI descriptor digest")
            return json.loads(raw)

        root, = json.load(archive.extractfile("index.json"))["manifests"]
        if root["digest"] != index:
            raise ValueError("export changed the image index")
        children, attestations = {}, {}
        descriptors = document(index)
        if root["mediaType"] != OCI_INDEX or descriptors["mediaType"] != OCI_INDEX:
            raise ValueError("expected an OCI index")
        for item in descriptors["manifests"]:
            if item["mediaType"] != OCI_MANIFEST:
                raise ValueError("expected an OCI manifest")
            digest = item["digest"]
            annotations = item.get("annotations", {})
            if annotations.get("vnd.docker.reference.type") == "attestation-manifest":
                attestations[digest] = annotations["vnd.docker.reference.digest"]
                continue
            config = document(digest)["config"]["digest"]
            meta = document(config)
            platform = meta["os"] + "/" + meta["architecture"]
            if (platform in children or tested.get(platform) != digest
                    or item["platform"]["os"] + "/" + item["platform"]["architecture"] != platform):
                raise ValueError("unexpected or duplicate platform manifest")
            children[platform] = {"manifest": digest, "config": config}

    if set(children) != set(tested) or not tested or set(tested) - {"linux/amd64", "linux/arm64"}:
        raise ValueError("incomplete tested image")
    if not set(attestations.values()).issubset(tested.values()):
        raise ValueError("unrelated attestation")
    return dict(index=index, platforms=children, attestations=attestations, archive_sha256=sha256(path))


def export(path, index, tested):
    subprocess.run(["docker", "image", "save", "-o", path, index], check=True)
    return inventory(path, index, tested)
