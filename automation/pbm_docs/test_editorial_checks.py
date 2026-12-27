"""Regression tests for the editorial review's pull-request check gate."""

import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location(
    "claude_editorial_review",
    Path(__file__).resolve().parents[2] / ".github/scripts/claude_editorial_review.py",
)
editorial = importlib.util.module_from_spec(spec)
spec.loader.exec_module(editorial)


class EditorialChecks(unittest.TestCase):
    def setUp(self):
        self.pr = {
            "state": "open", "draft": True, "head": {"sha": "head"},
            "base": {"sha": "base"}, "mergeable": True, "merge_commit_sha": "merge",
        }
        self.clock = 0
        self.checks = {"head": [], "merge": []}
        self.statuses = {
            "head": {"total_count": 0, "state": "pending"},
            "merge": {"total_count": 0, "state": "pending"},
        }

    def github(self, path):
        if path == "pulls/1":
            return self.pr.copy()
        return self.statuses[path.split("/")[1]]

    def sleep(self, seconds):
        self.clock += seconds

    def wait(self):
        with patch.object(editorial, "github", side_effect=self.github), \
             patch.object(editorial, "check_run_conclusions", side_effect=lambda sha: self.checks[sha]), \
             patch.object(editorial.time, "monotonic", side_effect=lambda: self.clock), \
             patch.object(editorial.time, "sleep", side_effect=self.sleep):
            return editorial.wait_for_pr_checks("1", self.pr.copy())

    def test_failed_merge_check_blocks_review(self):
        self.checks["merge"] = ["failure"]
        with self.assertRaisesRegex(RuntimeError, "PR check did not pass"):
            self.wait()

    def test_failed_head_check_blocks_review(self):
        self.checks["head"] = ["failure"]
        with self.assertRaisesRegex(RuntimeError, "PR check did not pass"):
            self.wait()

    def test_failed_merge_status_blocks_review(self):
        self.statuses["merge"] = {"total_count": 1, "state": "failure"}
        with self.assertRaisesRegex(RuntimeError, "commit status did not pass"):
            self.wait()

    def test_pending_merge_check_times_out(self):
        self.checks["merge"] = [None]
        with self.assertRaisesRegex(RuntimeError, "still pending"):
            self.wait()

    def test_pending_merge_status_times_out(self):
        self.statuses["merge"] = {"total_count": 1, "state": "pending"}
        with self.assertRaisesRegex(RuntimeError, "still pending"):
            self.wait()

    def test_unavailable_merge_does_not_use_empty_check_fallback(self):
        self.pr["mergeable"] = None
        self.pr["merge_commit_sha"] = None
        with self.assertRaisesRegex(RuntimeError, "still pending"):
            self.wait()

    def test_both_commits_pass_after_registration_window(self):
        self.checks["head"] = ["success"]
        self.checks["merge"] = ["success"]
        self.assertEqual(self.wait(), "merge")
        self.assertGreaterEqual(self.clock, editorial.CHECKS_GRACE_SECONDS)

    def test_no_checks_on_either_commit_still_passes_after_grace(self):
        self.assertEqual(self.wait(), "merge")
        self.assertGreaterEqual(self.clock, editorial.CHECKS_GRACE_SECONDS)

    def test_changed_merge_restarts_registration_window(self):
        self.checks["new-merge"] = []
        self.statuses["new-merge"] = {"total_count": 0, "state": "pending"}
        sleep = self.sleep

        def change_merge(seconds):
            sleep(seconds)
            if self.clock == editorial.CHECKS_GRACE_SECONDS:
                self.pr["merge_commit_sha"] = "new-merge"

        with patch.object(self, "sleep", side_effect=change_merge):
            self.assertEqual(self.wait(), "new-merge")
        self.assertEqual(self.clock, editorial.CHECKS_GRACE_SECONDS * 2)

    def test_changed_draft_stops_waiting(self):
        original = self.pr.copy()
        self.pr["head"] = {"sha": "new-head"}
        with patch.object(editorial, "github", side_effect=self.github):
            with self.assertRaisesRegex(RuntimeError, "draft changed"):
                editorial.wait_for_pr_checks("1", original)

    def test_changed_merge_after_review_does_not_publish(self):
        pr = {**self.pr, "changed_files": 1}
        changed = {**pr, "merge_commit_sha": "new-merge"}
        files = [{"filename": "doc.md", "status": "modified", "changes": 1,
                  "patch": "+text", "additions": 1, "deletions": 0}]
        with patch.object(editorial, "github", side_effect=[pr, pr, changed]), \
             patch.object(editorial, "wait_for_pr_checks", return_value="merge"), \
             patch.object(editorial, "github_pages", return_value=files), \
             patch.object(editorial, "editorial_feedback", return_value="feedback"), \
             patch.object(editorial, "publish_comment") as publish:
            with self.assertRaisesRegex(RuntimeError, "draft changed"):
                editorial.review("1")
        publish.assert_not_called()


if __name__ == "__main__":
    unittest.main()
