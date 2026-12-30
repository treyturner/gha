import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_publish import INDEX, NEW, OTHER, REPOS, RESULT, STABLE, Registry
from mutable import check_order, newest, selected_release
from publish import publish, sha256, verify_bundle


class MutableTests(unittest.TestCase):
    def setUp(self):
        self.registry = Registry()
        for repo in REPOS:
            for tag in (STABLE.tag, STABLE.tag + "-dev", "latest"):
                self.registry.tags[repo, tag] = OTHER

    def attempt(self, latest=STABLE):
        return publish(RESULT, REPOS, self.registry, mutable=True, release=STABLE,
                       resolve=lambda tag: STABLE if tag else latest)

    def test_replace_same_version_and_resume_interrupted_third_registry(self):
        first, second, third = REPOS
        self.registry.tags[first, STABLE.tag] = INDEX
        attach = self.registry.attach

        def interrupt(repo, tag, digest):
            if repo == third and tag == STABLE.tag:
                raise ConnectionError()
            attach(repo, tag, digest)

        self.registry.attach = interrupt
        receipt = self.attempt()
        self.assertEqual(receipt["status"], "version-incomplete")
        self.assertEqual(receipt["candidate"], STABLE.tag + "-dev-123.1")
        self.assertEqual(receipt["phases"][-1]["attempted"], (second, third))
        self.assertTrue(all(self.registry.read(repo, "latest") == OTHER for repo in REPOS))
        self.registry.attach = attach
        self.registry.writes.clear()
        self.assertEqual(self.attempt()["status"], "complete")
        self.assertEqual(self.registry.writes, [(third, STABLE.tag)] + [(r, "latest") for r in REPOS])
        self.registry.writes.clear()
        self.assertEqual(self.attempt()["status"], "complete")
        self.assertFalse(self.registry.writes)

    def test_nonrelease_and_backfill(self):
        prefix = "ref-" + STABLE.commit
        receipt = publish(RESULT, REPOS, self.registry, mutable=True, dev_prefix=prefix)
        self.assertEqual(receipt["status"], "dev-only")
        self.assertTrue(all(tag.startswith(prefix + "-dev") for _, tag in self.registry.writes))
        self.assertEqual(self.attempt(NEW)["status"], "version-only")
        self.assertTrue(all(self.registry.read(repo, "latest") == OTHER for repo in REPOS))

    def test_older_run_or_attempt_cannot_displace_newer_candidate(self):
        for suffix in ("124.1", "123.2"):
            self.registry.tags = lambda repo: [STABLE.tag + "-dev-" + suffix] if repo == REPOS[-1] else []
            with self.assertRaisesRegex(ValueError, "newer shipment"):
                check_order(self.registry, REPOS, STABLE.tag, RESULT)
        self.registry.tags = lambda repo: [STABLE.tag + "-dev-123.1", NEW.tag + "-dev-124.1"]
        check_order(self.registry, REPOS, STABLE.tag, RESULT)

    @patch("mutable.github_release")
    @patch("mutable.subprocess.check_output", return_value="v2.9.9\nv2.10.0\nv3.0.0rc1\n")
    def test_newest_is_numeric_stable(self, command, release):
        newest("beetbox/beets")
        release.assert_called_once_with("beetbox/beets", "v2.10.0")

    @patch("mutable.stable_tags", return_value={NEW.tag})
    def test_unreleased_tag_is_dev_only_and_higher_published_version_holds_latest(self, tags):
        self.assertIsNone(selected_release("example/repo", STABLE.tag))
        self.registry.tags[REPOS[1], NEW.tag] = OTHER
        receipt = publish(RESULT, REPOS, self.registry, release=STABLE, mutable=True,
                          resolve=lambda tag: STABLE, hold_latest=True)
        self.assertEqual(receipt["status"], "version-only")
        self.assertTrue(all(self.registry.read(repo, "latest") == OTHER for repo in REPOS))

    @patch("publish.inventory")
    def test_exact_platforms(self, inventory):
        subject = {"platforms": {"linux/amd64": {"manifest": INDEX}}, "index": INDEX}
        inventory.return_value = subject
        result = dict(schema="container-result.v1", outcome="passed", phase="test",
                      platforms={"linux/amd64": "passed"}, subject=subject)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "result.json")
            path.write_text(json.dumps(result))
            args = Path(d), sha256(path), {}
            verify_bundle(*args, platforms=("linux/amd64",))
            with self.assertRaisesRegex(ValueError, "passing platform"):
                verify_bundle(*args)
            result["platforms"]["linux/arm64"] = "passed"
            path.write_text(json.dumps(result))
            with self.assertRaisesRegex(ValueError, "platform set"):
                verify_bundle(Path(d), sha256(path), {})
