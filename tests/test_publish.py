from pathlib import Path
from subprocess import CalledProcessError
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "actions/container-publish"))
from publish import Release, github_release, publish
from registry import Registry as SkopeoRegistry
from test_reconcile import INDEX, OTHER, REPOS


STABLE = Release(498421283, "v3.0.0", "beb5adc9b06f248817e8e20002aa2e697e3a9ed8")
NEW = Release(2, "v3.0.1", "b" * 40)
RESULT = dict(expected_version=STABLE.tag, subject=dict(index=INDEX), run_id=123, attempt=1)


class Registry:
    def __init__(self):
        self.tags = {}
        self.writes = []

    def read(self, repo, tag):
        return self.tags.get((repo, tag))

    def attach(self, repo, tag, digest):
        self.writes.append((repo, tag))
        self.tags[repo, tag] = digest

    copy = attach

    def verify(self, repos, subject):
        pass


class PublisherTests(unittest.TestCase):
    def setUp(self):
        self.registry = Registry()

    def attempt(self, newest=STABLE, **kwargs):
        def resolve(tag):
            if tag:
                self.assertEqual(tag, STABLE.tag)
                return STABLE
            return newest() if callable(newest) else newest
        return publish(RESULT, REPOS, self.registry, release=STABLE, resolve=resolve, **kwargs)["status"]

    @patch("registry.subprocess.check_output")
    def test_copy_failure_after_registry_accepted_candidate(self, run):
        def accepted(command, **kwargs):
            repo, tag = command[-1].split("/")[-1].split(":")
            self.registry.attach(repo, tag, INDEX)
            raise CalledProcessError(1, command)

        run.side_effect = accepted
        self.registry.copy = SkopeoRegistry(Path("fixture.tar")).copy
        self.assertEqual(self.attempt(), "complete")
        self.assertEqual(run.call_count, len(REPOS))

    def test_superseded_wrapper_finishes_only_started_version(self):
        self.assertEqual(self.attempt(superseded=True), "wrapper-superseded")
        self.assertEqual(self.registry.writes, [])
        self.assertEqual(self.attempt(NEW), "version-only")
        del self.registry.tags[REPOS[1], STABLE.tag]
        self.registry.tags[REPOS[0], STABLE.tag + "-dev"] = OTHER
        self.registry.writes.clear()
        self.assertEqual(self.attempt(NEW, superseded=True), "version-only")
        self.assertEqual(self.registry.writes, [(REPOS[1], STABLE.tag)])

    def test_historical_backfill_does_not_need_latest_provenance(self):
        self.assertEqual(self.attempt(NEW, previous=lambda repos: self.fail("unexpected read")), "version-only")

    def test_dev_alone_is_not_release_authority(self):
        self.assertEqual(publish(RESULT, REPOS, self.registry)["status"], "dev-only")
        self.assertTrue(all(t.startswith("candidate-") or t.endswith("-dev") for _, t in self.registry.writes))

    def test_backfill_preserves_newer_latest(self):
        self.assertEqual(self.attempt(NEW), "version-only")
        for repo in REPOS:
            self.assertEqual(self.registry.read(repo, STABLE.tag), INDEX)
            self.assertIsNone(self.registry.read(repo, "latest"))

    def test_new_release_during_alias_update_holds_split(self):
        upstream = iter([STABLE, NEW])
        self.assertEqual(self.attempt(lambda: next(upstream)), "latest-pending")
        self.assertEqual([self.registry.read(r, "latest") for r in REPOS], [INDEX, None, None])
        self.assertEqual(self.attempt(NEW), "latest-pending")

    def test_unavailable_latest_is_retryable_without_rebuilding(self):
        def unavailable():
            raise ConnectionError()
        self.assertEqual(self.attempt(unavailable), "latest-pending")
        self.registry.writes.clear()
        self.assertEqual(self.attempt(), "complete")
        self.assertEqual(self.registry.writes, [(repo, "latest") for repo in REPOS])

    def test_protect_prior_latest_from_unknown_or_downgrade(self):
        self.registry.tags[REPOS[-1], "latest"] = OTHER
        for previous in ({}, {OTHER: "v10.0.0"}, {OTHER: STABLE.tag}):
            self.assertEqual(self.attempt(previous=previous), "latest-protected")
        self.assertEqual(self.attempt(previous={OTHER: "v2.9.0"}), "complete")

    def test_conflicting_version_stops_before_dev(self):
        self.registry.tags[REPOS[-1], STABLE.tag] = OTHER
        self.assertEqual(self.attempt(), "version-conflict")
        self.assertEqual(self.registry.writes, [])

    def test_retry_cannot_displace_unrelated_dev(self):
        dev = STABLE.tag + "-dev"
        self.registry.tags[REPOS[-1], dev] = OTHER
        self.assertEqual(self.attempt(), "dev-protected")
        self.assertFalse(any(t == dev for _, t in self.registry.writes))
        self.assertEqual(self.attempt(replace_dev=OTHER), "complete")

    def test_rewritten_tag_stops_publication(self):
        moved = Release(STABLE.id, STABLE.tag, "c" * 40)
        with self.assertRaisesRegex(ValueError, "identity changed"):
            publish(RESULT, REPOS, self.registry, release=STABLE, resolve=lambda tag: moved)
        self.assertEqual(self.registry.writes, [])

    @patch("publish.subprocess.check_output")
    def test_peel_annotated_latest(self, get):
        get.side_effect = [
            '{"tag_name":"v3.0.0","id":498421283,"draft":false,"prerelease":false}',
            '{"object":{"type":"tag","sha":"abc"}}',
            '{"object":{"type":"commit","sha":"' + STABLE.commit + '"}}',
        ]
        self.assertEqual(github_release("hacan359/xerabora"), STABLE)
        self.assertEqual(get.call_args_list[0].args[0][-1], "repos/hacan359/xerabora/releases/latest")
        self.assertEqual(get.call_args.args[0][-1], "repos/hacan359/xerabora/git/tags/abc")
