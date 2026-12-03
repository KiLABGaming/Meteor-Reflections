"""Publishing releases to AllMinecraft a few at a time, within its rate limits.

AllMinecraft lets a post start 10 publishes an hour and 30 a day, and counts refused ones too. Starting a run
for every release at once burns through that, so each sync dispatches only what the budget allows and picks
the rest up the next hour. What each tag needs comes from the latest run of allminecraft.yml for it (its
run-name, "Publish <tag> to AllMinecraft", names the tag):

  - none yet, or it failed for a passing reason (rate limit, outage)  -> dispatch it
  - published, or queued or running                                   -> leave it
  - refused for good (say archive_rejected)                           -> report it; rerun allminecraft.yml
                                                                         by hand for that tag once it's fixed

Runs from before the run-name existed are titled "Publish to AllMinecraft": they still count against the
budget, but say nothing about a tag.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

WORKFLOW = "allminecraft.yml"

# Under AllMinecraft's 10 an hour and 30 a day, leaving room for a release published by hand.
HOURLY_BUDGET = 8
DAILY_BUDGET = 25

# Failures that a later run can get past. Anything else is the file or the setup, and repeating it only
# uses up the budget. A run that failed before reaching AllMinecraft (no code) is retried too.
RETRYABLE_CODES = frozenset({
    None, "rate_limited", "unavailable", "github_unavailable", "internal",
    "session_not_found", "session_closed", "upload_incomplete", "hash_mismatch",
})
# The version is on AllMinecraft already: nothing left to do.
PUBLISHED_CODES = frozenset({"version_exists"})

RUN_TITLE = re.compile(r"^Publish (\S+) to AllMinecraft$")
# The Action's failure line ends "... (archive_rejected) — see https://allminecraft.net/docs/...".
ERROR_CODE = re.compile(r"\((\w+)\) — see https://allminecraft\.net/")


@dataclass(frozen=True)
class PublishRun:
    id: int
    title: str
    status: str  # queued, in_progress, completed, ...
    conclusion: str | None  # success, failure, cancelled, ...; None until completed
    created_at: datetime
    error_code: str | None = None  # read for failed runs only

    @property
    def tag(self) -> str | None:
        match = RUN_TITLE.match(self.title)
        return match.group(1) if match else None

    @property
    def failed(self) -> bool:
        return self.status == "completed" and self.conclusion != "success"


@dataclass
class Plan:
    dispatch: list[str] = field(default_factory=list)
    refused: dict[str, str] = field(default_factory=dict)  # tag -> error code of its last run
    waiting: int = 0  # tags that need a run but are over today's budget


def error_code_of(messages: list[str]) -> str | None:
    """The AllMinecraft error code in a failed run's annotations, if it got that far."""
    for message in messages:
        match = ERROR_CODE.search(message)
        if match:
            return match.group(1)
    return None


def budget(runs: list[PublishRun], now: datetime) -> int:
    """How many publishes may start now.

    Every start counts against the hourly limit, refused or not. AllMinecraft checks the hourly limit before
    the daily one, so a start refused as rate_limited never reaches the daily count.
    """
    past_hour = sum(1 for run in runs if run.created_at > now - timedelta(hours=1))
    past_day = sum(1 for run in runs
                   if run.created_at > now - timedelta(days=1) and run.error_code != "rate_limited")
    return max(0, min(HOURLY_BUDGET - past_hour, DAILY_BUDGET - past_day))


def plan(tags: list[str], runs: list[PublishRun], now: datetime) -> Plan:
    """Which of `tags` (in the order to publish them) to dispatch now, given every run of the workflow."""
    latest: dict[str, PublishRun] = {}
    for run in sorted(runs, key=lambda r: (r.created_at, r.id)):
        if run.tag:
            latest[run.tag] = run

    result = Plan()
    needed: list[str] = []
    for tag in tags:
        run = latest.get(tag)
        if run is None:
            needed.append(tag)
        elif not run.failed or run.error_code in PUBLISHED_CODES:
            continue
        elif run.error_code in RETRYABLE_CODES:
            needed.append(tag)
        else:
            result.refused[tag] = run.error_code or ""

    allowed = budget(runs, now)
    result.dispatch = needed[:allowed]
    result.waiting = len(needed) - len(result.dispatch)
    return result


# ------------------------------------------------------------------ GitHub


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def fetch_runs(repo: str, gh: Callable[..., str], now: datetime) -> list[PublishRun]:
    """Every run of the workflow, with the error code of each failed run that `plan` reads: a tag's latest
    run, and any run of the past day (for the daily budget)."""
    output = gh("api", "--paginate", f"repos/{repo}/actions/workflows/{WORKFLOW}/runs?per_page=100",
                "--jq", ".workflow_runs[] | {id, display_title, status, conclusion, created_at}")
    runs = [PublishRun(r["id"], r["display_title"], r["status"], r["conclusion"], parse_time(r["created_at"]))
            for r in (json.loads(line) for line in output.splitlines() if line.strip())]

    latest_ids = {max((r for r in runs if r.tag == tag), key=lambda r: (r.created_at, r.id)).id
                  for tag in {r.tag for r in runs if r.tag}}
    day_ago = now - timedelta(days=1)
    return [
        PublishRun(r.id, r.title, r.status, r.conclusion, r.created_at, read_error_code(repo, r.id, gh))
        if r.failed and (r.id in latest_ids or r.created_at > day_ago) else r
        for r in runs
    ]


def read_error_code(repo: str, run_id: int, gh: Callable[..., str]) -> str | None:
    jobs = gh("api", f"repos/{repo}/actions/runs/{run_id}/jobs", "--jq", ".jobs[].id").split()
    messages: list[str] = []
    for job in jobs:
        messages += gh("api", f"repos/{repo}/check-runs/{job}/annotations", "--jq", ".[].message").splitlines()
    return error_code_of(messages)


def dispatch(repo: str, tag: str, gh: Callable[..., str]) -> None:
    gh("workflow", "run", WORKFLOW, "--repo", repo, "--ref", "main", "-f", f"tag={tag}")
