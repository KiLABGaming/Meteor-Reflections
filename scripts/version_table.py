"""The README's "Which version do I download?" table: one row per Meteor Client version, newest first.

Meteor versions are named after Minecraft ("26.3", "1.21.11") since 1.21.4; before that they were numbered
("0.5.9", for Minecraft 1.21.2 and 1.21.3). Each row names the Minecraft versions, the newest build mirrored
here and where to get it. A version meteorclient.com still offers links there first. The table lives between
two HTML-comment markers so it can be regenerated in place.
"""

from __future__ import annotations

import re

from official_releases import OfficialBuild

TABLE_START = "<!-- version-table:start -->"
TABLE_END = "<!-- version-table:end -->"

# Release titles, as sync_releases.release_title writes them:
#   "Meteor Client 26.3 build 46 (Minecraft 26.3)"
#   "Meteor Client 0.5.3 dev build 2023-07-22 (Minecraft 1.19.4)"
#   "Meteor Client 0.5.9 (Minecraft 1.21.2, 1.21.3)"
TITLE_PATTERN = re.compile(r"Meteor Client (?P<version>\S+)(?: (?P<build>.+?))? \(Minecraft (?P<mc>[^)]+)\)")


def version_sort_key(version: str) -> tuple[int, ...]:
    """Numeric sort key: "1.21.10" > "1.21.9", "26.1" > "1.21.11" > "0.6.0"."""
    return tuple(int(part) for part in re.findall(r"\d+", version))


def render_table(official: dict[str, OfficialBuild], newest: dict[str, tuple[str, str]], repo: str) -> str:
    """`newest` maps a Meteor version to the (tag, title) of its newest release here."""
    rows = ["| Minecraft | Meteor Client | Download |", "|---|---|---|"]
    for version in sorted(newest, key=version_sort_key, reverse=True):
        tag, title = newest[version]
        match = TITLE_PATTERN.fullmatch(title)
        mc = match["mc"] if match else version
        build = (match["build"] or "release") if match else tag
        here = f"[`{tag}`](https://github.com/{repo}/releases/tag/{tag})"
        if version in official:
            download = f"Official: [build {official[version].build_number}]({official[version].url}), or here: {here}"
        else:
            download = f"**Here:** {here}"
        rows.append(f"| {mc} | {version} {build} | {download} |")
    return "\n".join(rows)


def replace_table(readme: str, table: str) -> str:
    start, end = readme.find(TABLE_START), readme.find(TABLE_END)
    if start == -1 or end == -1 or end < start:
        raise ValueError("README is missing the version table markers")
    return f"{readme[:start + len(TABLE_START)]}\n{table}\n{readme[end:]}"
