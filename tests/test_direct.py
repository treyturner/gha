import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from test_publish import INDEX, OTHER, Registry
from mutable import deliver
from publish import publish_direct


TAG = "8.5.13-fpm"
REPOS = ("ghcr.io/owner/php", "forgejo.treyturner.info/owner/php")
RESULT = dict(expected_version=TAG, subject=dict(index=INDEX), run_id=123, attempt=1)


class DirectTests(unittest.TestCase):
    def test_replace_one_matching_one_failed_then_reuse_same_shipment(self):
        registry = Registry()
        registry.tags = {(repo, TAG): OTHER for repo in REPOS}
        copy = registry.copy

        def fail_second(repo, tag, digest):
            if repo == REPOS[1]:
                raise ConnectionError()
            copy(repo, tag, digest)

        registry.copy = fail_second
        self.assertEqual(publish_direct(RESULT, REPOS, registry)["status"], "version-incomplete")
        registry.copy = copy
        self.assertEqual(publish_direct(RESULT, REPOS, registry)["attempted"], REPOS[1:])
        self.assertEqual(publish_direct(RESULT, REPOS, registry)["attempted"], ())
        self.assertEqual(registry.writes, [(repo, TAG) for repo in REPOS])
        self.assertEqual(registry.tags, {(repo, TAG): INDEX for repo in REPOS})

    def test_only_versioned_destinations(self):
        for tag in ("latest", "dev", "8.5.13-dev", "main", "other/image:1.2.3"):
            with self.assertRaises(ValueError):
                publish_direct(dict(RESULT, expected_version=tag), REPOS, Registry())

    def test_trusted_writer_and_retry_identity(self):
        env = dict(MODE="direct", GITHUB_REF="refs/heads/main", GITHUB_EVENT_NAME="push",
                   GITHUB_SHA="a"*40, GITHUB_WORKFLOW_SHA="a"*40, GITHUB_RUN_ID="123",
                   GITHUB_WORKFLOW_REF="owner/repo/.github/workflows/build.yml@refs/heads/main",
                   GITHUB_REPOSITORY="owner/repo", GITHUB_ACTOR="owner", SCOPE="php",
                   VERSION=TAG, SHIPMENT="35", PRODUCER_ATTEMPT="1", TEST_PATH="smoke.sh",
                   BUNDLE=".", CHECKSUM="abc", GH_TOKEN="", FORGEJO_TOKEN="")
        registry = Registry()
        registry.copy = Mock(wraps=registry.copy)
        with (tempfile.TemporaryDirectory() as temp, patch.dict(os.environ),
              patch("mutable.Registry", return_value=registry),
              patch("mutable.login") as login, patch("mutable.subprocess.check_output") as runs,
              patch("mutable.verify_bundle", return_value=RESULT) as verify):
            summary = Path(temp) / "summary"
            env["GITHUB_STEP_SUMMARY"] = str(summary)
            for invalid in (dict(GITHUB_EVENT_NAME="workflow_dispatch"),
                            dict(GITHUB_EVENT_NAME="pull_request"), dict(GITHUB_REF="refs/heads/topic")):
                with self.assertRaises(ValueError):
                    deliver(dict(env, **invalid))
            login.assert_not_called()
            runs.return_value = json.dumps({"workflow_runs":[{"id":124, "head_sha":env["GITHUB_SHA"]}]})
            with self.assertRaisesRegex(ValueError, "different push"):
                deliver(env)
            registry.copy.assert_not_called()
            runs.return_value = json.dumps({"workflow_runs":[{"id":123, "head_sha":env["GITHUB_SHA"]}]})
            deliver(env)
            self.assertEqual(verify.call_args.args[2]["job"], "build-push")
            self.assertEqual(verify.call_args.args[2]["attempt"], 1)
            self.assertEqual(verify.call_args.kwargs["platforms"], ("linux/amd64",))
            self.assertEqual(registry.writes, [(repo, TAG) for repo in REPOS])
            self.assertIn(INDEX, summary.read_text())

            # Dev-only has a fixed alias independent of version labels and no stable path.
            registry.writes.clear()
            registry.tags = {(repo, "dev"): OTHER for repo in REPOS}
            env.update(MODE="dev-only", VERSION="main")
            verify.return_value = dict(RESULT, expected_version="main")
            deliver(env)
            self.assertEqual(verify.call_args.kwargs["platforms"], ("linux/amd64", "linux/arm64"))
            self.assertEqual(registry.writes, [(repo, "dev") for repo in REPOS])
            deliver(env)
            self.assertEqual(registry.writes, [(repo, "dev") for repo in REPOS])
