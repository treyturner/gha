"""Record evidence only. The calling steps own the actual check conclusion."""

import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "container-build-test"))
import receipt


def main():
    build = os.environ["BUILD_OUTCOME"]
    smoke = os.environ["TEST_OUTCOME"]
    platforms = {"linux/amd64": "skipped"}
    result = receipt.identity(platforms, build)

    # Only reviewed host code writes these, never mount them into the image.
    # No log scraping or inference from a nonzero process exit.
    root = Path(os.environ["RUNNER_TEMP"])
    role = result["role"]
    source = root / f"container-source-{role}.json"
    failure = root / f"container-failure-{role}"
    marker = failure.read_bytes() if failure.is_file() else b""
    if source.is_file():
        result["source"] = json.loads(source.read_bytes())
    if build == "success" and smoke in ("success", "failure"):
        status = "passed" if smoke == "success" else "failed"
        platforms["linux/amd64"] = status
        result.update(phase="test", outcome=status)
        if smoke == "failure" and marker == b"assertion\n" and "source" in result:
            result["failure_class"] = "assertion"
    elif build == "failure" and smoke == "skipped" and marker == b"source\n" and "source" in result:
        result["failure_class"] = "source"
    receipt.write(result)


if __name__ == "__main__":
    main()
