import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "actions/container-publish"))
from reconcile import reconcile_version


# Beets publishes to these three registries. All reads and writes here are local.
HUB, FORGEJO, GHCR = REPOS = ("docker.io", "forgejo.treyturner.info", "ghcr.io")
# Two xeRAbora indexes with identical runnable children but different attestations.
INDEX = "sha256:893d787e2f19170e11a0905ac0ae1360945cf68a472e1438001e7b7fdf845021"
OTHER = "sha256:5ba1c8f836227f5f480b45ff6ae1588666eb2615e0726ceae87a23b3a736dfcf"


class VersionTests(unittest.TestCase):
    def setUp(self):
        self.tags = {HUB: INDEX}
        self.writes = []

    def read(self, repo, tag):
        self.assertEqual(tag, "v3.0.0")
        return self.tags.get(repo)

    def attempt(self, fail=None, lose_reply=None):
        def attach(repo, tag, digest):
            self.assertEqual((tag, digest), ("v3.0.0", INDEX))
            self.writes.append(repo)
            if repo == fail:
                raise ConnectionError()
            self.tags[repo] = digest
            if repo == lose_reply:
                raise TimeoutError()

        return reconcile_version(REPOS, "v3.0.0", INDEX, read=self.read, attach=attach)

    def test_partial_publication_holds_latest_and_resumes_at_missing_destination(self):
        result = self.attempt(fail=GHCR)
        self.assertFalse(result.complete)
        self.assertEqual(result.after, {HUB: INDEX, FORGEJO: INDEX, GHCR: None})
        self.assertEqual(self.writes, [FORGEJO, GHCR])
        with self.assertRaises(TypeError):
            result.after[GHCR] = INDEX

        retry = self.attempt()
        self.assertEqual(retry.attempted, (GHCR,))
        self.assertTrue(retry.complete)
        self.assertFalse(result.complete)
        self.assertEqual(self.attempt().attempted, ())
        self.assertEqual(self.writes, [FORGEJO, GHCR, GHCR])

    def test_lost_response_is_resolved_by_readback(self):
        self.assertTrue(self.attempt(lose_reply=FORGEJO).complete)
        self.assertEqual(self.writes, [FORGEJO, GHCR])

    def test_conflict_at_last_destination_blocks_all_writes(self):
        self.tags[GHCR] = OTHER
        result = self.attempt()
        self.assertFalse(result.complete)
        self.assertEqual(result.after[GHCR], OTHER)
        self.assertEqual(self.writes, [])
