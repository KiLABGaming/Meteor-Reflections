import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from official_releases import ARCHIVE_URL, OfficialBuild  # noqa: E402
import version_table  # noqa: E402

REPO = "KiLABGaming/Meteor-Reflections"
NEWEST = {
    "26.3": ("26.3-snapshot.20261201.235937", "Meteor Client 26.3 build 46 (Minecraft 26.3)"),
    "0.5.9": ("0.5.9", "Meteor Client 0.5.9 (Minecraft 1.21.2, 1.21.3)"),
    "1.21.11": ("1.21.11-snapshot.20260810.140237", "Meteor Client 1.21.11 build 86 (Minecraft 1.21.11)"),
}


class RenderTableTest(unittest.TestCase):
    def rows(self, official):
        table = version_table.render_table(official, NEWEST, REPO)
        return [line for line in table.splitlines() if line.startswith("| ") and "Minecraft |" not in line]

    def test_rows_newest_first_with_right_links(self):
        rows = self.rows({"26.3": OfficialBuild("26.3", 46, ARCHIVE_URL)})
        self.assertEqual([row.split("|")[1].strip() for row in rows], ["26.3", "1.21.11", "1.21.2, 1.21.3"])
        self.assertIn("26.3 build 46", rows[0])
        self.assertIn(f"Official: [build 46]({ARCHIVE_URL})", rows[0])
        self.assertIn(f"{REPO}/releases/tag/26.3-snapshot.20261201.235937", rows[0])
        self.assertIn("**Here:**", rows[1])
        self.assertIn("0.5.9 release", rows[2])
        self.assertIn(f"{REPO}/releases/tag/0.5.9", rows[2])

    def test_only_versions_the_site_offers_link_there(self):
        for row in self.rows({}):
            self.assertNotIn("Official", row)


class ReplaceTableTest(unittest.TestCase):
    README = f"intro\n{version_table.TABLE_START}\nold table\n{version_table.TABLE_END}\noutro\n"

    def test_replaces_only_between_markers(self):
        result = version_table.replace_table(self.README, "NEW")
        self.assertEqual(result, f"intro\n{version_table.TABLE_START}\nNEW\n{version_table.TABLE_END}\noutro\n")

    def test_missing_marker_raises(self):
        with self.assertRaises(ValueError):
            version_table.replace_table(f"intro\n{version_table.TABLE_START}\nold\n", "NEW")

    def test_markers_out_of_order_raise(self):
        with self.assertRaises(ValueError):
            version_table.replace_table(f"{version_table.TABLE_END}\nold\n{version_table.TABLE_START}\n", "NEW")


if __name__ == "__main__":
    unittest.main()
