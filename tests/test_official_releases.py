import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import official_releases as official  # noqa: E402

# Trimmed from https://meteorclient.com/api/stats (2026-12-03).
STATS_JSON = b"""{"port":3001,"debug":false,"baritone_mc_version":"26.3","date":"03-12-2026","downloads":14562785,
"onlinePlayers":6871,"builds":{"1.21.10":57,"1.21.11":86,"1.21.4":42,"26.1.2":42,"26.2":35,"26.3":46},
"version":"0.0.0"}"""


class ParseOfficialBuildsTest(unittest.TestCase):
    def test_each_minecraft_version_maps_to_its_build(self):
        builds = official.parse_official_builds(STATS_JSON)
        self.assertEqual(set(builds), {"1.21.10", "1.21.11", "1.21.4", "26.1.2", "26.2", "26.3"})
        self.assertEqual(builds["26.3"], official.OfficialBuild("26.3", 46, official.ARCHIVE_URL))

    def test_missing_or_odd_builds_are_ignored(self):
        self.assertEqual(official.parse_official_builds(b'{"downloads": 1}'), {})
        self.assertEqual(set(official.parse_official_builds(b'{"builds": {"26.3": 46, "x": "n/a"}}')), {"26.3"})


if __name__ == "__main__":
    unittest.main()
