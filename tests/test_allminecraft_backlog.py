import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import allminecraft_backlog as backlog  # noqa: E402

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)


def run(run_id, tag, ago_hours, conclusion="success", status="completed", code=None):
    title = f"Publish {tag} to AllMinecraft" if tag else "Publish to AllMinecraft"
    return backlog.PublishRun(run_id, title, status, conclusion, NOW - timedelta(hours=ago_hours), code)


class RunTitleTest(unittest.TestCase):
    def test_tag_comes_from_the_run_name(self):
        self.assertEqual(run(1, "0.5.2", 1).tag, "0.5.2")
        self.assertEqual(run(1, "26.3-snapshot.20261201.235937", 1).tag, "26.3-snapshot.20261201.235937")

    def test_runs_from_before_the_run_name_have_no_tag(self):
        self.assertIsNone(run(1, None, 1).tag)


class ErrorCodeTest(unittest.TestCase):
    def test_reads_the_code_the_action_prints(self):
        message = ("This archive contains run.exe. Remove it and try again. (meteor-client-0.5.2.jar) "
                   "(archive_rejected) — see https://allminecraft.net/docs/publish-from-github/#error-archive_rejected")
        self.assertEqual(backlog.error_code_of([message]), "archive_rejected")

    def test_undocumented_code_links_to_troubleshooting(self):
        message = "allminecraft answered 503. (internal) — see https://allminecraft.net/docs/publish-from-github/#troubleshooting"
        self.assertEqual(backlog.error_code_of(["Process completed with exit code 1.", message]), "internal")

    def test_no_allminecraft_error(self):
        self.assertIsNone(backlog.error_code_of(["Process completed with exit code 1."]))


class PlanTest(unittest.TestCase):
    def plan(self, tags, runs):
        return backlog.plan(tags, runs, NOW)

    def test_never_published_tags_go_in_the_order_given(self):
        result = self.plan(["0.5.2", "0.5.3", "26.3-snapshot.20261201.235937"], [])
        self.assertEqual(result.dispatch, ["0.5.2", "0.5.3", "26.3-snapshot.20261201.235937"])

    def test_published_running_and_queued_tags_are_left_alone(self):
        runs = [run(1, "0.5.2", 30), run(2, "0.5.3", 0.1, conclusion=None, status="in_progress"),
                run(3, "0.5.4", 0.1, conclusion=None, status="queued")]
        self.assertEqual(self.plan(["0.5.2", "0.5.3", "0.5.4", "0.5.5"], runs).dispatch, ["0.5.5"])

    def test_the_latest_run_of_a_tag_decides(self):
        runs = [run(1, "0.5.2", 30), run(2, "0.5.2", 26, conclusion="failure", code="rate_limited")]
        self.assertEqual(self.plan(["0.5.2"], runs).dispatch, ["0.5.2"])

    def test_temporary_failures_are_retried(self):
        for code in ("rate_limited", "unavailable", "github_unavailable", "internal", None):
            runs = [run(1, "0.5.2", 30, conclusion="failure", code=code)]
            self.assertEqual(self.plan(["0.5.2"], runs).dispatch, ["0.5.2"], code)

    def test_lasting_failures_are_reported_not_retried(self):
        runs = [run(1, "0.5.2", 30, conclusion="failure", code="archive_rejected")]
        result = self.plan(["0.5.2"], runs)
        self.assertEqual(result.dispatch, [])
        self.assertEqual(result.refused, {"0.5.2": "archive_rejected"})

    def test_an_existing_version_counts_as_published(self):
        runs = [run(1, "0.5.2", 30, conclusion="failure", code="version_exists")]
        result = self.plan(["0.5.2"], runs)
        self.assertEqual((result.dispatch, result.refused), ([], {}))

    def test_runs_from_before_the_run_name_never_settle_a_tag(self):
        runs = [run(1, None, 30, conclusion="failure", code="archive_rejected")]
        self.assertEqual(self.plan(["0.5.2"], runs).dispatch, ["0.5.2"])

    def test_dispatches_at_most_the_hourly_budget(self):
        tags = [f"0.5.{n}" for n in range(20)]
        self.assertEqual(len(self.plan(tags, []).dispatch), backlog.HOURLY_BUDGET)

    def test_every_run_of_the_past_hour_uses_the_hourly_budget(self):
        recent = [run(n, None, 0.5, conclusion="failure", code="rate_limited") for n in range(5)]
        tags = [f"0.5.{n}" for n in range(20)]
        self.assertEqual(len(self.plan(tags, recent).dispatch), backlog.HOURLY_BUDGET - 5)

    def test_runs_refused_by_the_rate_limit_spare_the_daily_budget(self):
        # AllMinecraft checks the hourly limit first, so a start it refuses never reaches the daily one.
        older = [run(n, None, 10, conclusion="failure", code="archive_rejected") for n in range(20)]
        limited = [run(100 + n, None, 10, conclusion="failure", code="rate_limited") for n in range(16)]
        tags = [f"0.5.{n}" for n in range(20)]
        self.assertEqual(len(self.plan(tags, older + limited).dispatch), backlog.DAILY_BUDGET - 20)

    def test_runs_older_than_a_day_use_no_budget(self):
        old = [run(n, None, 25, conclusion="failure", code="archive_rejected") for n in range(40)]
        tags = [f"0.5.{n}" for n in range(20)]
        self.assertEqual(len(self.plan(tags, old).dispatch), backlog.HOURLY_BUDGET)

    def test_no_budget_left_dispatches_nothing(self):
        busy = [run(n, None, 2) for n in range(backlog.DAILY_BUDGET)]
        result = self.plan(["0.5.2"], busy)
        self.assertEqual(result.dispatch, [])
        self.assertEqual(result.waiting, 1)


class FetchRunsTest(unittest.TestCase):
    def test_reads_error_codes_only_for_failed_runs_plan_needs(self):
        listed = [
            {"id": 1, "display_title": "Publish 0.5.2 to AllMinecraft", "status": "completed",
             "conclusion": "failure", "created_at": "2026-11-01T00:00:00Z"},  # superseded by run 2
            {"id": 2, "display_title": "Publish 0.5.2 to AllMinecraft", "status": "completed",
             "conclusion": "failure", "created_at": "2026-11-02T00:00:00Z"},  # a tag's latest
            {"id": 3, "display_title": "Publish to AllMinecraft", "status": "completed",
             "conclusion": "failure", "created_at": "2026-12-03T02:09:00Z"},  # in the past day
            {"id": 4, "display_title": "Publish 0.5.3 to AllMinecraft", "status": "completed",
             "conclusion": "success", "created_at": "2026-12-03T03:00:00Z"},
        ]
        asked = []

        def gh(*args):
            path = next(arg for arg in args if arg.startswith("repos/"))
            asked.append(path)
            if path.endswith("/runs?per_page=100"):
                return "\n".join(json.dumps(run) for run in listed)
            if path.endswith("/jobs"):
                return path.split("/")[-2] + "0"  # job id: run id + "0"
            code = {"20": "archive_rejected", "30": "rate_limited"}[path.split("/")[-2]]
            return f"Failed. ({code}) — see https://allminecraft.net/docs/publish-from-github/#error-{code}"

        runs = {run.id: run for run in backlog.fetch_runs("o/r", gh, NOW)}
        self.assertEqual({i: runs[i].error_code for i in runs}, {1: None, 2: "archive_rejected", 3: "rate_limited", 4: None})
        self.assertNotIn("repos/o/r/actions/runs/1/jobs", asked)
        self.assertEqual(runs[2].tag, "0.5.2")


if __name__ == "__main__":
    unittest.main()
