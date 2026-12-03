import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import source_mirror  # noqa: E402


def git(*args, cwd, env=None):
    result = subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True, env={**os.environ, **(env or {})}
    )
    return result.stdout.strip()


def commit(repo, message, date):
    env = {"GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date}
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", message,
        cwd=repo, env=env)
    return git("rev-parse", "HEAD", cwd=repo)


class PureFunctionsTest(unittest.TestCase):
    def test_is_source_branch(self):
        for name in ("master", "1.21.11", "26.1.2", "1.21"):
            self.assertTrue(source_mirror.is_source_branch(name), name)
        for name in ("mc-update", "translations", "1.21.1-compat", "main", "26"):
            self.assertFalse(source_mirror.is_source_branch(name), name)


class SourceMirrorTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        self.upstream = tmp / "upstream"
        self.upstream.mkdir()
        git("init", "-q", "-b", "master", cwd=self.upstream)
        # GitHub serves any commit by its SHA; a local repo needs this to do the same.
        git("config", "uploadpack.allowAnySHA1InWant", "true", cwd=self.upstream)
        self.first = commit(self.upstream, "first", "2026-09-10T00:00:00Z")
        git("-c", "user.name=t", "-c", "user.email=t@t", "tag", "-a", "v0.5.9", "-m", "0.5.9", cwd=self.upstream)
        self.second = commit(self.upstream, "second", "2026-09-20T00:00:00Z")
        git("branch", "1.21.11", cwd=self.upstream)
        # A commit only on a branch that isn't copied, like one a build was made from before a rewrite.
        git("checkout", "-q", "-b", "mc-update", cwd=self.upstream)
        self.elsewhere = commit(self.upstream, "elsewhere", "2026-09-25T00:00:00Z")
        git("checkout", "-q", "master", cwd=self.upstream)

        self.origin = tmp / "origin.git"
        git("init", "-q", "--bare", str(self.origin), cwd=tmp)
        self.work_dir = tmp / "work"

        patcher = mock.patch.object(source_mirror, "UPSTREAM_REPO_URL", str(self.upstream))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)

    def origin_refs(self):
        return git("for-each-ref", "--format=%(refname) %(objectname)", cwd=self.origin)

    def test_fetch_copies_master_and_version_branches(self):
        mirror = source_mirror.SourceMirror(self.work_dir, None)
        self.assertEqual(mirror.fetch(), ["1.21.11", "master"])
        self.assertEqual(git("rev-parse", "refs/heads/source/master", cwd=self.work_dir), self.second)

    def test_exact_commit_fetches_a_commit_no_copied_branch_has(self):
        mirror = source_mirror.SourceMirror(self.work_dir, None)
        mirror.fetch()
        self.assertEqual(mirror.exact_commit(self.second), self.second)
        self.assertEqual(mirror.exact_commit(self.elsewhere.upper()), self.elsewhere)

    def test_exact_commit_rejects_unknown_or_malformed(self):
        mirror = source_mirror.SourceMirror(self.work_dir, None)
        mirror.fetch()
        self.assertIsNone(mirror.exact_commit("0" * 40))
        self.assertIsNone(mirror.exact_commit("not-a-sha"))

    def test_tagged_commit_peels_annotated_tag(self):
        mirror = source_mirror.SourceMirror(self.work_dir, None)
        mirror.fetch()
        self.assertEqual(mirror.tagged_commit("v0.5.9"), self.first)
        self.assertIsNone(mirror.tagged_commit("v9.9.9"))

    def test_push_branches_and_tags(self):
        mirror = source_mirror.SourceMirror(self.work_dir, str(self.origin))
        mirror.fetch()
        mirror.push_branches()
        self.assertIn(f"refs/heads/source/master {self.second}", self.origin_refs())
        self.assertNotIn("upstream-tags", self.origin_refs())

        tag = "26.3-snapshot.20260920.000000"
        sha = mirror.exact_commit(self.elsewhere)
        self.assertEqual(mirror.push_tag(tag, sha), self.elsewhere)
        self.assertEqual(mirror.push_tag(tag, sha), self.elsewhere)  # idempotent
        self.assertIn(f"refs/tags/{tag} {self.elsewhere}", self.origin_refs())

    def test_existing_tag_is_never_moved(self):
        mirror = source_mirror.SourceMirror(self.work_dir, str(self.origin))
        mirror.fetch()
        tag = "26.3-snapshot.20260920.000000"
        mirror.push_tag(tag, self.second)
        self.assertEqual(mirror.push_tag(tag, self.first), self.second)
        self.assertIn(f"refs/tags/{tag} {self.second}", self.origin_refs())

    def test_dry_run_pushes_nothing(self):
        mirror = source_mirror.SourceMirror(self.work_dir, None)
        mirror.fetch()
        mirror.push_branches()
        mirror.push_tag("26.3-snapshot.20260920.000000", self.second)
        self.assertEqual(self.origin_refs(), "")


class DisableForeignWorkflowsTest(unittest.TestCase):
    def test_disables_only_active_foreign_workflows(self):
        workflows = {"workflows": [
            {"id": 1, "path": ".github/workflows/sync.yml", "state": "active"},
            {"id": 4, "path": ".github/workflows/allminecraft.yml", "state": "active"},
            {"id": 2, "path": ".github/workflows/build.yml", "state": "active"},
            {"id": 3, "path": ".github/workflows/pull-request.yml", "state": "disabled_manually"},
        ]}
        calls = []

        def fake_run(args, **kwargs):
            calls.append(args)
            stdout = json.dumps(workflows) if "PUT" not in args else ""
            return subprocess.CompletedProcess(args, 0, stdout=stdout, stderr="")

        with mock.patch.object(source_mirror.subprocess, "run", side_effect=fake_run):
            disabled = source_mirror.disable_foreign_workflows("KiLABGaming/Meteor-Reflections")

        self.assertEqual(disabled, [".github/workflows/build.yml"])
        puts = [args for args in calls if "PUT" in args]
        self.assertEqual(len(puts), 1)
        self.assertIn("repos/KiLABGaming/Meteor-Reflections/actions/workflows/2/disable", puts[0])


if __name__ == "__main__":
    unittest.main()
