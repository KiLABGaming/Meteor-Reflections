import hashlib
import http.client
import io
import json
import sys
import tempfile
import unittest
import urllib.error
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import sync_releases as sync  # noqa: E402

# Trimmed from https://maven.meteordev.org/snapshots/meteordevelopment/meteor-client/maven-metadata.xml
VERSIONS_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<metadata>
  <groupId>meteordevelopment</groupId>
  <artifactId>meteor-client</artifactId>
  <versioning>
    <latest>26.3-SNAPSHOT</latest>
    <versions>
      <version>0.5.9-SNAPSHOT</version>
      <version>1.21.11-SNAPSHOT</version>
      <version>26.3-SNAPSHOT</version>
    </versions>
  </versioning>
</metadata>"""

# Trimmed from .../meteor-client/26.2-SNAPSHOT/maven-metadata.xml
SNAPSHOT_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<metadata modelVersion="1.1.0">
  <versioning>
    <snapshot><timestamp>20261009.074120</timestamp><buildNumber>35</buildNumber></snapshot>
    <snapshotVersions>
      <snapshotVersion><extension>pom</extension><value>26.2-20261009.074120-35</value></snapshotVersion>
      <snapshotVersion><extension>jar</extension><value>26.2-20261009.074120-35</value></snapshotVersion>
      <snapshotVersion><classifier>sources</classifier><extension>jar</extension><value>26.2-20261009.074120-35</value></snapshotVersion>
    </snapshotVersions>
  </versioning>
</metadata>"""

# Trimmed from the fabric.mod.json and META-INF/MANIFEST.MF of real Meteor jars.
MOD_26_2 = {
    "id": "meteor-client", "version": "26.2-35", "license": "GPL-3.0",
    "custom": {"meteor-client:build_number": "35", "meteor-client:commit": "2385f7b4bb9de1a698b4503254bd32f30fd7a87d"},
    "depends": {"java": ">=25", "minecraft": "~26.2", "fabricloader": ">=0.19.3"},
}
MANIFEST_26_2 = "Manifest-Version: 1.0\r\nFabric-Minecraft-Version: 26.2\r\nFabric-Loader-Version: 0.19.3\r\n"
MOD_0_5_9_SNAPSHOT = {
    "id": "meteor-client", "version": "0.5.9-2227",
    "custom": {"meteor-client:commit": "0adc76df4a65906f46d657931e80a58c9b80ab67"},
    "depends": {"java": ">=21", "minecraft": ["1.21.2", "1.21.3"]},
}
MANIFEST_0_5_9 = "Manifest-Version: 1.0\r\nFabric-Minecraft-Version: 1.21.3\r\n"
MOD_0_5_3_SNAPSHOT = {
    "id": "meteor-client", "version": "0.5.3",
    "custom": {"meteor-client:commit": ""},
    "depends": {"java": ">=17", "minecraft": ">=1.19.4"},
}
MANIFEST_0_5_3 = "Manifest-Version: 1.0\r\nFabric-Minecraft-Version: 1.19.4\r\n"


def make_jar(mod: dict, manifest: str | None) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as jar:
        jar.writestr("fabric.mod.json", json.dumps(mod))
        if manifest is not None:
            jar.writestr("META-INF/MANIFEST.MF", manifest)
    return buffer.getvalue()


class MetadataParsingTest(unittest.TestCase):
    def test_parse_versions(self):
        self.assertEqual(sync.parse_versions(VERSIONS_XML), ["0.5.9-SNAPSHOT", "1.21.11-SNAPSHOT", "26.3-SNAPSHOT"])

    def test_parse_snapshot_jar_value_ignores_pom_and_sources(self):
        self.assertEqual(sync.parse_snapshot_jar_value(SNAPSHOT_XML), "26.2-20261009.074120-35")

    def test_snapshot_timestamp(self):
        self.assertEqual(sync.snapshot_timestamp("26.2-20261009.074120-35", "26.2-SNAPSHOT"), "20261009.074120")

    def test_snapshot_timestamp_rejects_unexpected_value(self):
        with self.assertRaises(ValueError):
            sync.snapshot_timestamp("garbage", "26.2-SNAPSHOT")

    def test_discover_keeps_each_repository_to_its_own_kind_and_sorts_oldest_first(self):
        listings = {"releases": ["0.5.9", "0.6.0-SNAPSHOT"], "snapshots": ["26.3-SNAPSHOT", "0.5.9-SNAPSHOT", "0.5.8"]}

        def fake_resolve(repository, version):
            stamp = "20261201.235937" if version.endswith("-SNAPSHOT") else None
            return sync.LoaderJar("fabric", f"{repository}-{version}.jar", f"https://x/{version}", stamp)

        with mock.patch.object(sync, "list_versions", side_effect=lambda r: listings[r]), \
                mock.patch.object(sync, "resolve_jar", side_effect=fake_resolve):
            builds = sync.discover_builds()
        self.assertEqual([b.maven_version for b in builds], ["0.5.9", "0.5.9-SNAPSHOT", "26.3-SNAPSHOT"])


class TaggingTest(unittest.TestCase):
    def test_release_tag_is_plain_version(self):
        self.assertEqual(sync.build_tag("0.5.9", [None]), "0.5.9")

    def test_snapshot_tag_uses_maven_timestamp(self):
        self.assertEqual(sync.build_tag("26.3", ["20261201.235937"]), "26.3-snapshot.20261201.235937")

    def test_version_of_tag(self):
        self.assertEqual(sync.version_of_tag("26.3-snapshot.20261201.235937"), "26.3")
        self.assertEqual(sync.version_of_tag("0.5.9"), "0.5.9")

    def test_version_sort_is_numeric_across_both_schemes(self):
        versions = ["26.1.2", "1.21.10", "0.6.0", "1.21.4", "26.3", "0.5.9"]
        self.assertEqual(sorted(versions, key=sync.version_sort_key),
                         ["0.5.9", "0.6.0", "1.21.4", "1.21.10", "26.1.2", "26.3"])

    def test_publish_order_is_oldest_version_first_dev_builds_by_time(self):
        tags = ["26.3-snapshot.20261201.235937", "0.5.9", "26.2-snapshot.20261009.074120",
                "0.5.9-snapshot.20241020.100000", "26.3-snapshot.20261115.120000", "0.5.10"]
        self.assertEqual(sync.publish_order(tags), [
            "0.5.9", "0.5.9-snapshot.20241020.100000", "0.5.10", "26.2-snapshot.20261009.074120",
            "26.3-snapshot.20261115.120000", "26.3-snapshot.20261201.235937",
        ])

    def test_newest_tags_prefers_full_release_then_newest_dev_build(self):
        releases = {
            "26.3-snapshot.20261101.000000": "old", "26.3-snapshot.20261201.235937": "new",
            "0.5.9-snapshot.20250106.131943": "dev", "0.5.9": "release",
        }
        self.assertEqual(sync.newest_tags(releases), {
            "26.3": ("26.3-snapshot.20261201.235937", "new"),
            "0.5.9": ("0.5.9", "release"),
        })


class JarInfoTest(unittest.TestCase):
    def test_new_style_build(self):
        info = sync.read_jar_info(make_jar(MOD_26_2, MANIFEST_26_2), "26.2")
        self.assertEqual(info, sync.JarInfo(("26.2",), "35", "2385f7b4bb9de1a698b4503254bd32f30fd7a87d"))

    def test_listed_minecraft_versions_are_sorted(self):
        mod = {**MOD_0_5_9_SNAPSHOT, "depends": {"minecraft": ["1.21.8", "1.21.7", "1.21.6"]}}
        self.assertEqual(sync.read_jar_info(make_jar(mod, None), "1.21.8").mc_versions, ("1.21.6", "1.21.7", "1.21.8"))

    def test_listed_minecraft_versions_and_build_number_from_version(self):
        info = sync.read_jar_info(make_jar(MOD_0_5_9_SNAPSHOT, MANIFEST_0_5_9), "0.5.9")
        self.assertEqual(info.mc_versions, ("1.21.2", "1.21.3"))
        self.assertEqual(info.build_number, "2227")

    def test_range_falls_back_to_compiled_version_and_empty_commit_is_none(self):
        info = sync.read_jar_info(make_jar(MOD_0_5_3_SNAPSHOT, MANIFEST_0_5_3), "0.5.3")
        self.assertEqual(info, sync.JarInfo(("1.19.4",), None, None))

    def test_no_manifest_falls_back_to_maven_version(self):
        info = sync.read_jar_info(make_jar(MOD_0_5_3_SNAPSHOT, None), "0.5.3")
        self.assertEqual(info.mc_versions, ("0.5.3",))


def build(maven_version, timestamp="20261009.074120"):
    stamp = timestamp if maven_version.endswith("-SNAPSHOT") else None
    version = maven_version.removesuffix("-SNAPSHOT")
    name = f"meteor-client-{version}.jar"
    return sync.Build(maven_version, [sync.LoaderJar("fabric", name, f"{sync.MAVEN_BASE}/x/{name}", stamp)])


class TitleTest(unittest.TestCase):
    def test_dev_build_with_number(self):
        title = sync.release_title(build("26.2-SNAPSHOT"), sync.JarInfo(("26.2",), "35", "abc"))
        self.assertEqual(title, "Meteor Client 26.2 build 35 (Minecraft 26.2)")

    def test_dev_build_without_number_uses_date(self):
        title = sync.release_title(build("0.5.3-SNAPSHOT", "20230722.145159"), sync.JarInfo(("1.19.4",), None, None))
        self.assertEqual(title, "Meteor Client 0.5.3 dev build 2023-07-22 (Minecraft 1.19.4)")

    def test_full_release(self):
        title = sync.release_title(build("0.5.9"), sync.JarInfo(("1.21.2", "1.21.3"), None, None))
        self.assertEqual(title, "Meteor Client 0.5.9 (Minecraft 1.21.2, 1.21.3)")


class ReleaseNotesTest(unittest.TestCase):
    REPO = "KiLABGaming/Meteor-Reflections"

    def notes(self, b, info, matched_by):
        verified = [sync.VerifiedJar(jar, Path(jar.file_name), f"{1:064x}", "sha512") for jar in b.jars]
        return sync.release_notes(b, info, verified, self.REPO, "abc1234def", matched_by), verified

    def test_notes_credit_link_source_license_and_checksum(self):
        notes, verified = self.notes(build("26.2-SNAPSHOT"), sync.JarInfo(("26.2",), "35", "abc1234def"), "recorded")
        for expected in (
            "Meteor Development",
            "development build",
            "https://github.com/KiLABGaming/Meteor-Reflections/tree/abc1234def",
            "https://github.com/MeteorDevelopment/meteor-client/commit/abc1234def",
            "recorded inside the jar",
            "GPL-3.0",
            "unofficial mirror",
            verified[0].sha256,
        ):
            self.assertIn(expected, notes)
        self.assertNotIn("—", notes)

    def test_release_notes_name_the_git_tag(self):
        release, _ = self.notes(build("0.5.9"), sync.JarInfo(("1.21.3",), None, None), "tag")
        self.assertIn("git tag `v0.5.9`", release)
        self.assertIn("full release", release)


class SourceCommitTest(unittest.TestCase):
    def test_recorded_commit_wins_then_tag(self):
        mirror = mock.Mock()
        mirror.exact_commit.return_value = "a" * 40
        mirror.tagged_commit.return_value = "b" * 40
        self.assertEqual(sync.source_commit(build("26.2-SNAPSHOT"), sync.JarInfo(("26.2",), "35", "a" * 40), mirror),
                         ("a" * 40, "recorded"))
        self.assertEqual(sync.source_commit(build("0.5.9"), sync.JarInfo(("1.21.3",), None, None), mirror),
                         ("b" * 40, "tag"))
        mirror.tagged_commit.assert_called_with("v0.5.9")

    def test_dev_build_without_recorded_commit_is_refused_not_guessed(self):
        with self.assertRaises(RuntimeError):
            sync.source_commit(build("0.5.3-SNAPSHOT"), sync.JarInfo(("1.19.4",), None, None), mock.Mock())

    def test_recorded_commit_missing_upstream_refuses(self):
        mirror = mock.Mock()
        mirror.exact_commit.return_value = None
        with self.assertRaises(RuntimeError):
            sync.source_commit(build("26.2-SNAPSHOT"), sync.JarInfo(("26.2",), "35", "a" * 40), mirror)


class VerifyTest(unittest.TestCase):
    JAR = sync.LoaderJar("fabric", "meteor-client-26.2.jar", "https://maven/meteor-client-26.2.jar", "20261009.074120")
    CONTENT = b"jar bytes"

    def run_verify(self, checksums):
        def fake_get(url):
            if url == self.JAR.url:
                return self.CONTENT
            algorithm = url.rsplit(".", 1)[1]
            if algorithm in checksums:
                return checksums[algorithm]
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(sync, "http_get", side_effect=fake_get):
            return sync.download_and_verify(self.JAR, Path(tmp))

    def test_matching_sha512_is_accepted(self):
        verified = self.run_verify({"sha512": hashlib.sha512(self.CONTENT).hexdigest().encode()})
        self.assertEqual(verified.verified_with, "sha512")
        self.assertEqual(verified.sha256, hashlib.sha256(self.CONTENT).hexdigest())

    def test_mismatch_is_refused(self):
        with self.assertRaises(RuntimeError):
            self.run_verify({"sha512": b"0" * 128})

    def test_missing_checksum_is_refused(self):
        with self.assertRaises(RuntimeError):
            self.run_verify({})

    def test_download_cut_off_is_a_build_error_not_a_crash(self):
        # Seen in CI: Meteor's Maven dropped the connection mid-jar. That build fails; the run carries on.
        def cut_off(url):
            raise http.client.IncompleteRead(b"partial", 1397984)

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(sync, "http_get", side_effect=cut_off):
            with self.assertRaises(sync.BUILD_ERRORS):
                sync.download_and_verify(self.JAR, Path(tmp))
        for error in (urllib.error.URLError("x"), TimeoutError(), RuntimeError("mismatch")):
            self.assertIsInstance(error, sync.BUILD_ERRORS)


class ExistingReleasesTest(unittest.TestCase):
    def test_drafts_are_reported_separately(self):
        # A run killed mid-upload leaves a draft release; it must be retried, not treated as released.
        lines = "\n".join(json.dumps(r) for r in (
            {"tag_name": "26.2-snapshot.20261009.074120", "name": "Meteor Client 26.2 build 35 (Minecraft 26.2)",
             "draft": False},
            {"tag_name": "26.3-snapshot.20261201.235937", "name": "", "draft": True},
        ))
        with mock.patch.object(sync, "run_gh", return_value=lines):
            published, drafts = sync.existing_releases("KiLABGaming/Meteor-Reflections")
        self.assertEqual(published, {"26.2-snapshot.20261009.074120": "Meteor Client 26.2 build 35 (Minecraft 26.2)"})
        self.assertEqual(drafts, {"26.3-snapshot.20261201.235937"})


if __name__ == "__main__":
    unittest.main()
