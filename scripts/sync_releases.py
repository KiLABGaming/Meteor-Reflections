"""Meteor Reflections: keep every Meteor Client build, after meteorclient.com replaces it with a newer one.

Meteor's site and Maven keep only the newest dev build of each Minecraft version: each new build replaces the
one before it. Meteor's older full releases (0.5.x) aren't listed on the site at all. Each run:
  1. Reads meteorclient.com's list of the builds it currently offers (for the README table).
  2. Reads Meteor's Maven (maven.meteordev.org): every full release and the current dev build of every version.
  3. Copies Meteor's `master` and Minecraft-version branches, full history, into this repo as source/<branch>.
  4. For each new build: downloads the jar, verifies it against the Maven's checksum, reads its Minecraft
     version, build number and source commit, tags that commit and creates a GitHub Release with the jar.
  5. Starts the AllMinecraft publish workflow for releases not yet published there, a few an hour
     (allminecraft_backlog.py), so its rate limits are never hit.
  6. Regenerates the version table in the README.

Standard library only. Needs `git` and the `gh` CLI (authenticated via GH_TOKEN in CI) unless run
with --dry-run, which downloads and verifies everything but pushes and publishes nothing.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import allminecraft_backlog
from official_releases import OfficialBuild, fetch_official_builds
from source_mirror import SourceMirror, disable_foreign_workflows
from version_table import render_table, replace_table, version_sort_key

MAVEN_BASE = "https://maven.meteordev.org"
MAVEN_REPOSITORIES = ("releases", "snapshots")
ARTIFACT_PATH = "meteordevelopment/meteor-client"
LOADERS = ("fabric",)  # Meteor Client is a Fabric mod
SOURCE_REPO = "https://github.com/MeteorDevelopment/meteor-client"
AUTHOR_PROFILE = "https://github.com/MeteorDevelopment"
OFFICIAL_SITE = "https://meteorclient.com"
USER_AGENT = "meteor-reflections"
DEFAULT_REPO = "KiLABGaming/Meteor-Reflections"
HTTP_TIMEOUT_SECONDS = 60
MAX_WORKERS = 8

SNAPSHOT_SUFFIX = "-SNAPSHOT"

# What can go wrong with one build without stopping the others: network errors (including a connection cut
# mid-download, which raises http.client.IncompleteRead, not URLError), gh failures, and a bad or odd jar.
BUILD_ERRORS = (RuntimeError, OSError, http.client.HTTPException, subprocess.CalledProcessError,
                zipfile.BadZipFile, KeyError, ValueError)

# Builds that can't be mirrored, by tag, with the reason. Checked before downloading, so a known case
# doesn't fail every run. GPL-3.0 needs the exact source of each jar, so a build is never guessed at.
SKIPPED_BUILDS = {
    "0.5.3-snapshot.20230722.145159": "records no source commit, and no single commit matches it: the jar says "
                                      "0.5.3 for Minecraft 1.19.4, but Meteor's code had moved to 1.20.1 by the "
                                      "time it was uploaded",
}


@dataclass(frozen=True)
class LoaderJar:
    loader: str
    file_name: str
    url: str
    # Snapshot timestamp like "20261201.235937"; None for full releases.
    timestamp: str | None


@dataclass
class Build:
    """The jar of one Maven version (e.g. "26.3-SNAPSHOT" or "0.5.9")."""

    maven_version: str
    jars: list[LoaderJar] = field(default_factory=list)

    @property
    def is_snapshot(self) -> bool:
        return self.maven_version.endswith(SNAPSHOT_SUFFIX)

    @property
    def version(self) -> str:
        """Meteor's version: "26.3", "1.21.11", "0.5.9"."""
        return self.maven_version.removesuffix(SNAPSHOT_SUFFIX)

    @property
    def tag(self) -> str:
        return build_tag(self.version, [jar.timestamp for jar in self.jars])


def build_tag(version: str, timestamps: list[str | None]) -> str:
    """Release tag for a build.

    Full releases are tagged with the plain version ("0.5.9").
    Dev builds get their Maven timestamp ("26.3-snapshot.20261201.235937"), so every new build of a
    version produces a new tag and a new release, and the older ones stay.
    """
    stamps = [stamp for stamp in timestamps if stamp]
    if not stamps:
        return version
    return f"{version}-snapshot.{max(stamps)}"


# --------------------------------------------------------------------------- HTTP


def http_get(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
        return response.read()


def http_get_optional(url: str) -> bytes | None:
    try:
        return http_get(url)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise


# ------------------------------------------------------------------ Maven metadata


def parse_versions(metadata_xml: bytes) -> list[str]:
    root = ET.fromstring(metadata_xml)
    return [node.text.strip() for node in root.iterfind("./versioning/versions/version") if node.text]


def parse_snapshot_jar_value(metadata_xml: bytes) -> str | None:
    """Return the resolved snapshot version ("26.3-20261201.235937-46") of the jar."""
    root = ET.fromstring(metadata_xml)
    for node in root.iterfind("./versioning/snapshotVersions/snapshotVersion"):
        extension = node.findtext("extension")
        classifier = node.findtext("classifier")
        if extension == "jar" and not classifier:
            return node.findtext("value")
    return None


def snapshot_timestamp(resolved_value: str, maven_version: str) -> str:
    """"26.3-20261201.235937-46" -> "20261201.235937"."""
    base = maven_version.removesuffix(SNAPSHOT_SUFFIX)
    match = re.fullmatch(re.escape(base) + r"-(\d{8}\.\d{6})-\d+", resolved_value)
    if not match:
        raise ValueError(f"Unexpected snapshot value {resolved_value!r} for {maven_version}")
    return match.group(1)


def artifact_base(repository: str) -> str:
    return f"{MAVEN_BASE}/{repository}/{ARTIFACT_PATH}"


def list_versions(repository: str) -> list[str]:
    metadata = http_get_optional(f"{artifact_base(repository)}/maven-metadata.xml")
    return parse_versions(metadata) if metadata else []


def resolve_jar(repository: str, maven_version: str) -> LoaderJar | None:
    version_url = f"{artifact_base(repository)}/{maven_version}"
    if not maven_version.endswith(SNAPSHOT_SUFFIX):
        file_name = f"meteor-client-{maven_version}.jar"
        return LoaderJar("fabric", file_name, f"{version_url}/{file_name}", None)

    metadata = http_get_optional(f"{version_url}/maven-metadata.xml")
    if metadata is None:
        print(f"  ! {maven_version}: no snapshot metadata, skipping", file=sys.stderr)
        return None
    value = parse_snapshot_jar_value(metadata)
    if value is None:
        print(f"  ! {maven_version}: no jar in snapshot metadata, skipping", file=sys.stderr)
        return None
    file_name = f"meteor-client-{value}.jar"
    return LoaderJar("fabric", file_name, f"{version_url}/{file_name}", snapshot_timestamp(value, maven_version))


def discover_builds() -> list[Build]:
    with ThreadPoolExecutor(max_workers=len(MAVEN_REPOSITORIES)) as pool:
        versions_by_repository = dict(zip(MAVEN_REPOSITORIES, pool.map(list_versions, MAVEN_REPOSITORIES)))

    pairs = [(repository, version) for repository, versions in versions_by_repository.items()
             for version in versions
             # Each repository only holds its own kind; anything else is a stray upload.
             if version.endswith(SNAPSHOT_SUFFIX) == (repository == "snapshots")]
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        jars = list(pool.map(lambda pair: resolve_jar(*pair), pairs))

    builds = [Build(maven_version, [jar]) for (_, maven_version), jar in zip(pairs, jars) if jar is not None]

    # Oldest first, full release before the dev build of the same version,
    # so the newest Meteor version is created last.
    return sorted(builds, key=lambda b: (version_sort_key(b.version), b.is_snapshot))


# ------------------------------------------------------------- download + verify


@dataclass(frozen=True)
class VerifiedJar:
    jar: LoaderJar
    path: Path
    sha256: str
    verified_with: str


def download_and_verify(jar: LoaderJar, directory: Path) -> VerifiedJar:
    """Download a jar and check it against the strongest checksum the Maven publishes."""
    content = http_get(jar.url)
    for algorithm in ("sha512", "sha256", "sha1"):
        published = http_get_optional(f"{jar.url}.{algorithm}")
        if published is None:
            continue
        expected = published.decode().split()[0].strip().lower()
        actual = hashlib.new(algorithm, content).hexdigest()
        if actual != expected:
            raise RuntimeError(f"{algorithm} mismatch for {jar.url}: expected {expected}, got {actual}")
        path = directory / jar.file_name
        path.write_bytes(content)
        return VerifiedJar(jar, path, hashlib.sha256(content).hexdigest(), algorithm)
    raise RuntimeError(f"No published checksum for {jar.url}; refusing to mirror an unverified jar")


# --------------------------------------------------------------- what's in a jar

PLAIN_MC_VERSION = re.compile(r"\d+\.\d+(?:\.\d+)?")


@dataclass(frozen=True)
class JarInfo:
    """What Meteor's build wrote into the jar."""

    mc_versions: tuple[str, ...]
    build_number: str | None
    commit: str | None


def read_jar_info(content: bytes, fallback_mc: str) -> JarInfo:
    """Minecraft versions, build number and source commit, from fabric.mod.json and the manifest."""
    with zipfile.ZipFile(io.BytesIO(content)) as jar:
        mod = json.loads(jar.read("fabric.mod.json"))
        try:
            manifest = jar.read("META-INF/MANIFEST.MF").decode("utf-8", "replace")
        except KeyError:
            manifest = ""
    custom = mod.get("custom") or {}

    # Exact versions when the mod lists them (["1.21.2", "1.21.3"]); otherwise the version it was compiled
    # against (the manifest), since a range like ">=1.19.4" isn't a promise it works on later versions.
    depends = (mod.get("depends") or {}).get("minecraft")
    listed = depends if isinstance(depends, list) else []
    compiled = re.search(r"^Fabric-Minecraft-Version:\s*(\S+)", manifest, re.MULTILINE)
    if listed and all(PLAIN_MC_VERSION.fullmatch(v) for v in listed):
        mc_versions = tuple(sorted(set(listed), key=version_sort_key))
    elif compiled:
        mc_versions = (compiled.group(1),)
    else:
        mc_versions = (fallback_mc,)

    build_number = str(custom.get("meteor-client:build_number") or "").strip()
    if not build_number.isdigit():
        suffix = re.fullmatch(r".+-(\d+)", str(mod.get("version") or ""))
        build_number = suffix.group(1) if suffix else ""
    commit = str(custom.get("meteor-client:commit") or "").strip().lower()
    return JarInfo(mc_versions, build_number or None, commit or None)


def version_of_tag(tag: str) -> str:
    """"26.3-snapshot.20261201.235937" -> "26.3"; "0.5.9" -> "0.5.9"."""
    return tag.split("-snapshot.", 1)[0]


def publish_order(tags: list[str]) -> list[str]:
    """Oldest Meteor version first; within a version the full release, then dev builds oldest first
    (timestamps sort as text)."""
    return sorted(tags, key=lambda tag: (version_sort_key(version_of_tag(tag)), tag))


def newest_tags(releases: dict[str, str]) -> dict[str, tuple[str, str]]:
    """Meteor version -> (tag, title) of its newest release here. A full release wins over dev builds,
    and among dev builds the newest timestamp wins (timestamps sort as text)."""
    newest: dict[str, tuple[str, str]] = {}
    for tag in sorted(releases, key=lambda t: ("-snapshot." not in t, t)):
        newest[version_of_tag(tag)] = (tag, releases[tag])
    return newest


# ------------------------------------------------------------------ GitHub release

LOADER_NAMES = {"fabric": "Fabric"}


def run_gh(*args: str) -> str:
    result = subprocess.run(["gh", *args], check=True, capture_output=True, text=True, encoding="utf-8")
    return result.stdout


def existing_releases(repo: str) -> tuple[dict[str, str], set[str]]:
    """(tag -> title for published releases, tags of draft releases) in `repo`.

    A draft is what `gh release create` leaves behind when a run dies mid-upload; it gets recreated.
    """
    output = run_gh("api", "--paginate", f"repos/{repo}/releases?per_page=100",
                    "--jq", ".[] | {tag_name, name, draft}")
    releases = [json.loads(line) for line in output.splitlines() if line.strip()]
    published = {r["tag_name"]: r["name"] or "" for r in releases if not r["draft"]}
    drafts = {r["tag_name"] for r in releases if r["draft"]}
    return published, drafts


def build_label(build: Build, info: JarInfo) -> str:
    """"build 46", "dev build 2023-07-22", or "" for a full release."""
    if not build.is_snapshot:
        return ""
    if info.build_number:
        return f"build {info.build_number}"
    day = build.tag.split("-snapshot.", 1)[1].split(".", 1)[0]
    return f"dev build {day[:4]}-{day[4:6]}-{day[6:]}"


def release_title(build: Build, info: JarInfo) -> str:
    label = build_label(build, info)
    return f"Meteor Client {build.version}{' ' + label if label else ''} (Minecraft {', '.join(info.mc_versions)})"


# How the source commit was found -> the sentence the release notes use for it.
SOURCE_MATCH = {
    "recorded": "It's the commit recorded inside the jar (`meteor-client:commit` in `fabric.mod.json`).",
    "tag": "It's the commit of Meteor's own git tag `v{version}` for this release.",
}


def release_notes(build: Build, info: JarInfo, verified: list[VerifiedJar], repo: str, source_sha: str,
                  matched_by: str) -> str:
    mc = ", ".join(info.mc_versions)
    label = build_label(build, info)
    what = f"Meteor Client {build.version}{' ' + label if label else ''}"
    if build.is_snapshot:
        kind = (f"This is a development build. [meteorclient.com]({OFFICIAL_SITE}) only offers the newest build of "
                "each Minecraft version, so this one is kept here after a newer build replaces it.")
    else:
        kind = (f"This is a full release. [meteorclient.com]({OFFICIAL_SITE}) no longer lists it, so it's kept here.")
    rows = "\n".join(
        f"| {LOADER_NAMES[v.jar.loader]} | [`{v.jar.file_name}`]({v.jar.url}) | `{v.sha256}` |" for v in verified
    )
    return f"""\
{what} for **Minecraft {mc}**, built by the **[Meteor Development]({AUTHOR_PROFILE})** team.
{kind}

This jar is a byte-for-byte copy of Meteor's own build, verified against the checksum on their Maven before being attached here.

| Loader | Original file on Meteor's Maven | SHA-256 |
|---|---|---|
{rows}

**Source code:** the "Source code" downloads below are the exact commit [`{source_sha[:7]}`](https://github.com/{repo}/tree/{source_sha}) \
([on Meteor's repo]({SOURCE_REPO}/commit/{source_sha})). {SOURCE_MATCH[matched_by].format(version=build.version)} \
Meteor Client is licensed under [GPL-3.0](https://github.com/{repo}/blob/main/LICENSE).

All credit goes to the [Meteor Client]({SOURCE_REPO}) developers. This is an unofficial mirror, not affiliated with them.
"""


def publish(build: Build, title: str, notes: str, verified: list[VerifiedJar], repo: str, is_latest: bool,
            notes_dir: Path) -> None:
    notes_path = notes_dir / f"{build.tag}.md"
    notes_path.write_text(notes, encoding="utf-8")
    run_gh(
        "release", "create", build.tag,
        *(str(v.path) for v in verified),
        "--repo", repo,
        "--verify-tag",  # the tag was pushed at the source commit first; never let gh create it
        "--title", title,
        "--notes-file", str(notes_path),
        # Only the newest Meteor version may become "Latest".
        f"--latest={'true' if is_latest else 'false'}",
    )


def source_commit(build: Build, info: JarInfo, mirror: SourceMirror) -> tuple[str, str]:
    """(commit, how it was matched) for a build; see source_mirror's docstring for the order.

    A dev build that records no commit is refused: there's no exact source to ship with it.
    """
    if info.commit:
        sha = mirror.exact_commit(info.commit)
        if sha is None:
            raise RuntimeError(f"commit {info.commit} recorded in the jar isn't in {SOURCE_REPO}")
        return sha, "recorded"
    if build.is_snapshot:
        raise RuntimeError("dev build records no source commit; add it to SKIPPED_BUILDS once checked by hand")
    sha = mirror.tagged_commit(f"v{build.version}")
    if sha is None:
        raise RuntimeError(f"no git tag v{build.version} in {SOURCE_REPO}")
    return sha, "tag"


# ------------------------------------------------------------------------ README


def update_readme(path: Path, official: dict[str, OfficialBuild], releases: dict[str, str], repo: str) -> None:
    """Regenerate the version table; the workflow commits the README if it changed."""
    readme = path.read_text(encoding="utf-8")
    updated = replace_table(readme, render_table(official, newest_tags(releases), repo))
    if updated == readme:
        print("README table unchanged")
        return
    path.write_text(updated, encoding="utf-8", newline="\n")
    print("README table updated")


# --------------------------------------------------------------------------- main


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY"),
                        help="owner/name of the GitHub repo to publish to (default: $GITHUB_REPOSITORY)")
    parser.add_argument("--dry-run", action="store_true",
                        help="download and verify everything, but push and publish nothing")
    parser.add_argument("--only", metavar="VERSION", action="append",
                        help="limit to these Meteor versions (repeatable), e.g. --only 26.3 --only 0.5.9")
    parser.add_argument("--source-dir", type=Path,
                        help="bare git repo to keep Meteor's source in (default: a temporary directory)")
    parser.add_argument("--push-url", default=os.environ.get("SOURCE_PUSH_URL"),
                        help="git URL that source branches and tags are pushed to (default: $SOURCE_PUSH_URL)")
    parser.add_argument("--readme", type=Path, default=Path("README.md"),
                        help="README whose version table is regenerated (default: README.md)")
    return parser.parse_args()


def release_build(build: Build, mirror: SourceMirror, repo: str | None, is_latest: bool, has_draft: bool,
                  tmp_dir: Path) -> str:
    """Verify, tag and release one build; returns its release title."""
    build_dir = tmp_dir / build.tag
    build_dir.mkdir()
    with ThreadPoolExecutor(max_workers=len(build.jars)) as pool:
        verified = list(pool.map(lambda jar: download_and_verify(jar, build_dir), build.jars))
    summary = ", ".join(f"{v.jar.loader} ({v.verified_with} ok)" for v in verified)

    info = read_jar_info(verified[0].path.read_bytes(), build.version)
    sha, matched_by = source_commit(build, info, mirror)
    title = release_title(build, info)

    if repo is None:
        print(f"[dry-run] {build.tag}: {title}: {summary}")
        print(f"[dry-run] would tag {build.tag} at {sha} (matched by {matched_by})")
        return title
    sha = mirror.push_tag(build.tag, sha)
    if has_draft:
        # Left by a run that died mid-upload. Deleting the draft release keeps its tag.
        run_gh("release", "delete", build.tag, "--repo", repo, "--yes")
    notes = release_notes(build, info, verified, repo, sha, matched_by)
    publish(build, title, notes, verified, repo, is_latest, tmp_dir)
    print(f"Released {build.tag} at {sha[:7]}: {summary}")
    return title


def publish_backlog(repo: str, tags: list[str]) -> None:
    """Start the AllMinecraft publish workflow for the releases that still need it, within the budget.

    Releases created with GITHUB_TOKEN don't fire `release` events, so that workflow is started explicitly.
    Problems here are reported but don't fail the sync: the releases are already published on GitHub, and
    the next run picks up whatever is left.
    """
    workflow = allminecraft_backlog.WORKFLOW
    now = datetime.now(timezone.utc)
    try:
        result = allminecraft_backlog.plan(publish_order(tags), allminecraft_backlog.fetch_runs(repo, run_gh, now),
                                           now)
    except (subprocess.CalledProcessError, ValueError, KeyError) as error:
        detail = error.stderr if isinstance(error, subprocess.CalledProcessError) else error
        print(f"WARNING: could not read {workflow} runs, so nothing was sent to AllMinecraft: {detail}",
              file=sys.stderr)
        return
    for tag in result.dispatch:
        try:
            allminecraft_backlog.dispatch(repo, tag, run_gh)
            print(f"Dispatched {workflow} for {tag}")
        except subprocess.CalledProcessError as error:
            print(f"WARNING: could not dispatch {workflow} for {tag}: {error.stderr}", file=sys.stderr)
    for tag, code in result.refused.items():
        print(f"WARNING: AllMinecraft refused {tag} ({code or 'no code'}); not retried. Fix it, then run "
              f"{workflow} by hand for that tag.", file=sys.stderr)
    if result.waiting:
        print(f"{result.waiting} release(s) wait for AllMinecraft's rate limit; later runs send them.")


def disable_and_report(repo: str) -> None:
    for path in disable_foreign_workflows(repo):
        print(f"Disabled foreign workflow {path}")


def main() -> int:
    args = parse_args()
    if not args.dry_run and not (args.repo and args.push_url):
        print("--repo and --push-url (or $GITHUB_REPOSITORY and $SOURCE_PUSH_URL) are required unless --dry-run",
              file=sys.stderr)
        return 2
    repo = None if args.dry_run else args.repo

    with ThreadPoolExecutor(max_workers=2) as pool:
        official_future = pool.submit(fetch_official_builds)
        builds_future = pool.submit(discover_builds)
        official, builds = official_future.result(), builds_future.result()

    for build in builds:
        if build.tag in SKIPPED_BUILDS:
            print(f"Skipping {build.tag}: {SKIPPED_BUILDS[build.tag]}")
    builds = [b for b in builds if b.tag not in SKIPPED_BUILDS]
    if args.only:
        builds = [b for b in builds if b.version in set(args.only)]
    print(f"meteorclient.com offers {len(official)} Minecraft versions; "
          f"{len(builds)} builds on Meteor's Maven: {', '.join(b.tag for b in builds) or 'none'}")

    releases, drafts = existing_releases(repo) if repo else ({}, set())
    pending = [b for b in builds if b.tag not in releases]
    print(f"{len(pending)} not yet released")

    failures = 0
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        mirror = SourceMirror(args.source_dir or tmp_dir / "source.git", None if args.dry_run else args.push_url)
        branches = mirror.fetch()
        # Meteor's CI workflows arrive with the source branches. Disable them before and after pushing,
        # so any already known never run and any new ones are switched off as soon as GitHub registers them.
        if repo:
            disable_and_report(repo)
        mirror.push_branches()
        print(f"Source: {len(branches)} branches synced from MeteorDevelopment/meteor-client")
        if repo:
            disable_and_report(repo)

        newest_version = max((version_sort_key(b.version) for b in builds), default=())
        for build in pending:
            try:
                is_latest = build.is_snapshot and version_sort_key(build.version) == newest_version
                releases[build.tag] = release_build(build, mirror, repo, is_latest, build.tag in drafts, tmp_dir)
            except BUILD_ERRORS as error:
                failures += 1
                detail = error.stderr if isinstance(error, subprocess.CalledProcessError) else error
                print(f"FAILED {build.tag}: {detail}", file=sys.stderr)

    if repo:
        publish_backlog(repo, list(releases))
    update_readme(args.readme, official, releases, args.repo or DEFAULT_REPO)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
