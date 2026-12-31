import os
from pathlib import Path
import subprocess
import tempfile
import unittest


class LoadedTests(unittest.TestCase):
    def test_push_and_readback(self):
        script = Path(__file__).resolve().parents[1] / "actions/container-push/push.sh"
        with tempfile.TemporaryDirectory() as root:
            docker = Path(root) / "docker"
            docker.write_text("""#!/bin/bash
echo "$1" >> "$LOG"
case "$1" in
  image) echo "$LOCAL" ;;
  tag) test "$2" = "$IMAGE_ID" ;;
  push) echo "version: digest: $PUSHED size: 71" ;;
  buildx) echo "$REMOTE" ;;
  *) exit 2 ;;
esac
""")
            docker.chmod(0o755)
            log = Path(root) / "calls"
            output = Path(root) / "output"
            local, digest = ("sha256:" + c*64 for c in "ab")
            env = dict(os.environ, PATH=root+":"+os.environ["PATH"], LOG=str(log),
                       GITHUB_EVENT_NAME="push", CANDIDATE="local/app:ci", IMAGE_ID=local,
                       LOCAL=local, PUSHED=digest, REMOTE=digest, EXPECTED="", REGISTRY="",
                       REFS="ghcr.io/user/app:tag\nforgejo.treyturner.info/user/app:tag",
                       GITHUB_OUTPUT=str(output), GITHUB_STEP_SUMMARY=os.devnull)

            def run(**options):
                log.write_text("")
                return subprocess.run(["bash", script], env=dict(env, **options), capture_output=True)

            self.assertEqual(run().returncode, 0)
            self.assertEqual(output.read_text().strip(), "digest="+digest)
            self.assertEqual(log.read_text().count("push"), 2)
            self.assertEqual(run(REGISTRY="ghcr.io", EXPECTED=digest).returncode, 0)
            self.assertEqual(log.read_text().count("push"), 1)
            for options in [dict(LOCAL=digest), dict(REGISTRY="missing"), dict(GITHUB_EVENT_NAME="pull_request")]:
                self.assertNotEqual(run(**options).returncode, 0)
                self.assertNotIn("push", log.read_text())
            for options in [dict(REMOTE=local), dict(EXPECTED=local)]:
                self.assertNotEqual(run(**options).returncode, 0)
