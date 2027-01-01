import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


class ContainerResultTests(unittest.TestCase):
    def report(self, build_outcome, *, rejected=False, hook=None, shipment=False):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            event = {"pull_request": {"number": 9, "head": {"sha": "a" * 40}}}
            (root / "event").write_text(json.dumps(event))
            script = root / "test hook.sh"
            script.write_text(hook or '[[ "$1" == fixture:ci && "$2" == linux/amd64 ]]\n')
            env = {
                **os.environ,
                "GITHUB_EVENT_PATH": str(root / "event"),
                "GITHUB_EVENT_NAME": "pull_request",
                "GITHUB_REPOSITORY": "owner/repo",
                "GITHUB_WORKFLOW_REF": "owner/repo/.github/workflows/ci.yml@refs/pull/9/merge",
                "GITHUB_WORKFLOW_SHA": "b" * 40,
                "GITHUB_RUN_ID": "123",
                "GITHUB_RUN_ATTEMPT": "2",
                "GITHUB_JOB": "check",
                "GITHUB_OUTPUT": str(root / "outputs"),
                "RUNNER_TEMP": directory,
                "BUILD_OUTCOME": build_outcome,
                "EXPORT_SHIPMENT": str(shipment).lower(),
                "BUILD_DIGEST": "",
                "SOURCE_REJECTED": str(rejected).lower(),
                "IMAGE": "fixture:ci",
                "SCOPE": "fixture",
                "EXPECTED_VERSION": "",
                "PLATFORMS": "linux/amd64,linux/arm64",
                "TEST_PATH": str(script),
            }
            process = subprocess.run(
                ["python3", "actions/container-build-test/check.py"],
                env=env, capture_output=True, text=True,
            )
            self.assertEqual(process.returncode, 1, process.stderr)
            report = json.loads((root / "container-result-fixture.json").read_text())
            self.assertEqual(report["outcome"], "failed")
            self.assertEqual(report["head_sha"], "a" * 40)
            self.assertEqual(report["attempt"], 2)
            self.assertNotIn("version=", (root / "outputs").read_text())
            return report

    def test_native_role(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "event").write_text(json.dumps({"pull_request": {"number": 52, "head": {"sha": "a"*40}}}))
            source = {"commit": "b"*40}
            (root / "container-source-gateway.json").write_text(json.dumps(source))
            env = dict(os.environ, GITHUB_EVENT_PATH=str(root / "event"), GITHUB_EVENT_NAME="pull_request",
                       GITHUB_REPOSITORY="owner/repo", GITHUB_WORKFLOW_REF="ref", GITHUB_WORKFLOW_SHA="c"*40,
                       GITHUB_RUN_ID="123", GITHUB_RUN_ATTEMPT="2", GITHUB_JOB="build-test",
                       GITHUB_OUTPUT=str(root / "outputs"), RUNNER_TEMP=directory, SCOPE="gateway",
                       EXPECTED_VERSION="2026.12.25", IMAGE="gateway:pr-52", TEST_PATH="tests/image-smoke.sh")
            for build, test, marker, expected in [
                ("failure", "skipped", "source", "source"), ("failure", "skipped", "assertion", None),
                ("success", "failure", "assertion", "assertion"), ("success", "failure", "", None),
                ("failure", "skipped", "", None), ("success", "success", "assertion", None),
            ]:
                (root / "container-failure-gateway").write_text(marker + "\n")
                subprocess.run(["python3", "actions/container-result/native.py"], check=True,
                               env=dict(env, BUILD_OUTCOME=build, TEST_OUTCOME=test))
                result = json.loads((root / "container-result-gateway.json").read_bytes())
                self.assertEqual(result.get("failure_class"), expected)
                self.assertEqual(result["source"], source)
                self.assertEqual(result["outcome"] == "passed", test == "success")

    def test_missing_build_digest_cannot_produce_a_shipment(self):
        result = self.report("success", shipment=True)
        self.assertEqual(set(result["platforms"].values()), {"skipped"})
        self.assertNotIn("subject", result)
        self.assertNotIn("failure_class", result)

    def test_build_failure_skips_all_runtime_checks(self):
        result = self.report("failure")
        self.assertNotIn("failure_class", result)
        self.assertEqual(result["phase"], "build")
        self.assertEqual(set(result["platforms"].values()), {"skipped"})

    def test_second_platform_failure_preserves_first_success(self):
        result = self.report("success")
        self.assertNotIn("failure_class", result)
        self.assertEqual(result["phase"], "test")
        self.assertEqual(result["platforms"], {"linux/amd64": "passed", "linux/arm64": "failed"})

    def test_explicit_preflight_rejection_only(self):
        rejected = self.report("skipped", rejected=True)
        self.assertEqual((rejected["phase"], rejected["failure_class"]), ("build", "source"))
        self.assertEqual(set(rejected["platforms"].values()), {"skipped"})
        self.assertNotIn("failure_class", self.report("skipped"))

    def test_explicit_assertion_is_platform_local(self):
        result = self.report("success", hook='''if [[ "$2" == linux/arm64 ]]; then
    echo assertion > "$CONTAINER_ASSERTION_FILE"
    exit 1
fi
''')
        self.assertEqual(result["failure_class"], "assertion")
        self.assertEqual(result["platforms"], {"linux/amd64": "passed", "linux/arm64": "failed"})
        unmarked = self.report("success", hook='echo assertion >&2; exit 1')
        self.assertNotIn("failure_class", unmarked)
