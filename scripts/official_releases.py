"""Which Minecraft versions Meteor Client's own site offers a download for (meteorclient.com).

meteorclient.com offers the newest dev build of each Minecraft version it still supports: the newest one on
its home page, the rest on its archive page. Its stats API lists them as {"builds": {"26.3": 46, ...}}:
Minecraft version -> build number. That is the official channel the README table sends players to for the
newest build of those versions. Older builds, and versions the site no longer lists, are only here.
"""

from __future__ import annotations

import json
import urllib.request
from dataclasses import dataclass

STATS_URL = "https://meteorclient.com/api/stats"
ARCHIVE_URL = "https://meteorclient.com/archive"
USER_AGENT = "meteor-reflections"
HTTP_TIMEOUT_SECONDS = 60


@dataclass(frozen=True)
class OfficialBuild:
    mc_version: str
    build_number: int
    url: str


def parse_official_builds(stats_json: bytes) -> dict[str, OfficialBuild]:
    """Minecraft version -> the build meteorclient.com offers for it."""
    builds = json.loads(stats_json).get("builds") or {}
    return {
        mc_version: OfficialBuild(mc_version, int(number), ARCHIVE_URL)
        for mc_version, number in builds.items()
        if str(number).isdigit()
    }


def fetch_official_builds() -> dict[str, OfficialBuild]:
    request = urllib.request.Request(STATS_URL, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
        return parse_official_builds(response.read())
