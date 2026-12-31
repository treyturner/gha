import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_publish import INDEX, OTHER, Registry
from test_mutable import Tags
from mutable import deliver, stage


REPOS = ("ghcr.io/owner/app", "forgejo.treyturner.info/owner/app")
PIN = "9" * 40
TIP = "a" * 40
ENV = dict(MODE="mutable", RELEASE_FORMAT="pinned-package", PIN_ARGUMENT="APP_REF",
           UPSTREAM="org/app", COMMIT=PIN, VERSION="2.0.0", REQUEST="",
           GITHUB_REPOSITORY="owner/wrapper", GITHUB_SHA=TIP)
RESULT = dict(expected_version="2.0.0", subject=dict(index=INDEX), run_id=123, attempt=1)


class PackageTests(unittest.TestCase):
    def setUp(self):
        self.registry = Registry()
        self.registry.tags = Tags({(r, t): OTHER for r in REPOS for t in ("2.0.0", "latest")})
        self.files = {
            f"repos/owner/wrapper/contents/Dockerfile?ref={TIP}": f"ARG APP_REF={PIN}\n",
            f"repos/org/app/contents/package.json?ref={PIN}": '{"version":"2.0.0"}',
            "repos/owner/wrapper/commits/main": TIP,
        }
        gh = patch("mutable.subprocess.check_output", side_effect=lambda cmd, **kw: self.files[cmd[2]])
        gh.start()
        self.addCleanup(gh.stop)

    def test_main_dispatch_uses_two_destinations_and_qualifying_receipt(self):
        with (tempfile.TemporaryDirectory() as temp, patch.dict(os.environ),
              patch("mutable.Registry", return_value=self.registry),
              patch("mutable.login") as login,
              patch("mutable.verify_bundle", return_value=RESULT) as verify):
            summary = Path(temp) / "summary"
            env = dict(ENV, GITHUB_REF="refs/heads/main", GITHUB_EVENT_NAME="workflow_dispatch",
                       GITHUB_WORKFLOW_SHA=TIP, GITHUB_RUN_ID="123", GITHUB_ACTOR="owner",
                       GITHUB_WORKFLOW_REF="owner/wrapper/.github/workflows/build.yml@refs/heads/main",
                       TEST_PATH="tests/smoke.sh", SHIPMENT="35", PRODUCER_ATTEMPT="1", SCOPE="app",
                       BUNDLE=temp, CHECKSUM="abc", GH_TOKEN="", FORGEJO_TOKEN="",
                       GITHUB_STEP_SUMMARY=str(summary))
            deliver(env)
            expected = verify.call_args.args[2]
            self.assertEqual(expected["source_commits"], {"linux/amd64": PIN})
            self.assertEqual(expected["expected_version"], "2.0.0")
            self.assertEqual([c.args[0] for c in login.call_args_list], ["ghcr.io", "forgejo.treyturner.info"])
            self.assertEqual(self.registry.writes, [(r, t) for t in (
                "2.0.0-dev-123.1", "2.0.0-dev", "2.0.0", "latest") for r in REPOS])
            self.assertIn('"status": "complete"', summary.read_text())

    def test_pin_version_or_tip_mismatch_stops_before_writes(self):
        for override in (dict(PIN_ARGUMENT="OTHER"), dict(VERSION="2.0.1"), dict(VERSION="latest"), {}):
            if not override:
                self.files["repos/owner/wrapper/commits/main"] = "b" * 40
            with self.assertRaises(ValueError):
                stage(dict(ENV, **override), RESULT, REPOS, self.registry)
        self.assertFalse(self.registry.writes)

    def test_prerelease_only_updates_named_dev(self):
        version = "2.0.1-rc.1"
        self.files[f"repos/org/app/contents/package.json?ref={PIN}"] = json.dumps(dict(version=version))
        result = stage(dict(ENV, VERSION=version), dict(RESULT, expected_version=version), REPOS, self.registry)
        self.assertEqual(result["status"], "dev-only")
        self.assertEqual({t for _, t in self.registry.writes}, {version+"-dev", version+"-dev-123.1"})

    def test_retry_only_missing_ga_then_latest_unless_newer_published(self):
        for higher in (False, True):
            registry = Registry()
            registry.tags = Tags(self.registry.tags)
            if higher:
                registry.tags[REPOS[1], "2.0.1"] = OTHER
            attach = registry.attach

            def interrupt(repo, tag, digest):
                if (repo, tag) == (REPOS[1], "2.0.0"):
                    raise ConnectionError()
                attach(repo, tag, digest)

            registry.attach = interrupt
            self.assertEqual(stage(ENV, RESULT, REPOS, registry)["status"], "version-incomplete")
            self.assertTrue(all(registry.read(r, "latest") == OTHER for r in REPOS))
            registry.attach = attach
            registry.writes.clear()
            status = stage(ENV, RESULT, REPOS, registry)["status"]
            self.assertEqual(status, "version-only" if higher else "complete")
            latest = [] if higher else [(r, "latest") for r in REPOS]
            self.assertEqual(registry.writes, [(REPOS[1], "2.0.0")] + latest)
            self.assertTrue(all(registry.read(r, "2.0.0") == INDEX for r in REPOS))
