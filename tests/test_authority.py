"""PR #10 shape with synthetic request and approval. No network or credentials."""

import hashlib
from io import BytesIO
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "actions/container-publish"))
import authority as auth
from publish import Release

BASE = "48eff622154d153e47874697a69b4d736d76e6b4"
PIN = "8b2640a39a5a70411926a8c6273c52f2e4f801bb"
HEAD = "faebae2fd4f9a4b736cb4160531953e75a94845b"
MERGE = "5ed837e90589e4d1cc0f71cc42668e4eec33e1d0"
SOURCE = Release(498421283, "v3.0.0", "beb5adc9b06f248817e8e20002aa2e697e3a9ed8")
BRANCH = "automation/xerabora-v3.0.0"


class ApprovalTests(unittest.TestCase):
    def setUp(self):
        owner = dict(id=auth.OWNER)
        repo = dict(id=auth.RID)
        self.proposal = dict(repository=str(auth.RID), pr=10, base=BASE, producer=BASE, head=PIN,
                             run=42, attempt=1, event="schedule", release=vars(SOURCE))
        self.env = dict(GITHUB_EVENT_NAME="push", GITHUB_REPOSITORY=auth.REPO, GITHUB_SHA=MERGE,
                        GITHUB_REPOSITORY_ID=str(auth.RID), GITHUB_REF="refs/heads/main",
                        GITHUB_WORKFLOW_SHA=MERGE, GITHUB_WORKFLOW_REF=f"{auth.REPO}/{auth.PUSH}@refs/heads/main",
                        REQUEST="")
        self.run = dict(id=42, repository=repo, head_repository=repo, workflow_id=434127385,
                        path=auth.UPDATE, head_branch="main", head_sha=BASE, event="schedule",
                        run_attempt=1, actor=owner, triggering_actor=owner)
        self.check = dict(head_repository=repo, head_sha=HEAD, head_branch=BRANCH,
                          actor=dict(id=8), conclusion="success", updated_at="2026-12-26")
        self.pr = dict(merged=True, merge_commit_sha=MERGE, user=owner, number=10, commits=2,
                       head=dict(sha=HEAD, repo=repo, ref=BRANCH), base=dict(repo=repo, ref="main"),
                       merged_at="2026-12-27")
        self.review = dict(user=dict(id=9, type="User", login="reviewer"), state="APPROVED",
                           submitted_at="2026-12-26", commit_id=HEAD)
        self.parents = [dict(sha=BASE)]
        self.responses = {
            "actions/runs/42/attempts/1": self.run,
            "actions/runs/42/attempts/1/jobs?per_page=100": dict(total_count=1, jobs=[dict(name="prepare", conclusion="success",
                started_at="2026-12-25", completed_at="2026-12-27")]),
            f"commits/{MERGE}/pulls": [dict(number=10)],
            "pulls/10": self.pr,
            "pulls/10/commits?per_page=100": [
                dict(sha=PIN, commit=dict(tree=dict(sha="pin-tree"))),
                dict(sha=HEAD, commit=dict(tree=dict(sha="repair-tree")), author=owner, committer=owner)],
            "issues/10/comments?per_page=100": [],
            "pulls/10/reviews?per_page=100": [self.review],
            "collaborators/reviewer/permission": dict(permission="write"),
            f"compare/{PIN}...{HEAD}": dict(merge_base_commit=dict(sha=PIN)),
            f"git/commits/{MERGE}": dict(parents=self.parents, tree=dict(sha="repair-tree")),
            f"commits/{PIN}": dict(parents=[dict(sha=BASE)], files=[dict(filename="Dockerfile", status="modified")]),
        }
        self.files = {BASE: b"ARG UPSTREAM_REF=v2.8.0", PIN: b"ARG UPSTREAM_REF=v3.0.0",
                      MERGE: b"ARG UPSTREAM_REF=v3.0.0\n# reviewed repair"}
        self.artifact = dict(name=f"container-request-v1-pr-10-{PIN}", expired=False,
                             id=123, created_at="2026-12-26", workflow_run=dict(id=42, repository_id=auth.RID))
        self.encode()
        for name, config in [
            ("api", dict(side_effect=self.api)), ("raw", dict(side_effect=lambda path: self.archive)),
            ("file", dict(side_effect=lambda ref, path=None: path.encode() if path else self.files[ref])),
            ("github_release", dict(return_value=SOURCE)),
        ]:
            obj = patch.object(auth, name, **config)
            obj.start()
            self.addCleanup(obj.stop)
        obj = patch.object(auth, "PRODUCER", {key: hashlib.sha256(key.encode()).hexdigest() for key in auth.PRODUCER})
        obj.start()
        self.addCleanup(obj.stop)

    def encode(self):
        data = BytesIO()
        with zipfile.ZipFile(data, "w") as z:
            z.writestr("request.json", json.dumps(self.proposal))
        self.archive = data.getvalue()
        self.artifact.update(size_in_bytes=len(self.archive), digest="sha256:" + hashlib.sha256(self.archive).hexdigest())

    def api(self, path):
        if path.startswith("actions/artifacts?name="):
            return dict(total_count=1, artifacts=[self.artifact])
        if path.startswith("actions/workflows/434104758/runs?"):
            return dict(workflow_runs=[self.check], total_count=1)
        return self.responses[path]

    def test_repair_needs_current_independent_approval(self):
        self.assertEqual(auth.decide(self.env).request_run, 42)
        for changed in [dict(commit_id=PIN), dict(state="DISMISSED"), dict(user=dict(id=8)),
                        dict(user=dict(id=auth.OWNER))]:
            with patch.dict(self.review, changed):
                self.assertIsNone(auth.decide(self.env).request_run)

    def test_repair_with_connector_review(self):
        reviews = self.responses["pulls/10/reviews?per_page=100"] = []

        def bot(body):
            return dict(user=dict(id=auth.CONNECTOR, type="Bot"),
                        performed_via_github_app=dict(id=auth.CONNECTOR_APP),
                        created_at="2026-12-26T11:00:00Z", updated_at="2026-12-26T11:00:00Z",
                        body=body)

        state = dict(commit_sha=HEAD, status="completed", has_any_findings=False,
                     has_unresolved_findings=False)

        def summary():
            return ("<!-- codex-pull-request-review-summary -->\n<!-- codex-review-state:v1 "
                    + json.dumps(dict(code_review=state)) + " -->")

        request = dict(user=dict(id=auth.OWNER), body="@codex review",
                       created_at="2026-12-26T10:00:00Z", updated_at="2026-12-26T10:00:00Z")
        receipt = bot(auth.CLEAN + f"\n\n**Reviewed commit:** `{HEAD[:10]}`")
        comments = self.responses["issues/10/comments?per_page=100"]
        comments.extend([request, bot(summary()), receipt])
        import runpy
        check = runpy.run_path("actions/container-publish/check-review.py")["check"]
        pr = dict(state="open", number=10, draft=False, commits=2, user=dict(id=auth.OWNER),
                  head=dict(sha=HEAD, ref=BRANCH, repo=dict(full_name=auth.REPO)),
                  base=dict(ref="main", repo=dict(full_name=auth.REPO)))
        data = {"pulls/10": pr, "pulls/10/commits?per_page=100": [
            dict(sha=sha, author=dict(id=auth.OWNER), committer=dict(id=auth.OWNER)) for sha in (PIN, HEAD)]}
        with patch.dict(self.responses, data), patch.dict(self.check, triggering_actor=dict(id=8)):
            args = auth.REPO, 10, HEAD, self.api, "2026-12-26T11:01:00Z"
            check(*args)
            with patch.dict(data["pulls/10/commits?per_page=100"][-1], committer=dict(id=auth.CONNECTOR)):
                with self.assertRaises(auth.Unverified):
                    check(*args)
            with patch.dict(self.check, actor=dict(id=auth.CONNECTOR)):
                with self.assertRaises(auth.Unverified):
                    check(*args)
            reviews.append(dict(self.review, state="CHANGES_REQUESTED", commit_id=PIN))
            check(*args)
            with patch.dict(reviews[0], commit_id=HEAD):
                with self.assertRaises(auth.Unverified):
                    check(*args)
            reviews.clear()
            with patch.dict(receipt, updated_at="2026-12-26T11:00:03Z"):
                with self.assertRaises(auth.Unverified):
                    check(*args)
            with patch.dict(pr["head"], sha=PIN):
                with self.assertRaises(auth.Unverified):
                    check(*args)
        self.assertEqual(auth.decide(self.env).request_run, 42)
        with patch.dict(request, body=f"@codex review\n\n<!-- upstream-merge-review:{HEAD} -->"):
            self.assertEqual(auth.decide(self.env).request_run, 42)
        for change in (dict(commit_sha=HEAD[:10]+"0"*30), dict(has_any_findings=True),
                       dict(status="pending"), dict(has_unresolved_findings=True)):
            with patch.dict(state, change), patch.dict(comments[1], body=summary()):
                self.assertIsNone(auth.decide(self.env).request_run)
        for target, change in (
            (request, dict(user=dict(id=9))),
            (request, dict(body="looks good")),
            (comments[1], dict(body=summary().replace("code_review", "wrong"))),
            (comments[1], dict(updated_at="2026-12-29")),
            (comments[1], dict(performed_via_github_app=None)),
            (receipt, dict(user=dict(id=9, type="Bot"))),
            (receipt, dict(performed_via_github_app=dict(id=9))),
            (receipt, dict(updated_at="2026-12-26T11:01:00Z")),
            (receipt, dict(body=receipt["body"].replace(HEAD[:10], PIN[:10]))),
            (receipt, dict(created_at="2026-12-29", updated_at="2026-12-29")),
            (self.check, dict(actor=dict(id=auth.CONNECTOR))),
            (self.artifact, dict(expired=True)),
            (self.responses[f"git/commits/{MERGE}"], dict(tree=dict(sha="other"))),
        ):
            with self.subTest(change=change), patch.dict(target, change):
                self.assertIsNone(auth.decide(self.env).request_run)
        reviews[:] = [dict(self.review, state="CHANGES_REQUESTED")]
        self.assertIsNone(auth.decide(self.env).request_run)
        with patch.dict(reviews[0], commit_id=PIN):
            self.assertEqual(auth.decide(self.env).request_run, 42)
        with patch.dict(self.responses["collaborators/reviewer/permission"], permission="read"):
            self.assertEqual(auth.decide(self.env).request_run, 42)
        for status in ("COMMENTED", "DISMISSED", "CHANGES_REQUESTED"):
            reviews[:] = [dict(commit_id=HEAD, user=dict(id=auth.CONNECTOR, type="Bot"), state=status,
                               submitted_at="2026-12-26T12:00:00Z")]
            self.assertIsNone(auth.decide(self.env).request_run)

    def test_historical_receipt_precedes_new_head(self):
        # Minimized xeRAbora PR #1 comments 7246562102, 7246564224, 7246578504.
        reviewed = "619f5d7d81000b38cea662dde48d11eab293ef7b"
        merged_head = "7f5574510d12ec22bf4a85c9436458b1bb64f237"
        pr = dict(number=1, merged_at="2026-11-28T22:31:01Z")
        app = dict(user=dict(id=199175422, type="Bot"), performed_via_github_app=dict(id=1144995))
        self.responses["issues/1/comments?per_page=100"] = [
            dict(user=dict(id=1878152), body="@codex review",
                 created_at="2026-11-28T22:11:40Z", updated_at="2026-11-28T22:11:40Z"),
            dict(**app, created_at="2026-11-28T22:11:51Z", updated_at="2026-11-28T22:13:05Z",
                 body='<!-- codex-pull-request-review-summary -->\n<!-- codex-review-state:v1 '
                      '{"code_review":{"commit_sha":"' + reviewed + '","has_any_findings":false,'
                      '"has_unresolved_findings":false,"status":"completed"}} -->'),
            dict(**app, created_at="2026-11-28T22:13:03Z", updated_at="2026-11-28T22:13:03Z",
                 body="<!-- codex-review-receipt:v1 -->\n\nCodex Review: Didn't find any major issues. "
                      "Another round soon, please!\n\n**Reviewed commit:** `619f5d7d81`"),
        ]
        self.assertTrue(auth.connector_review(pr, reviewed, {auth.OWNER}, []))
        self.assertFalse(auth.connector_review(pr, merged_head, {auth.OWNER}, []))

    def test_clean_pin(self):
        del self.responses["pulls/10/reviews?per_page=100"], self.responses["issues/10/comments?per_page=100"]
        self.responses["pulls/10/commits?per_page=100"].pop()
        self.pr.update(commits=1)
        self.pr["head"]["sha"] = self.check["head_sha"] = PIN
        self.responses[f"git/commits/{MERGE}"]["tree"]["sha"] = "pin-tree"
        self.files[MERGE] = self.files[PIN]
        self.assertEqual(auth.decide(self.env).request_run, 42)

    def test_invalid_producer_cannot_issue_release(self):
        for changed in [dict(workflow_id=1), dict(triggering_actor=dict(id=9)), dict(head_branch="fork")]:
            with patch.dict(self.run, changed):
                self.assertIsNone(auth.decide(self.env).request_run)
        with patch.dict(self.artifact, created_at="2026-12-29"):
            self.assertIsNone(auth.decide(self.env).request_run)
        self.artifact["digest"] = "sha256:" + "0" * 64
        self.assertIsNone(auth.decide(self.env).request_run)

    def test_unrelated_main_change_preserves_only_exact_delta(self):
        self.parents[0]["sha"] = "other"
        self.responses[f"compare/{BASE}...other"] = dict(merge_base_commit=dict(sha=BASE))
        for ref, value in [(BASE, "base"), (HEAD, "change"), ("other", "base"), (MERGE, "change")]:
            self.responses[f"git/trees/{ref}?recursive=1"] = dict(truncated=False, tree=[
                dict(path="Dockerfile", type="blob", mode="100644", sha=value)])
        self.assertEqual(auth.decide(self.env).request_run, 42)
        self.responses[f"git/trees/{MERGE}?recursive=1"]["tree"][0]["sha"] = "unexpected"
        self.assertIsNone(auth.decide(self.env).request_run)

    def test_explicit_backfill_binds_dispatch_and_wrapper(self):
        self.run["event"] = "workflow_dispatch"
        self.proposal.update(event="workflow_dispatch", pr=None, head="")
        self.artifact["name"] = "container-request-v1-backfill-42-1"
        self.responses["actions/artifacts/123"] = self.artifact
        self.encode()
        self.env.update(GITHUB_SHA=BASE, GITHUB_WORKFLOW_SHA=BASE, GITHUB_EVENT_NAME="workflow_dispatch",
                        GITHUB_WORKFLOW_REF=f"{auth.REPO}/{auth.UPDATE}@refs/heads/main",
                        GITHUB_RUN_ID="42", REQUEST="123")
        with self.assertRaisesRegex(auth.Unverified, "requires a PR"):
            auth.decide(self.env)
        self.files[BASE] = b"ARG UPSTREAM_REF=v3.1.0"
        self.assertEqual(auth.decide(self.env).request_run, 42)
        self.env["GITHUB_RUN_ID"] = "43"
        with self.assertRaises(auth.Unverified):
            auth.decide(self.env)
