import unittest

from quality import EDITORIAL_CHECKS, quality_score
from worker import quality_requirements, quality_source_revisions


def record(technical, failures=0, critical=False, number=1):
    return {'ticket': f'PBM-{number}', 'draft_sha': f'{number:040x}',
            'technical': technical, 'critical_failure': critical,
            'editorial': {key: index >= failures for index, key in enumerate(EDITORIAL_CHECKS)}}


class FirstDraftQuality(unittest.TestCase):
    def test_targets_use_exact_thresholds_and_count_unknowns(self):
        result = quality_score([
            record(['pass'] * 19 + ['unknown'], failures=1),
            record(['pass'] * 18 + ['unknown'], failures=1, number=2),
            record(['pass'] * 20, failures=2, number=3),
            record(['pass'] * 20, critical=True, number=4),
        ])
        self.assertEqual([d['result'] for d in result['drafts']],
                         ['pass', 'below_target', 'below_target', 'below_target'])
        self.assertEqual(result['drafts'][0]['technical_percent'], 95)
        self.assertEqual(result['drafts'][0]['editorial_percent'], 80)
        self.assertEqual(result['meets_both_targets'], 1)

    def test_pilot_keeps_pending_and_uses_first_twenty_tickets(self):
        records = [record(None, number=n) for n in range(1, 21)] + [record(['pass'], number=21)]
        self.assertEqual(quality_score(records)['pending'], 20)
        self.assertEqual(quality_score(records)['meets_both_targets'], 0)
        with self.assertRaisesRegex(ValueError, 'each PBM ticket once'):
            quality_score([records[0], records[0]])

    def test_absent_technical_items_do_not_award_full_credit(self):
        self.assertEqual(quality_score([record([])])['drafts'][0]['result'], 'pending')

    def test_source_revisions_use_commit_pins_and_omit_unverified_refs(self):
        merged_sha, head_sha = 'a' * 40, 'b' * 40
        evidence = {
            'implementation_prs': [
                {'repo': 'percona/project', 'pr': {'merged': True, 'merge_commit_sha': merged_sha}},
                {'repo': 'percona/project', 'pr': {'head': {'sha': head_sha}}},
                {'repo': 'percona/project', 'pr': {'head': {'sha': 'main'}}},
            ],
        }
        self.assertEqual(quality_source_revisions(evidence, []),
                         [f'https://github.com/percona/project/commit/{sha}' for sha in (merged_sha, head_sha)])

    def test_review_does_not_drop_earlier_coverage_requirements(self):
        old = {'claim': 'Document recovery.', 'source': 'jira', 'locator': 'Acceptance criteria'}
        new = {**old, 'claim': 'Document the default.'}
        self.assertEqual(quality_requirements({'requirements': [old]}, {'requirements': [old, new]}),
                         [old, new])


class RenderedLinks(unittest.TestCase):
    def test_only_new_broken_internal_links_and_anchors_are_blocked(self):
        from pathlib import Path
        import tempfile

        from quality import broken_rendered_links
        from worker import Blocked, validate_rendered_links

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            before, after = root / 'before', root / 'after'
            for site in (before, after):
                (site / 'usage').mkdir(parents=True)
                (site / 'usage/index.html').write_text('<h1 id="start">Start</h1>')
                (site / 'index.html').write_text(
                    '<a href="usage/#start">valid</a><a href="missing.html">old defect</a>'
                    '<a href="https://example.invalid/no-fetch">external</a>')
            self.assertEqual(broken_rendered_links(before), {('index.html', 'missing.html', '')})
            validate_rendered_links(before, after)
            (after / 'usage/index.html').write_text('<h1 id="renamed">Start</h1>')
            with self.assertRaisesRegex(Blocked, '1 new broken relative links or anchors'):
                validate_rendered_links(before, after)
