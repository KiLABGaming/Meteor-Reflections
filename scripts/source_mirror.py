"""Keep Meteor Client's source in this repo, with full history, and tie each release to its commit.

Meteor builds from `master`, and keeps some older Minecraft versions on branches named after them
(e.g. "1.21.11"). Each is copied here as "source/<branch>", and every release tag points at the source commit
its jar was built from, so the release's "Source code" downloads are the actual Meteor Client code.

How a build is matched to its commit, best first:
  - dev builds since late 2023 record their commit inside the jar (fabric.mod.json, "meteor-client:commit"),
    so that exact commit is fetched;
  - full releases (0.5.x) match Meteor's own git tag for that version ("v0.5.9").
A dev build that records no commit has no exact source, so it isn't mirrored.

Pushes go to `push_url` (a deploy-key SSH URL in CI) using whatever GIT_SSH_COMMAND the environment
sets; this module never handles keys itself. With `push_url=None` nothing is pushed (dry run).
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

UPSTREAM_REPO_URL = "https://github.com/MeteorDevelopment/meteor-client.git"
DEFAULT_BRANCH = "master"
SOURCE_BRANCH_PREFIX = "source/"
UPSTREAM_TAG_PREFIX = "refs/upstream-tags/"
OWN_WORKFLOWS = frozenset({".github/workflows/sync.yml", ".github/workflows/allminecraft.yml"})

MC_VERSION_BRANCH = re.compile(r"\d+(\.\d+)+")
COMMIT_SHA = re.compile(r"[0-9a-f]{40}")


def is_source_branch(name: str) -> bool:
    """`master` (where Meteor builds from) and branches named after a Minecraft version."""
    return name == DEFAULT_BRANCH or MC_VERSION_BRANCH.fullmatch(name) is not None



class SourceMirror:
    def __init__(self, work_dir: Path, push_url: str | None):
        self.work_dir = Path(work_dir)
        self.push_url = push_url

    def _git(self, *args: str, check: bool = True) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", "-C", str(self.work_dir), *args], check=check, capture_output=True, text=True
        )

    def fetch(self) -> list[str]:
        """Fetch `master` and every Minecraft-version branch of Meteor's repo, full history, as source/<branch>."""
        if not (self.work_dir / "HEAD").exists():
            self.work_dir.mkdir(parents=True, exist_ok=True)
            self._git("init", "-q", "--bare")
        heads = self._git("ls-remote", "--heads", UPSTREAM_REPO_URL).stdout
        branches = sorted(
            name for line in heads.splitlines()
            if is_source_branch(name := line.split("\trefs/heads/", 1)[-1].strip())
        )
        refspecs = [f"+refs/heads/{b}:refs/heads/{SOURCE_BRANCH_PREFIX}{b}" for b in branches]
        if refspecs:
            self._git("fetch", "-q", "--no-tags", UPSTREAM_REPO_URL, *refspecs)
        return branches

    def push_branches(self) -> None:
        """Force-update source/* to follow Meteor. Commits a release tag points at stay alive via the tag."""
        if self.push_url is None:
            return
        prefix = f"refs/heads/{SOURCE_BRANCH_PREFIX}"
        self._git("push", "-q", "--force", self.push_url, f"{prefix}*:{prefix}*")

    def _has_commit(self, sha: str) -> bool:
        return self._git("cat-file", "-e", f"{sha}^{{commit}}", check=False).returncode == 0

    def exact_commit(self, sha: str) -> str | None:
        """The commit a jar records, fetched from Meteor's repo if no source branch contains it any more."""
        sha = sha.strip().lower()
        if not COMMIT_SHA.fullmatch(sha):
            return None
        if not self._has_commit(sha):
            self._git("fetch", "-q", "--no-tags", UPSTREAM_REPO_URL, sha, check=False)
        return sha if self._has_commit(sha) else None

    def tagged_commit(self, upstream_tag: str) -> str | None:
        """The commit Meteor's own git tag (e.g. "v0.5.9") points at."""
        local = f"{UPSTREAM_TAG_PREFIX}{upstream_tag}"
        fetched = self._git("fetch", "-q", "--no-tags", UPSTREAM_REPO_URL,
                            f"+refs/tags/{upstream_tag}:{local}", check=False)
        if fetched.returncode != 0:
            return None
        sha = self._git("rev-parse", "--verify", "--quiet", f"{local}^{{commit}}", check=False).stdout.strip()
        return sha or None

    def push_tag(self, tag: str, sha: str) -> str:
        """Point release tag `tag` at `sha` on the remote and return the commit the tag points at.

        Safe to repeat and never moves an existing tag: if an earlier run already pushed it (and then failed
        before the release was created), that commit wins, so a release's source never changes after the fact.
        """
        if self.push_url is None:
            return sha
        ref = f"refs/tags/{tag}"
        remote = self._git("ls-remote", self.push_url, ref).stdout.split()
        if remote:
            return remote[0]
        self._git("update-ref", ref, sha)
        self._git("push", "-q", self.push_url, ref)
        return sha


def disable_foreign_workflows(repo: str) -> list[str]:
    """Disable every active workflow that isn't ours (Meteor's CI arrives with the source branches)."""
    listing = subprocess.run(
        ["gh", "api", f"repos/{repo}/actions/workflows?per_page=100"],
        check=True, capture_output=True, text=True,
    )
    disabled = []
    for workflow in json.loads(listing.stdout)["workflows"]:
        if workflow["state"] != "active" or workflow["path"] in OWN_WORKFLOWS:
            continue
        subprocess.run(
            ["gh", "api", "-X", "PUT", f"repos/{repo}/actions/workflows/{workflow['id']}/disable"],
            check=True, capture_output=True, text=True,
        )
        disabled.append(workflow["path"])
    return disabled
