"""Offline cross-run replay, with no registry or GitHub credentials."""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "actions/container-publish"))
import authority as auth
import recover
from publish import Release


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        sha = "b" * 40
        self.env = dict(GITHUB_REPOSITORY=auth.REPO, GITHUB_REPOSITORY_ID=str(auth.RID),
                        GITHUB_EVENT_NAME="schedule", GITHUB_REF="refs/heads/main", GITHUB_SHA="c" * 40,
                        GITHUB_WORKFLOW_REF=f"{auth.REPO}/{auth.UPDATE}@refs/heads/main",
                        GITHUB_WORKFLOW_SHA="c" * 40, GITHUB_RUN_ID="99", REQUEST="", RESUME="7")
        repo = dict(id=auth.RID)
        actor = dict(id=auth.OWNER)
        self.run = dict(id=42, run_attempt=1, status="completed", conclusion="failure", event="push",
                        head_sha=sha, head_branch="main", repository=repo, head_repository=repo,
                        actor=actor, triggering_actor=actor, path=auth.PUSH, workflow_id=434127384,
                        referenced_workflows=[dict(sha="a"*40,
                            path="treyturner/gha/.github/workflows/deliver.yml@" + "a"*40)])
        source = dict(id=42, head_sha=sha, head_branch="main", repository_id=auth.RID,
                      head_repository_id=auth.RID)
        self.ready = dict(id=7, name="xerabora-ready-v3.0.0-42-1", created_at="12:10",
                          expired=False, workflow_run=source)
        self.image = dict(self.ready, id=8, name="container-accepted-v1-xerabora-42-1")
        self.job = dict(name="publish / qualify", conclusion="success", started_at="12:00", completed_at="12:11")
        self.data = {"actions/artifacts/7": self.ready, "actions/artifacts/8": self.image,
                     "actions/runs/42/attempts/1": self.run,
                     "actions/runs/42/attempts/1/jobs?per_page=100": dict(total_count=1, jobs=[self.job])}
        self.info = dict(request="", checksum="f"*64, shipment="8")
        self.release = Release(1, "v3.0.0", "1"*40)
        self.enterContext(patch.object(recover, "api", side_effect=self.data.__getitem__))
        self.enterContext(patch.object(recover, "file", return_value=
            b"uses: treyturner/gha/.github/workflows/deliver.yml@" + b"a"*40))
        self.enterContext(patch.object(recover, "metadata", return_value=self.info))
        self.verify = self.enterContext(patch.object(recover, "decide",
            return_value=auth.Decision(self.release, 33, 1)))

    def test_restore_original_not_scanner(self):
        restored = recover.recover(self.env)
        self.assertEqual((restored["GITHUB_RUN_ID"], restored["SHIPMENT"], restored["PRODUCER_ATTEMPT"]),
                         ("42", "8", "1"))
        self.assertEqual(restored["GITHUB_SHA"], self.run["head_sha"])
        self.assertEqual(restored["CHECKSUM"], self.info["checksum"])
        self.assertEqual(self.verify.call_args.args[0]["GITHUB_EVENT_NAME"], "push")

    def test_authorized_repair_may_have_been_merged_by_a_collaborator(self):
        self.run["actor"] = {"id": 17}
        self.assertEqual(recover.recover(self.env)["SHIPMENT"], "8")
        self.verify.assert_called_once()

    def test_original_backfill_reuses_its_dispatch_request(self):
        self.run.update(event="workflow_dispatch", path=auth.UPDATE, workflow_id=434127385)
        self.job["name"] = "backfill / publish / qualify"
        self.info["request"] = "101"
        self.env["GITHUB_EVENT_NAME"] = "workflow_dispatch"
        self.assertEqual(recover.recover(self.env)["REQUEST"], "101")
        self.assertEqual(self.verify.call_args.args[0]["GITHUB_RUN_ID"], "42")

    def test_only_known_policy_failure_stops_retries(self):
        with tempfile.TemporaryDirectory() as root:
            out = Path(root) / "output"
            env = dict(self.env, RUNNER_TEMP=root, GITHUB_OUTPUT=str(out))
            self.verify.side_effect = ConnectionError()
            with self.assertRaises(ConnectionError):
                recover.recover(env)
            self.assertFalse(out.exists())
            self.verify.side_effect = auth.Unverified("release identity changed")
            with self.assertRaises(auth.Unverified):
                recover.recover(env)
            self.assertIn("delivery=xerabora-blocked-v3.0.0-42-1", out.read_text())

    def test_unverified_or_mismatched_evidence_cannot_resume(self):
        for obj, change in [
            (self.run, dict(workflow_id=99)), (self.run, dict(referenced_workflows=[])),
            (self.job, dict(conclusion="failure")), (self.ready, dict(created_at="12:12")),
            (self.image, dict(expired=True)), (self.image, dict(name="container-accepted-v1-xerabora-42-2")),
        ]:
            with self.subTest(change=change), patch.dict(obj, change), self.assertRaises(auth.Unverified):
                recover.recover(self.env)
        self.verify.return_value = auth.Decision(self.release)
        with self.assertRaises(auth.Unverified):
            recover.recover(self.env)
