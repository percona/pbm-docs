"""Regression tests for the Claude review-to-edit boundary."""

import importlib.util
import os
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import worker


SCRIPT = Path(__file__).resolve().parents[2] / '.github/scripts/claude_editorial_review.py'
SPEC = importlib.util.spec_from_file_location('claude_editorial_review', SCRIPT)
review = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(review)


class EditorialWordingTests(TestCase):
    def test_candidate_leaves_code_markup_and_unchanged_prose_alone(self):
        fence = chr(96) * 3
        text = (
            "In order to continue, check replication progress.\n\n"
            f"{fence}text\n\nPrior to running, check the status.\n\n{fence}\n\n"
            "Prior to starting, review the [requirements](requirements.md).\n\n"
            "Prior to upgrading, review the requirements.\n"
        )
        self.assertEqual(list(worker.editorial_wording(text, {1, 5, 9})), [
            (1, 'In order to continue, check replication progress.', 'To continue, check replication progress.')
        ])

    def test_only_added_lines_can_be_candidates(self):
        self.assertEqual(list(review.added_lines("@@ -8,2 +8,3 @@\n existing\n-old\n+new\n+another")), [9, 10])

    def test_source_fixes_require_known_ids_and_exact_source_lines(self):
        choices = [{'id': 1, 'file': 'docs/test.md', 'line': 1, 'old': 'Old', 'new': 'New'}]
        originals = {'docs/test.md': 'Old\nAnother line.\n'}
        self.assertEqual(review.select_wording([1], choices, originals)[0],
                         {'docs/test.md': 'New\nAnother line.\n'})
        for ids in ([2], [True], ['1'], [1, 2]):
            self.assertEqual(review.select_wording(ids, choices, originals), ({}, []))
        with self.assertRaises(RuntimeError):
            review.select_wording([1], choices, {'docs/test.md': 'Changed\n'})

    def test_application_requires_worker_head_source_and_standalone_draft(self):
        head = '1' * 40
        base = '2' * 40
        pr = {'head': {'sha': head, 'ref': 'automation/pbm-394-1234567890-1234567890',
                       'repo': {'full_name': 'percona/pbm-docs'}},
              'base': {'sha': base}, 'user': {'login': 'pbm-docs[bot]'}}
        files = [{'filename': 'docs/usage.md', 'status': 'modified'}]
        with patch.dict(os.environ, {'EDITORIAL_WRITE_TOKEN': 'mock', 'EDITORIAL_APP_SLUG': 'pbm-docs',
                                      'EDITORIAL_EXPECTED_HEAD': head, 'GITHUB_REPOSITORY': 'percona/pbm-docs'}):
            with patch.object(review, 'github', return_value={'parents': [{'sha': base}]}):
                self.assertTrue(review.can_apply_wording(pr, files))
                self.assertFalse(review.can_apply_wording(pr, [{'filename': 'requirements.txt', 'status': 'modified'}]))
                self.assertFalse(review.can_apply_wording(pr, [{'filename': 'docs/../README.md', 'status': 'modified'}]))
                self.assertFalse(review.can_apply_wording({**pr, 'head': {**pr['head'], 'sha': '3' * 40}}, files))
            with patch.object(review, 'github', return_value={'parents': [{'sha': base}, {'sha': head}]}):
                self.assertFalse(review.can_apply_wording(pr, files))

    def test_commit_uses_an_atomic_expected_head(self):
        pr = {'head': {'sha': '1' * 40, 'ref': 'automation/pbm-394-1234567890-1234567890'}}
        with patch.dict(os.environ, {'GITHUB_GRAPHQL_URL': 'https://api.github.com/graphql',
                                      'EDITORIAL_WRITE_TOKEN': 'mock', 'GITHUB_REPOSITORY': 'percona/pbm-docs'}):
            with patch.object(review, 'request_json', return_value={
                'data': {'createCommitOnBranch': {'commit': {'oid': '2' * 40}}}
            }) as request:
                self.assertEqual(review.commit_wording(pr, {'docs/test.md': 'Text\n'}), '2' * 40)
                self.assertEqual(request.call_args.kwargs['payload']['variables']['input']['expectedHeadOid'],
                                 pr['head']['sha'])
