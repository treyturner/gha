import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_publish import INDEX, NEW, OTHER, REPOS, RESULT, STABLE, Registry
from mutable import check_order, newest, selected_release, stage
from publish import NUMERIC, STABLE as PREFIXED, Release, publish, sha256, verify_bundle


class Tags(dict):
    def __call__(self, repo):
        return [tag for owner, tag in self if owner == repo]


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

    @patch("mutable.subprocess.check_output")
    def test_named_dev_rechecks_branch_or_tag_and_preserves_default(self, gh):
        env = dict(RELEASE_FORMAT="v-prefixed", UPSTREAM="org/game", COMMIT=STABLE.commit,
                   GITHUB_REPOSITORY="owner/image", GITHUB_SHA="a" * 40)
        for ref, alias, source in (
                ("refs/heads/Feature/My--Change", "feature-my-change", "refs/heads/Feature/My--Change"),
                ("v1.2.3-rc1", "v1.2.3-rc1", "refs/tags/v1.2.3-rc1")):
            registry = Registry()
            registry.tags = Tags()
            request = dict(env, REQUEST=ref, VERSION=ref)
            result = dict(RESULT, expected_version=ref)
            named = dict(request, NAMED_DEV="true")
            gh.side_effect = ["b" * 40]
            with self.assertRaisesRegex(ValueError, "changed"):
                stage(named, result, REPOS, registry)
            self.assertFalse(registry.writes)
            gh.side_effect = [STABLE.commit, env["GITHUB_SHA"]]
            receipt = stage(named, result, REPOS, registry)
            self.assertEqual(gh.call_args_list[-2].args[0][2], "repos/org/game/commits/" + source)
            self.assertEqual(receipt["status"], "dev-only")
            self.assertEqual({t for _, t in registry.writes}, {alias + "-dev", alias + "-dev-123.1"})
            gh.side_effect = [env["GITHUB_SHA"]]
            self.assertEqual(stage(request, result, REPOS, registry)["candidate"],
                             "ref-" + STABLE.commit + "-dev-123.1")
        ref = "refs/heads/v1.2.3"
        with self.assertRaisesRegex(ValueError, "shadow"):
            stage(dict(env, NAMED_DEV="true", REQUEST=ref, VERSION=ref),
                  dict(RESULT, expected_version=ref), REPOS, registry)

    @patch("mutable.stable_tags", return_value=set())
    @patch("mutable.subprocess.check_output")
    def test_dev_only_preserves_named_tag_and_resumes_only_missing_alias(self, gh, tags):
        first, second, third = REPOS
        env = dict(RELEASE_FORMAT="numeric", UPSTREAM="org/game", COMMIT=STABLE.commit,
                   GITHUB_REPOSITORY="owner/image", GITHUB_SHA="a" * 40)
        for tag in ("0.35.0", "0.36-a0", STABLE.tag):
            registry = Registry()
            alias, candidate = tag + "-dev", tag + "-dev-123.1"
            registry.tags = Tags({(first, alias): INDEX})
            attach = registry.attach

            def interrupt(repo, name, digest):
                if repo == third:
                    raise ConnectionError()
                attach(repo, name, digest)

            def attempt():
                gh.side_effect = [STABLE.commit, env["GITHUB_SHA"]]
                return stage(dict(env, REQUEST=tag, VERSION=tag),
                             dict(RESULT, expected_version=tag), REPOS, registry)

            registry.attach = interrupt
            self.assertEqual(attempt()["status"], "dev-incomplete")
            self.assertEqual(gh.call_args_list[-2].args[0][2], "repos/org/game/commits/refs/tags/" + tag)
            self.assertEqual(registry.writes, [(r, candidate) for r in REPOS] + [(second, alias)])
            registry.writes.clear()
            registry.attach = attach
            self.assertEqual(attempt()["status"], "dev-only")
            self.assertEqual(registry.writes, [(third, alias)])
            registry.writes.clear()
            self.assertEqual(attempt()["status"], "dev-only")
            self.assertFalse(registry.writes)

    @patch("mutable.subprocess.check_output", return_value="b" * 40)
    def test_dev_only_rejects_changed_tag_or_source_before_writes(self, gh):
        env = dict(RELEASE_FORMAT="numeric", UPSTREAM="org/game", COMMIT=STABLE.commit, VERSION=STABLE.tag)
        for ref in ("other", STABLE.tag):
            with self.assertRaises(ValueError):
                stage(dict(env, REQUEST=ref), RESULT, REPOS, self.registry)
        self.assertFalse(self.registry.writes)

    @patch("mutable.github_release")
    @patch("mutable.subprocess.check_output")
    def test_numeric_release_replaces_version_and_only_newest_advances_latest(self, gh, release):
        tag = "0.35.0"
        current = Release(1, tag, STABLE.commit)
        env = dict(RELEASE_FORMAT="numeric", UPSTREAM="org/game", COMMIT=STABLE.commit,
                   REQUEST=tag, VERSION=tag, GITHUB_REPOSITORY="owner/image", GITHUB_SHA="a" * 40)
        release.side_effect = lambda upstream, name, pattern: current if name == tag else NEW
        result = dict(RESULT, expected_version=tag)
        for upstream_newer, published_newer in ((False, False), (True, False), (False, True)):
            registry = Registry()
            registry.tags = Tags({(r, alias): OTHER for r in REPOS for alias in (tag, "latest")})
            if published_newer:
                registry.tags[REPOS[-1], "0.36.0"] = OTHER
            stable = "0.9.0\n0.35.0\n0.36.0-debian\nv4.0.0\n" + ("0.36.0\n" if upstream_newer else "")
            gh.side_effect = lambda args, **kw: stable if "--paginate" in args else env["GITHUB_SHA"]
            receipt = stage(env, result, REPOS, registry)
            held = upstream_newer or published_newer
            self.assertEqual(receipt["status"], "version-only" if held else "complete")
            for repo in REPOS:
                self.assertEqual(registry.read(repo, tag), INDEX)
                self.assertEqual(registry.read(repo, "latest"), OTHER if held else INDEX)
        with self.assertRaisesRegex(ValueError, "tested source"):
            stage(dict(env, COMMIT="b" * 40), result, REPOS, registry)
        for options in (dict(mutable=True), dict(pattern=NUMERIC)):
            with self.assertRaisesRegex(ValueError, "stable release"):
                publish(result, REPOS, registry, **options)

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
        release.assert_called_once_with("beetbox/beets", "v2.10.0", pattern=PREFIXED)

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
