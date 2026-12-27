import copy
from contextlib import contextmanager
from io import BytesIO
import json
import os
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

import worker as w


PILOT_CONFIG = {
    'PBM_PILOT_BOARD_ID': '99971',
    'PBM_BOARD_FILTER_ID': '99972',
    'PBM_PILOT_STATUSES': '{"10045":"In QA","10043":"In Doc"}',
    'PBM_NEEDS_DOC_FIELD_ID': 'customfield_99973',
    'PBM_NEEDS_DOC_YES_OPTION_ID': '99974',
    'PBM_PILOT_ISSUES': 'PBM-436',
    'PBM_RELEASE_BRANCHES': '{"1.2.0":"1.2.0"}',
}


def setUpModule():
    config = patch.dict(os.environ, PILOT_CONFIG)
    config.start()
    unittest.addModuleCleanup(config.stop)


@contextmanager
def mock_pr_lookup(prs, live=None, *, files=()):
    for number, pr in enumerate(prs, 1):
        pr.setdefault('number', number)
        pr['base'].setdefault('repo', {'full_name': w.REPO})
    responses = live if live is not None else {f"pulls/{pr['number']}": pr for pr in prs}
    with patch.object(w, 'gh_pages', side_effect=lambda path: files if path.endswith('/files') else prs), \
            patch.object(w, 'gh', side_effect=responses.__getitem__) as lookup:
        yield lookup


class ApiReadRetries(unittest.TestCase):
    url = 'https://api.github.com/repos/percona/pbm-docs'

    def http_error(self, code, headers=None):
        return HTTPError(self.url, code, 'error', headers or {}, BytesIO())

    def test_transient_reads_retry_once(self):
        for failure, delay in ((self.http_error(503), 1),
                               (self.http_error(429, {'Retry-After': '3'}), 3),
                               (URLError(TimeoutError()), 1)):
            with self.subTest(error=failure), patch.object(w, 'build_opener') as opener, \
                    patch.object(w.time, 'sleep') as sleep:
                request = opener.return_value.open
                request.side_effect = [failure, BytesIO(b'{"done": true}')]

                self.assertEqual(w.api(self.url, ''), {'done': True})
                self.assertEqual(request.call_count, 2)
                sleep.assert_called_once_with(delay)

    def test_read_retry_stops_after_second_failure(self):
        with patch.object(w, 'build_opener') as opener, patch.object(w.time, 'sleep') as sleep:
            request = opener.return_value.open
            request.side_effect = [self.http_error(503), self.http_error(502)]

            with self.assertRaises(w.ApiError) as error:
                w.api(self.url, '')

            self.assertEqual(error.exception.status, 502)
            self.assertEqual(request.call_count, 2)
            sleep.assert_called_once_with(1)

    def test_writes_permanent_errors_and_explicit_timeouts_are_not_retried(self):
        for status, headers, kwargs in ((503, {}, {'method': 'POST'}),
                                        (503, {}, {'method': 'PATCH'}),
                                        (503, {}, {'method': 'DELETE'}),
                                        (403, {}, {}),
                                        (429, {'Retry-After': '120'}, {}),
                                        (503, {}, {'timeout': 2})):
            with self.subTest(status=status, headers=headers, kwargs=kwargs), \
                    patch.object(w, 'build_opener') as opener, patch.object(w.time, 'sleep') as sleep:
                request = opener.return_value.open
                request.side_effect = self.http_error(status, headers)

                with self.assertRaises(w.ApiError) as error:
                    w.api(self.url, '', **kwargs)

                self.assertEqual(error.exception.status, status)
                request.assert_called_once()
                sleep.assert_not_called()

    def test_only_jira_search_posts_are_treated_as_reads(self):
        with patch.dict(os.environ, {'JIRA_EMAIL': 'jira@example.com', 'JIRA_API_TOKEN': 'test'}), \
                patch.object(w, 'build_opener') as opener, patch.object(w.time, 'sleep') as sleep:
            request = opener.return_value.open
            request.side_effect = [self.http_error(503), BytesIO(b'{"issues": []}'), self.http_error(503)]

            self.assertEqual(w.jira('/rest/api/3/search/jql', 'POST', {'jql': 'test'}), {'issues': []})
            with self.assertRaises(w.ApiError):
                w.jira('/rest/api/3/issue/PBM-1/remotelink', 'POST', {})

            self.assertEqual(request.call_count, 3)
            sleep.assert_called_once_with(1)


class ClarificationPriority(unittest.TestCase):
    def test_release_conflict_and_all_relevant_questions_survive(self):
        pr_url = 'https://github.com/percona/product/pull/42'
        evidence = {
            'release': '1.2.0',
            'implementation_prs': [{'pr': {'number': 42, 'html_url': pr_url,
                                            'base': {'ref': '1.1.0'}},
                                    'research_findings': [{'claim': 'behavior'}]}],
            'development_pr_gap': [f'Inventory gap {i}?' for i in range(5)],
        }
        release_question = w.source_release_questions(
            evidence, {'claims': [{'source': pr_url}]})[0]
        for existing_release in (True, False):
            with self.subTest(existing_release=existing_release):
                proposal = {'clarifications': ([release_question] if existing_release else [])
                            + [w.COVERAGE_REVIEW_QUESTION, w.BUDGET_REVIEW_QUESTION, 'Other question?'],
                            'claims': [{'source': pr_url}]}

                w.merge_development_clarifications(proposal, evidence)

                self.assertEqual(len(proposal['clarifications']), 9)
                self.assertIn(release_question, proposal['clarifications'])
                self.assertIn(w.COVERAGE_REVIEW_QUESTION, proposal['clarifications'])
                self.assertIn(w.BUDGET_REVIEW_QUESTION, proposal['clarifications'])
                for gap in evidence['development_pr_gap']:
                    self.assertTrue(any(gap in question for question in proposal['clarifications']))
                w.add_source_change_question(proposal)
                self.assertIn(release_question, proposal['clarifications'])
                self.assertEqual(len(proposal['clarifications']), 10)

    def test_fitting_inventory_gaps_remain_separate(self):
        proposal = {'clarifications': ['Existing question?']}
        evidence = {'development_pr_gap': ['First gap?', 'Second gap?']}
        w.merge_development_clarifications(proposal, evidence)
        self.assertEqual(proposal['clarifications'], ['First gap?', 'Second gap?', 'Existing question?'])

    def test_single_or_missing_inventory_gap(self):
        proposal = {'clarifications': ['Existing question?']}
        w.merge_development_clarifications(proposal, {'development_pr_gap': 'Single gap?'})
        self.assertEqual(proposal['clarifications'], ['Single gap?', 'Existing question?'])
        w.merge_development_clarifications(proposal, {})
        self.assertEqual(proposal['clarifications'], ['Single gap?', 'Existing question?'])


class ShellExampleValidation(unittest.TestCase):
    def test_rejects_unquoted_uri_placeholder_in_changed_mkdocs_fence(self):
        path = 'docs/start.md'
        contents = '    ```{.bash data-prompt="$"}\n    $ export PBM_MONGODB_URI=<source-mongodb-uri>\n    ```\n'
        with self.assertRaisesRegex(w.Blocked, r'docs/start\.md:1'):
            w.validate_examples({path: ''}, {path: contents})
        w.validate_examples({path: ''}, {
            path: contents.replace('<source-mongodb-uri>', "'<source-mongodb-uri>'")})

    def test_pbm_uri_with_shell_metacharacters_needs_quotes(self):
        path = 'docs/install/start-pbm.md'
        uri = 'mongodb://localhost/?replicaSet=rs0&tls=true'
        unquoted = f'```bash\n$ export PBM_MONGODB_URI={uri}\n```'
        quoted = unquoted.replace(uri, f"'{uri}'")
        with self.assertRaisesRegex(w.Blocked, 'Quote literal PBM_MONGODB_URI'):
            w.validate_examples({path: ''}, {path: unquoted})
        w.validate_examples({path: ''}, {path: quoted})
        w.validate_examples({path: unquoted}, {path: unquoted + '\nUnrelated edit.'})

    def test_unchanged_examples_are_baseline_and_commands_are_never_executed(self):
        path = 'docs/start.md'
        baseline = "```bash\nexport URI=<uri>\n```\n"
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / 'executed'
            untrusted = f"~~~sh\ntouch '{marker}'\n~~~\n"
            w.validate_examples({path: baseline}, {path: baseline + untrusted})
            self.assertFalse(marker.exists())

    def test_invalid_changed_json_is_rejected(self):
        path = 'docs/reference/configuration-options.md'
        valid = '```json\n{"enabled": true}\n```\n'
        w.validate_examples({path: ''}, {path: valid})
        with self.assertRaisesRegex(w.Blocked, r'JSON syntax check failed.*docs/reference/configuration-options\.md:1'):
            w.validate_examples({path: valid}, {path: valid.replace('true', 'TRUE')})

    def test_non_shell_fence_does_not_open_a_nested_shell_example(self):
        markdown = "````text\n```bash\nexport URI=<uri>\n```\n````\n"
        self.assertEqual(list(w.fenced_examples(markdown)), [])


def event():
    return {'schema_version': 1, 'event_id': 'pbm-12345-1795608000000-10045',
            'event_type': 'jira.issue.status_changed', 'site_url': w.SITE, 'board_id': 99971,
            'issue_key': 'PBM-436', 'occurred_at_ms': '1795608000000',
            'transition': {'from_id': '10001', 'to_id': '10045', 'from_name': 'In Progress', 'to_name': 'In QA'}}


class Guards(unittest.TestCase):
    def verification_fixture(self, event):
        issue = {'key': 'PBM-436', 'id': '12345', 'fields': {
            'summary': 'TEST PBM-398: Validate doc automation after PR #120',
            'customfield_99973': {'id': '99974', 'value': 'Yes'}, 'labels': [w.PILOT_LABEL], 'status': {'id': '10045'},
            'fixVersions': [{'name': '1.2.0'}], 'issuetype': {'name': 'Task', 'subtask': False}}}
        from datetime import datetime, timezone
        created = datetime.fromtimestamp(int(event['occurred_at_ms']) / 1000, timezone.utc).isoformat()
        history = {'id': '42', 'created': created, 'items': [{'field': 'status',
            'from': '10001', 'to': '10045', 'fromString': 'In Progress', 'toString': 'In QA'}]}
        return issue, history

    def verify_fixture(self, issue, history, event=None, filter_id=99972):
        with patch.dict(os.environ, {'PBM_BOARD_FILTER_ID': '99972'}), \
                patch.object(w, 'jira', side_effect=[{'filter': {'id': filter_id}}, {'issues': [issue]}]), \
                patch.object(w, 'gh', return_value={'commit': {'sha': 'base'}}), \
                patch.object(w, 'paged_jira', return_value=[history]):
            return w.verify(event or globals()['event']())

    def test_authoritative_jira_verification(self):
        e = event()
        issue, history = self.verification_fixture(e)
        verified = self.verify_fixture(issue, history)
        self.assertEqual((verified['base'], verified['history_id']), ('1.2.0', '42'))
        self.assertNotIn('[Doc]', verified['issue']['fields']['summary'])

    def test_fix_version_maps_to_approved_release_branch(self):
        issue, history = self.verification_fixture(event())
        issue['fields']['fixVersions'] = [{'name': '2.18.0'}]
        with patch.dict(os.environ, {'PBM_RELEASE_BRANCHES': '{"2.18.0":"Release_Branch_2.18.0"}'}), \
                patch.object(w, 'jira', side_effect=[{'filter': {'id': 99972}}, {'issues': [issue]}]), \
                patch.object(w, 'gh', return_value={'commit': {'sha': 'selected-sha'}}) as github, \
                patch.object(w, 'paged_jira', return_value=[history]):
            info = w.verify(event())
        self.assertEqual((info['release'], info['base'], info['sha']),
                         ('2.18.0', 'Release_Branch_2.18.0', 'selected-sha'))
        github.assert_called_once_with('branches/Release_Branch_2.18.0')

    def test_label_allowlist_and_yes_option_are_verified(self):
        event_data = event()
        issue, history = self.verification_fixture(event_data)
        with patch.dict(os.environ, {'PBM_PILOT_ISSUES': 'PBM-999'}):
            with self.assertRaisesRegex(w.Blocked, 'allowlist'):
                self.verify_fixture(issue, history)
        issue['fields']['labels'] = []
        with self.assertRaisesRegex(w.Blocked, 'pilot label'):
            self.verify_fixture(issue, history)
        issue['fields']['labels'] = [w.PILOT_LABEL]
        issue['fields']['customfield_99973']['id'] = '99975'
        with self.assertRaisesRegex(w.Blocked, 'Needs Doc'):
            self.verify_fixture(issue, history)

    def test_invalid_fix_version_blocks_without_branch_lookup(self):
        for versions in [None, [], [{'name': '1.2.0'}, {'name': '1.3.0'}],
                         [None], [{}], [{'name': None}], [{'name': ''}],
                         [{'name': '../main'}], [{'name': ' 1.2.0 '}]]:
            with self.subTest(versions=versions), patch.object(w, 'gh') as github:
                with self.assertRaises(w.Blocked):
                    w.fix_version_branch(versions)
                github.assert_not_called()

    def test_missing_fix_version_branch_has_no_fallback_or_creation(self):
        with patch.object(w, 'gh', side_effect=w.ApiError(404)) as github:
            with self.assertRaisesRegex(w.Blocked, 'no branch is created'):
                w.fix_version_branch([{'name': '1.2.0'}])
            github.assert_called_once_with('branches/1.2.0')

    def test_changed_fix_version_blocks_publication(self):
        info = {'release': '1.2.0', 'base': '1.2.0', 'sha': 'same'}
        with patch.object(w, 'verify', return_value={**info, 'release': '1.3.0', 'base': '1.3.0'}), \
                patch.object(w, 'gh') as github:
            with self.assertRaises(w.Blocked):
                w.publish(info, {}, {}, None, event(), [])
            github.assert_not_called()

    def test_wrong_board_needs_doc_and_stale_history(self):
        e = event()
        issue, history = self.verification_fixture(e)
        with self.assertRaises(w.Blocked):
            self.verify_fixture(issue, history, filter_id=999)
        issue['fields']['customfield_99973']['value'] = 'No'
        with self.assertRaises(w.Blocked):
            self.verify_fixture(issue, history)
        issue['fields']['customfield_99973']['value'] = 'Yes'
        history['items'][0]['from'] = '999'
        with self.assertRaises(w.Blocked):
            self.verify_fixture(issue, history)

    def test_missing_or_ambiguous_fix_version(self):
        issue, history = self.verification_fixture(event())
        for versions in [[], [{'name': '1.1.0'}, {'name': '1.2.0'}]]:
            issue['fields']['fixVersions'] = versions
            with self.assertRaises(w.Blocked):
                self.verify_fixture(issue, history)

    def test_malformed_event_types_are_rejected(self):
        for key, value in [('issue_key', None), ('event_id', 42),
                           ('transition', None), ('transition', []),
                           ('transition', {'to_id': []})]:
            malformed = event()
            malformed[key] = value
            with self.subTest(key=key, value=value), self.assertRaises(w.Blocked):
                w.validate_event(malformed)

    def test_canceling_edits_are_rejected(self):
        proposal = self.proposal()
        proposal['edits'].append({'path': 'docs/start.md', 'old': 'New text.', 'new': 'Old text.'})
        with self.assertRaises(w.Blocked):
            w.apply_edits({'docs/start.md': 'Old text.'}, proposal, {'https://evidence.example'})

    def test_valid_event(self):
        self.assertEqual(w.validate_event(event())['issue_key'], 'PBM-436')

    def test_reject_bad_source_status_and_injection(self):
        cases = [('site_url', 'https://evil.example'), ('board_id', 142),
                 ('issue_key', 'PBM-436; touch /tmp/bad'), ('event_id', '../event'),
                 ('event_type', 'arbitrary'), ('occurred_at_ms', 'now')]
        for key, value in cases:
            with self.subTest(key=key):
                e = event()
                e[key] = value
                with self.assertRaises(w.Blocked):
                    w.validate_event(e)
        e = event()
        e['transition']['to_id'] = '10001'
        with self.assertRaises(w.Blocked):
            w.validate_event(e)

    def test_disabled_processing_cannot_write(self):
        with patch.dict(os.environ, {'PBM_DOCS_PILOT_ENABLED': 'false'}), patch.object(w, 'gh') as github:
            with self.assertRaises(w.Blocked):
                w.process(event())
            github.assert_not_called()

    def proposal(self):
        return {'blocker': '', 'summary': 'Clarify timeout.',
                'edits': [{'path': 'docs/start.md', 'old': 'Old text.', 'new': 'New text.'}],
                'claims': [{'claim': 'Behavior', 'source': 'https://evidence.example', 'locator': 'Test timeout'}]}

    def test_coverage_audit_uses_final_diff_without_a_research_summary(self):
        path = 'docs/start.md'
        source = 'https://evidence.example'
        hunk = '@@ -1 +1 @@\n-acknowledge request\n+wait for completion'
        files = {path: 'Old text.'}
        evidence = {'jira': {}, 'documentation': files, 'implementation_prs': [
            {'pr': {'html_url': source}, 'files': [{'filename': 'start.go', 'patch': hunk}]}]}
        proposal = self.proposal()
        gap = {'path': path, 'source': source, 'quote': '+wait for completion',
               'gap': 'Describe when the operation completes.'}
        patch_findings = w.audit_patch_findings(evidence, {source})
        self.assertEqual(patch_findings[source][0]['quote'], hunk)
        self.assertEqual(w.audit_patch_findings(evidence, set()), {})
        audit = {**evidence, 'audit_patch_findings': patch_findings}
        with patch.object(w, 'model_response', return_value={'gaps': [gap]}) as model:
            self.assertEqual(w.coverage_gaps(files, audit, proposal, {source}), [gap])
            self.assertEqual(model.call_args.args[0]['implementation_sources'][0]['source_findings'],
                             patch_findings[source])
        gap['quote'] = '+invented behavior'
        with patch.object(w, 'model_response', return_value={'gaps': [gap]}):
            with self.assertRaisesRegex(w.Blocked, 'without verified canonical evidence'):
                w.coverage_gaps(files, audit, proposal, {source})

    def test_coverage_repairs_a_verified_gap_on_a_related_page(self):
        path = 'docs/start.md'
        related = 'docs/limitations.md'
        source = 'https://evidence.example'
        hunk = '@@ -1 +1 @@\n-check on resume\n+check only at process startup'
        files = {path: 'Old text.', related: 'Check on resume.'}
        evidence = {'jira': {}, 'documentation': {path: files[path]}, 'implementation_prs': [
            {'pr': {'html_url': source}, 'files': [{'filename': 'start.go', 'patch': hunk}]}]}
        proposal = self.proposal()
        proposal['related_pages'] = [{'path': related, 'reason': 'Check when validation runs.'}]
        gap = {'path': related, 'source': source, 'quote': '+check only at process startup',
               'gap': 'The release page gives the wrong validation timing.'}
        corrected = copy.deepcopy(proposal)
        corrected['edits'].append({'path': related, 'old': files[related],
                                   'new': 'Check only at process startup.'})
        corrected['related_pages'] = []

        with patch.object(w, 'model_response', side_effect=[{'gaps': [gap]}, corrected, {'gaps': []}]) as model:
            reviewed = w.review_draft_coverage(files, evidence, proposal, {source})

        self.assertEqual(w.apply_edits(files, reviewed, {source}),
                         {path: 'New text.', related: 'Check only at process startup.'})
        first, repair, final = (call.args[0] for call in model.call_args_list)
        self.assertEqual(first['documentation_after_edits'][related], files[related])
        self.assertEqual(repair['sources']['documentation'][related], files[related])
        self.assertEqual(final['documentation_after_edits'][related], 'Check only at process startup.')

    def test_coverage_leaves_an_accurate_followup_page_unchanged(self):
        path = 'docs/start.md'
        related = 'docs/limitations.md'
        source = 'https://evidence.example'
        hunk = '@@ -1 +1 @@\n-check on resume\n+check only at process startup'
        files = {path: 'Old text.', related: 'Check only at process startup.'}
        evidence = {'jira': {}, 'documentation': {path: files[path]}, 'implementation_prs': [
            {'pr': {'html_url': source}, 'files': [{'filename': 'start.go', 'patch': hunk}]}]}
        proposal = self.proposal()
        proposal['related_pages'] = [{'path': related, 'reason': 'Check when validation runs.'}]
        with patch.object(w, 'model_response', return_value={'gaps': []}) as model:
            reviewed = w.review_draft_coverage(files, evidence, proposal, {source})
        self.assertEqual(w.apply_edits(files, reviewed, {source}), {path: 'New text.'})
        model.assert_called_once()
        self.assertEqual(model.call_args.args[0]['documentation_after_edits'][related], files[related])

    def test_apply_preserves_unrelated_text(self):
        files = {'docs/start.md': '# Title\nOld text.\nUntouched.\n'}
        result = w.apply_edits(files, self.proposal(), {'https://evidence.example'})
        self.assertEqual(result['docs/start.md'], '# Title\nNew text.\nUntouched.\n')

    def test_sibling_context_stays_in_the_same_docs_section(self):
        files = {
            'docs/usage/restore.md': 'Target',
            'docs/usage/auth.md': 'Same section',
            'docs/usage/config.md': 'Same section',
            'docs/reference/configuration-options.md': 'Other section',
        }
        self.assertEqual(set(w.sibling_documentation(files, ('docs/usage/restore.md',))),
                         {'docs/usage/auth.md', 'docs/usage/config.md'})
        with patch.object(w, 'MAX_SIBLING_CONTEXT_CHARS', 1):
            self.assertFalse(w.sibling_documentation(files, ('docs/usage/restore.md',)))

    def test_review_handoff_lists_followups_and_developer_questions(self):
        proposal = self.proposal()
        proposal['related_pages'] = [
            {'path': 'docs/reference/configuration-options.md', 'reason': 'Verify the timeout cross-reference.'}]
        proposal['clarifications'] = ['Does this apply to sharded clusters?']
        body = w.draft_body(
            {'issue': {'key': 'PBM-1'}, 'release': '1.2.0', 'sha': 'base-sha'},
            proposal, 'draft-sha')
        self.assertIn('### Claim-to-source map', body)
        self.assertIn('- `docs/reference/configuration-options.md`', body)
        self.assertIn('### First-draft quality scorecard', body)
        self.assertEqual(body.count('### Needs dev confirmation'), 1)

    def test_reject_unsafe_edit_paths_and_sources(self):
        for path in ['.github/workflows/main.yml', 'docs/../../secret.md', '/tmp/test.md', 'docs/new.md']:
            p = self.proposal()
            p['edits'][0]['path'] = path
            with self.assertRaises(w.Blocked):
                w.apply_edits({'docs/start.md': 'Old text.'}, p, {'https://evidence.example'})
        with self.assertRaises(w.Blocked):
            w.apply_edits({'docs/start.md': 'Old text.'}, self.proposal(), set())

    def test_reject_ambiguous_replacement_and_blocker(self):
        with self.assertRaises(w.Blocked):
            w.apply_edits({'docs/start.md': 'Old text. Old text.'}, self.proposal(), {'https://evidence.example'})
        p = self.proposal()
        p['blocker'] = 'Missing source'
        with self.assertRaises(w.Blocked):
            w.apply_edits({'docs/start.md': 'Old text.'}, p, {'https://evidence.example'})

    def test_blocker_with_safe_edits_becomes_human_review_question(self):
        proposal = self.proposal()
        proposal['blocker'] = 'An evidence detail needs SME review.'
        prepared = w.prepare_proposal(proposal)
        self.assertEqual(prepared['blocker'], '')
        self.assertTrue(prepared['clarifications'])
        changes = w.apply_edits({'docs/start.md': 'Old text.'}, prepared,
                                {'https://evidence.example'})
        self.assertEqual(changes['docs/start.md'], 'New text.')

    def test_publication_rechecks_base_before_writes(self):
        info = {'release': '1.2.0', 'base': '1.2.0', 'sha': 'old'}
        with patch.object(w, 'verify', return_value={**info, 'sha': 'new'}), patch.object(w, 'gh') as github:
            with self.assertRaises(w.Blocked):
                w.publish(info, {}, {}, None, event(), [])
            github.assert_not_called()

    def test_publication_rechecks_source_prs_before_writes(self):
        info = {'release': '1.2.0', 'base': '1.2.0', 'sha': 'same'}
        snapshot = {'pr': {'number': 302, 'head': {'sha': 'head'}, 'base': {'sha': 'base'},
                           'state': 'closed', 'merged': True}}
        changes = [
            ('head', {'sha': 'new-head'}),
            ('base', {'sha': 'new-base'}),
            ('state', 'open'),
            ('merged', False),
        ]
        for field, value in changes:
            with self.subTest(field=field):
                refreshed = copy.deepcopy(snapshot['pr'])
                refreshed[field] = value
                with patch.object(w, 'verify', return_value=info), \
                        patch.object(w, 'existing_pr', return_value=None), \
                        patch.object(w, 'gh', return_value=refreshed) as github:
                    with self.assertRaisesRegex(w.Blocked, 'Implementation PR changed during drafting'):
                        w.publish(info, {}, {}, None, event(), [snapshot])
                    github.assert_called_once_with('pulls/302', source=True)

    def test_same_id_different_payload_rejected(self):
        prior = {'digest': w.digest(event()), 'status': 'completed', 'stages': {}}
        import base64
        saved = {'sha': 'blob', 'content': base64.b64encode(json.dumps(prior).encode()).decode()}
        changed = event()
        changed['transition']['from_name'] = 'Changed'
        with patch.object(w, 'gh', return_value=saved):
            with self.assertRaises(w.Blocked):
                w.State(changed)

    def test_state_save_reconciles_bounded_branch_conflicts(self):
        import base64
        prior = {'digest': w.digest(event()), 'status': 'new', 'stages': {}}
        saved = {'sha': 'blob-old', 'content': base64.b64encode(json.dumps(prior).encode()).decode()}
        with patch.object(w, 'gh', side_effect=[
                saved, w.ApiError(409), saved, {'content': {'sha': 'blob-new'}}]) as github:
            state = w.State(event())
            state.data['status'] = 'running'
            state.save()
        self.assertEqual(state.blob_sha, 'blob-new')
        self.assertEqual(state.saved_data, state.data)
        self.assertEqual(github.call_count, 4)
        self.assertEqual(github.call_args_list[-1].args[2]['sha'], 'blob-old')

    def test_state_save_does_not_overwrite_concurrent_checkpoint(self):
        import base64
        prior = {'digest': w.digest(event()), 'status': 'new', 'stages': {}}
        changed = {**prior, 'status': 'completed'}
        saved = {'sha': 'blob-old', 'content': base64.b64encode(json.dumps(prior).encode()).decode()}
        concurrent = {'sha': 'blob-other', 'content': base64.b64encode(json.dumps(changed).encode()).decode()}
        with patch.object(w, 'gh', side_effect=[saved, w.ApiError(409), concurrent]) as github:
            state = w.State(event())
            state.data['status'] = 'running'
            with self.assertRaisesRegex(w.Blocked, 'changed concurrently'):
                state.save()
        self.assertEqual(github.call_count, 3)

    def test_state_save_stops_after_bounded_conflicts(self):
        import base64
        prior = {'digest': w.digest(event()), 'status': 'new', 'stages': {}}
        saved = {'sha': 'blob', 'content': base64.b64encode(json.dumps(prior).encode()).decode()}
        actions = [saved]
        for attempt in range(w.STATE_SAVE_ATTEMPTS):
            actions.append(w.ApiError(409))
            if attempt < w.STATE_SAVE_ATTEMPTS - 1:
                actions.append(saved)
        with patch.object(w, 'gh', side_effect=actions) as github:
            state = w.State(event())
            state.data['status'] = 'running'
            with self.assertRaises(w.ApiError):
                state.save()
        self.assertEqual(github.call_count, 2 * w.STATE_SAVE_ATTEMPTS)

    def test_initial_checkpoint_failure_uses_failure_handler(self):
        state = type('StateFixture', (), {})()
        state.data = {'digest': w.digest(event()), 'status': 'new', 'stages': {}}
        attempts = []

        def save():
            attempts.append(state.data['status'])
            if len(attempts) == 1:
                raise w.ApiError(500)

        state.save = save
        env = {'PBM_DOCS_PILOT_ENABLED': 'true', 'OPENAI_API_KEY': 'key',
               'PBM_DOCS_MODEL': 'model'}
        with patch.dict(os.environ, env), \
                patch.object(w, 'ensure_state_branch'), patch.object(w, 'verify', return_value={'sha': 'base'}), \
                patch.object(w, 'State', return_value=state), patch.object(w, 'gh'), \
                patch.object(w, 'acquire_ticket_lock', return_value='lock-marker'), \
                patch.object(w, 'notify') as notify:
            with self.assertRaises(w.ApiError):
                w.process(event())
        self.assertEqual(attempts, ['running', 'blocked'])
        notify.assert_not_called()

    def test_unmerged_pr_is_reused_and_merged_pr_does_not_block(self):
        info = {'issue': {'key': 'PBM-436'}, 'base': '1.2.0'}
        open_pr = {'title': '[Doc] PBM-436: docs', 'base': {'ref': '1.2.0'},
                   'state': 'open', 'updated_at': '2026-12-04T10:00:00Z'}
        closed_pr = {'title': '[Automation] [Doc] PBM-436: docs', 'base': {'ref': '1.2.0'},
                     'state': 'closed', 'updated_at': '2026-12-03T10:00:00Z'}
        with mock_pr_lookup([closed_pr, open_pr]):
            self.assertIs(w.existing_pr(info), open_pr)
        with mock_pr_lookup([closed_pr]) as lookup:
            self.assertIsNone(w.existing_pr(info))
            lookup.assert_not_called()
        with mock_pr_lookup([open_pr], {'pulls/2': dict(open_pr, state='closed')}):
            self.assertIsNone(w.existing_pr(info))
        with mock_pr_lookup([dict(open_pr, base={'ref': info['base'], 'repo': {'full_name': 'other/docs'}})]):
            self.assertIsNone(w.existing_pr(info))
        merged_pr = dict(open_pr, state='closed', merged_at='2026-12-04T11:00:00Z')
        with mock_pr_lookup([merged_pr]):
            self.assertIsNone(w.existing_pr(info))

    def test_existing_pr_matches_legacy_title_prefixes(self):
        info = {'issue': {'key': 'PBM-436'}, 'base': '1.2.0'}
        for title in (
                '[Doc] PBM-436: docs',
                '[TEST] [Doc] PBM-436: docs',
                '[Automation] [Doc] PBM-436: docs',
                '[Docs] PBM-436: docs',
                '[Documentation] PBM-436: docs',
                'PBM-436 [Doc] docs',
                '[TEST] [Automation] [Documentation] PBM-436: docs',
        ):
            pr = {'title': title, 'base': {'ref': '1.2.0'}, 'state': 'open'}
            with self.subTest(title=title), mock_pr_lookup([pr]):
                self.assertIs(w.existing_pr(info), pr)

    def test_inaccessible_candidate_blocks_instead_of_allowing_a_duplicate(self):
        info = {'issue': {'key': 'PBM-436'}, 'base': '1.2.0'}
        pr = {'title': 'PBM-436 [Doc] feature', 'number': 45, 'state': 'open',
              'base': {'ref': '1.2.0', 'repo': {'full_name': w.REPO}}}
        with patch.object(w, 'gh_pages', return_value=[pr]), \
                patch.object(w, 'gh', side_effect=w.ApiError(404)):
            with self.assertRaisesRegex(w.Blocked, 'existing Doc PR is inaccessible'):
                w.existing_pr(info)

    def test_unmarked_ticket_titles_are_not_documentation_matches(self):
        info = {'issue': {'key': 'PBM-436'}, 'base': '1.2.0'}
        for title in ('PBM-436: docs', 'PBM-436: unrelated change'):
            pr = {'title': title, 'base': {'ref': '1.2.0'}, 'state': 'open'}
            with self.subTest(title=title), mock_pr_lookup([pr]):
                self.assertIsNone(w.existing_pr(info))

    def test_unmarked_pbm_pr_requires_documentation_files(self):
        pr = {'title': 'PBM-436 Document OCI settings', 'base': {'ref': '1.2.0'}, 'state': 'open'}
        info = {'issue': {'key': 'PBM-436'}, 'base': '1.2.0'}
        docs = {'filename': 'docs/details/oci-storage.md'}
        for files, expected in (([docs, {'filename': 'mkdocs-base.yml'}], pr),
                                ([docs, {'filename': 'cmd/pbm/main.go'}], None),
                                ([{'filename': 'cmd/pbm/main.go'}], None)):
            with self.subTest(files=files), mock_pr_lookup([pr], files=files):
                self.assertIs(w.existing_pr(info), expected)

    def test_automation_body_marker_identifies_documentation_match(self):
        info = {'issue': {'key': 'PBM-436'}, 'base': '1.2.0'}
        pr = {'title': 'PBM-436: feature', 'body': w.AUTOMATION_PR_MARKER,
              'base': {'ref': '1.2.0'}, 'state': 'open'}
        with mock_pr_lookup([pr]):
            self.assertIs(w.existing_pr(info), pr)

    def test_build_environment_excludes_secrets(self):
        with patch.dict(os.environ, {'GH_TOKEN': 'secret', 'OPENAI_API_KEY': 'secret', 'JIRA_API_TOKEN': 'secret'}):
            self.assertFalse({'GH_TOKEN', 'OPENAI_API_KEY', 'JIRA_API_TOKEN'} & w.clean_env().keys())

    def test_documentation_build_isolated_from_worker(self):
        with tempfile.TemporaryDirectory() as directory:
            checkout = Path(directory) / 'docs'
            site = Path(directory) / 'site'
            checkout.mkdir()
            with patch.object(w, 'command') as run:
                w.build_docs(checkout, site, 'pbm-docs-build:test')
            args = run.call_args.args[0]
            self.assertIn('--network=none', args)
            self.assertIn('--read-only', args)
            self.assertIn('--cap-drop=ALL', args)
            self.assertIn('--security-opt=no-new-privileges', args)

    def test_model_name_is_selected_by_api_capability(self):
        class FakeResponse:
            status = 'completed'
            output_text = '{"blocker":"","summary":"ok","edits":[],"claims":[]}'

        class FakeResponses:
            def create(self, **kwargs):
                self.request = kwargs
                return FakeResponse()

        class FakeClient:
            def __init__(self, **kwargs):
                self.responses = FakeResponses()

        import types
        fake_sdk = types.SimpleNamespace(OpenAI=FakeClient)
        with patch.dict(sys.modules, {'openai': fake_sdk}),                 patch.dict(os.environ, {'PBM_DOCS_MODEL': 'some-codex-named-model', 'OPENAI_API_KEY': 'key'}):
            result = w.model_response({}, '')
        self.assertEqual(result['summary'], 'ok')


class FixtureState:
    def __init__(self):
        self.key = w.digest(event())
        self.data = {'digest': w.digest(event()), 'status': 'new', 'stages': {}}
        self.saves = 0

    def save(self):
        self.saves += 1


class Publication(unittest.TestCase):
    def setUp(self):
        self.info = {
            'issue': {'key': 'PBM-461'}, 'release': '1.2.0',
            'base': '1.2.0', 'sha': 'base-sha',
        }
        self.state = FixtureState()
        self.proposal = {
            'summary': 'Document restored replication settings.',
            'claims': [{'claim': 'Settings are restored after restart.',
                        'source': 'https://perconadev.atlassian.net/browse/PBM-461',
                        'locator': 'Acceptance criteria'}],
            'clarifications': ['Confirm behavior for legacy checkpoints.'],
        }
        self.changes = {'docs/restart.md': '# Restart\n\nSettings are restored.\n'}
        self.calls = []
        self.created = {
            'number': 461, 'html_url': 'https://github.com/percona/pbm-docs/pull/461',
        }
        self.saved = {
            **self.created, 'draft': True, 'state': 'open',
            'head': {'sha': 'new-commit', 'ref': 'automation/pbm-461-' + w.digest('1.2.0')[:10] + '-' + w.digest(event()['event_id'])[:10]},
            'base': {'ref': '1.2.0', 'repo': {'full_name': w.REPO}},
        }

    def github(self, path, method='GET', body=None, source=False):
        self.calls.append((path, method, body, source))
        if path == 'git/commits/base-sha':
            return {'tree': {'sha': 'base-tree'}}
        if path == 'git/trees' and method == 'POST':
            return {'sha': 'new-tree'}
        if path == 'git/commits' and method == 'POST':
            return {'sha': 'new-commit'}
        if path == 'git/refs' and method == 'POST':
            return {}
        if path == 'pulls' and method == 'POST':
            return self.created
        if path == 'pulls/461' and method == 'GET':
            return self.saved
        raise AssertionError(f'Unexpected GitHub API call: {method} {path}')

    def publish(self, files=None):
        with patch.object(w, 'verify', return_value=self.info), \
                patch.object(w, 'existing_pr', return_value=None), \
                patch.object(w, 'gh', side_effect=self.github), \
                patch.object(w, 'gh_pages', return_value=files or [{'filename': 'docs/restart.md'}]):
            return w.publish(self.info, self.proposal, self.changes,
                             self.state, event(), [])

    def test_creates_and_verifies_draft_pr(self):
        pr = self.publish()
        create_call = next(call for call in self.calls if call[:2] == ('pulls', 'POST'))
        payload = create_call[2]
        self.assertEqual(pr, self.saved)
        self.assertTrue(payload['draft'])
        self.assertEqual(payload['head'], self.saved['head']['ref'])
        self.assertEqual(payload['base'], '1.2.0')
        self.assertIn('[Doc] PBM-461', payload['title'])
        self.assertIn('Claim-to-source map', payload['body'])
        self.assertIn('First-draft quality scorecard', payload['body'])
        self.assertIn('/commit/new-commit', payload['body'])
        self.assertIn('95%', payload['body'])
        self.assertIn('80%', payload['body'])
        self.assertIn('Confirm behavior for legacy checkpoints.', payload['body'])
        self.assertEqual(self.state.data['pr_url'], self.created['html_url'])
        self.assertEqual(self.state.data['stages']['publication'], 'verified')

    def test_readback_mismatches_block_completion(self):
        cases = {
            'not draft': lambda pr: pr.update(draft=False),
            'wrong head': lambda pr: pr['head'].update(ref='unexpected-branch'),
            'wrong base': lambda pr: pr['base'].update(ref='main'),
        }
        for name, mutate in cases.items():
            with self.subTest(name=name):
                self.setUp()
                mutate(self.saved)
                with self.assertRaisesRegex(w.Blocked, 'read-back did not match'):
                    self.publish()
                self.assertNotEqual(self.state.data['stages']['publication'], 'verified')
                self.assertNotIn('pr_url', self.state.data)

    def test_changed_remote_file_list_blocks_completion(self):
        with self.assertRaisesRegex(w.Blocked, 'file list verification failed'):
            self.publish([{'filename': 'docs/unexpected.md'}])
        self.assertNotEqual(self.state.data['stages']['publication'], 'verified')
        self.assertNotIn('pr_url', self.state.data)

    def test_existing_head_is_never_overwritten(self):
        def conflict(path, method='GET', body=None, source=False):
            if path == 'git/refs' and method == 'POST':
                self.calls.append((path, method, body, source))
                raise w.ApiError(422)
            return self.github(path, method, body, source)

        with patch.object(w, 'verify', return_value=self.info), \
                patch.object(w, 'existing_pr', return_value=None), \
                patch.object(w, 'gh', side_effect=conflict):
            with self.assertRaises(w.ApiError):
                w.publish(self.info, self.proposal, self.changes,
                          self.state, event(), [])
        self.assertFalse(any(call[:2] == ('pulls', 'POST') for call in self.calls))
        self.assertNotEqual(self.state.data['stages']['publication'], 'verified')

    def test_pull_request_api_failure_does_not_mark_publication_verified(self):
        def reject_create(path, method='GET', body=None, source=False):
            if path == 'pulls' and method == 'POST':
                self.calls.append((path, method, body, source))
                raise w.ApiError(403)
            return self.github(path, method, body, source)

        with patch.object(w, 'verify', return_value=self.info), \
                patch.object(w, 'existing_pr', return_value=None), \
                patch.object(w, 'gh', side_effect=reject_create):
            with self.assertRaises(w.ApiError):
                w.publish(self.info, self.proposal, self.changes,
                          self.state, event(), [])
        self.assertNotIn('pr_url', self.state.data)
        self.assertNotEqual(self.state.data['stages']['publication'], 'verified')


class Notifications(unittest.TestCase):
    def setUp(self):
        self.state = FixtureState()
        self.info = {'issue': {'key': 'PBM-436'}, 'release': '3.7.9', 'base': '3.7.9', 'sha': 'base'}
        self.pr = {
            'number': 42, 'state': 'open', 'title': 'PBM-436 [Doc] Test documentation',
            'base': {'ref': '3.7.9', 'repo': {'full_name': w.REPO}},
            'html_url': 'https://github.com/percona/pbm-docs/pull/42',
            'body': '### Needs SME input before publication\n\n- Confirm checkpoint compatibility.',
        }
        self.comments = []
        self.writes = []
        self.timeout_after_write = False
        self.fail_write = False
        lock_patch = patch.object(w, 'acquire_ticket_lock', return_value='lock-marker')
        release_patch = patch.object(w, 'release_lock')
        lock_patch.start()
        release_patch.start()
        self.addCleanup(lock_patch.stop)
        self.addCleanup(release_patch.stop)

    def github(self, path, method='GET', body=None):
        if path.startswith('git/'):
            return {}
        if method == 'GET' and path == f"pulls/{self.pr['number']}":
            return self.pr
        if method in {'POST', 'PATCH'}:
            self.writes.append((path, method))
            if self.fail_write:
                raise w.ApiError(403)
            comment = {'id': 321, 'body': body['body'], 'user': {'login': 'pbm-docs[bot]'},
                       'html_url': self.pr['html_url'] + '#issuecomment-321'}
            self.comments[:] = [comment]
            if self.timeout_after_write:
                raise TimeoutError('private transport detail')
            return comment
        return self.comments[0]

    def notification(self, outcome='completed'):
        with patch.object(w, 'gh_actor', return_value='pbm-docs[bot]'), \
                patch.object(w, 'gh', side_effect=self.github), \
                patch.object(w, 'gh_pages', side_effect=lambda path: self.comments), \
                patch.dict(os.environ, {'GITHUB_RUN_ID': '1234'}):
            return w.notify(self.state, self.info, self.pr, outcome)

    def test_comment_has_verified_context_and_replay_deduplicates(self):
        self.state.data['stages'].update(review='deferred', backlink='verified')
        url = self.notification()
        self.assertEqual(url, self.comments[0]['html_url'])
        self.assertIn('3.7.9', self.comments[0]['body'])
        self.assertIn('actions/runs/1234', self.comments[0]['body'])
        self.assertIn('Draft review: human review is required', self.comments[0]['body'])
        self.assertIn('Jira backlink: verified', self.comments[0]['body'])
        self.assertIn('See **Needs SME input before publication** in the PR description.', self.comments[0]['body'])
        self.assertNotIn('Confirm checkpoint compatibility.', self.comments[0]['body'])
        self.assertIn('Confirm checkpoint compatibility.', self.pr['body'])
        self.notification()
        self.assertEqual(len(self.writes), 1)
        self.assertEqual(self.state.data['stages']['notification_comment'], 'verified')

    def test_comment_omits_sme_pointer_when_pr_has_no_questions(self):
        self.pr['body'] = 'Documentation draft with no open questions.'
        self.notification()
        self.assertNotIn('Needs SME input before publication', self.comments[0]['body'])

    def test_timeout_after_successful_post_is_reconciled_without_resend(self):
        self.timeout_after_write = True
        self.notification()
        self.assertEqual(len(self.writes), 1)
        self.assertEqual(self.state.data['stages']['notification_comment'], 'verified')

    def test_failure_changes_same_comment_instead_of_creating_another(self):
        self.notification()
        self.notification('blocked')
        self.assertEqual([method for _, method in self.writes], ['POST', 'PATCH'])
        self.assertEqual(len(self.comments), 1)
        self.assertIn('automation: blocked', self.comments[0]['body'])

    def test_unverified_post_never_blindly_resends(self):
        self.fail_write = True
        with self.assertRaisesRegex(w.Blocked, 'could not be verified'):
            self.notification()
        with self.assertRaisesRegex(w.Blocked, 'Previous comment write'):
            self.notification()
        self.assertEqual(len(self.writes), 1)

    def test_readback_mismatch_blocks(self):
        with patch.object(w, 'gh_actor', return_value='pbm-docs[bot]'), \
                patch.object(w, 'gh_pages', return_value=[]), \
                patch.object(w, 'gh', side_effect=[self.pr, {'id': 321}, {'body': 'different'}]):
            with self.assertRaisesRegex(w.Blocked, 'could not be verified'):
                w.notify(self.state, self.info, self.pr, 'completed')
        self.assertEqual(self.state.data['stages']['notification_comment'], 'unverified')

    def test_duplicate_event_markers_block_without_write(self):
        self.notification()
        self.comments.append(dict(self.comments[0]))
        with self.assertRaisesRegex(w.Blocked, 'Multiple event comments'):
            self.notification()
        self.assertEqual(len(self.writes), 1)

    def test_new_event_gets_distinct_comment_marker(self):
        self.notification()
        previous_body = self.comments[0]['body']
        self.state = FixtureState()
        self.state.key = w.digest('another event')
        with patch.object(w, 'gh_actor', return_value='pbm-docs[bot]'), \
                patch.object(w, 'gh_pages', return_value=[{'body': previous_body, 'user': {'login': 'pbm-docs[bot]'}}]), \
                patch.object(w, 'gh', side_effect=self.github):
            w.notify(self.state, self.info, self.pr, 'completed')
        self.assertEqual([method for _, method in self.writes], ['POST', 'POST'])

    def test_comment_failure_handler_preserves_original_error(self):
        env = {'PBM_DOCS_PILOT_ENABLED': 'true', 'PBM_DOCS_MODEL': 'model', 'OPENAI_API_KEY': 'key'}
        with tempfile.TemporaryDirectory() as directory:
            summary = Path(directory) / 'summary.md'
            env['GITHUB_STEP_SUMMARY'] = str(summary)
            with patch.dict(os.environ, {**PILOT_CONFIG, **env}, clear=True), \
                    patch.object(w, 'ensure_state_branch'), patch.object(w, 'State', return_value=self.state), \
                    patch.object(w, 'verify', return_value=self.info), \
                    patch.object(w, 'gh', side_effect=self.github), \
                    patch.object(w, 'existing_pr', return_value=self.pr), \
                    patch.object(w, 'followups', side_effect=w.Blocked('Jira backlink was not verified.')), \
                    patch.object(w, 'notify', side_effect=TimeoutError('private response')):
                with self.assertRaisesRegex(w.Blocked, 'Jira backlink was not verified'):
                    w.process(event())
            text = summary.read_text()
            self.assertIn('Jira backlink was not verified', text)
            self.assertIn('notification could not be verified', text)
            self.assertNotIn('private response', text)
        self.assertEqual(self.state.data['status'], 'retryable')

    def test_new_and_reused_prs_notify_without_mail_configuration(self):
        env = {'PBM_DOCS_PILOT_ENABLED': 'true', 'PBM_DOCS_MODEL': 'model', 'OPENAI_API_KEY': 'key'}
        for reuse in (False, True):
            with self.subTest(reuse=reuse):
                self.state = FixtureState()
                self.comments = []
                self.writes = []
                with patch.dict(os.environ, {**PILOT_CONFIG, **env}, clear=True), \
                        patch.object(w, 'ensure_state_branch'), patch.object(w, 'State', return_value=self.state), \
                        patch.object(w, 'verify', return_value=self.info), \
                        patch.object(w, 'gh', side_effect=self.github), \
                        patch.object(w, 'gh_pages', side_effect=lambda path: self.comments), \
                        patch.object(w, 'gh_actor', return_value='pbm-docs[bot]'), \
                        patch.object(w, 'existing_pr', return_value=self.pr if reuse else None), \
                        patch.object(w, 'collect_sources', return_value={'implementation_prs': []}), \
                        patch.object(w, 'draft_and_build', return_value=({}, {})) as draft, \
                        patch.object(w, 'publish', return_value=self.pr), \
                        patch.object(w, 'followups') as followups, \
                        patch.object(w, 'notify') as notify:
                    result = w.process(event())
                    self.assertEqual(result['status'], 'completed')
                    self.assertEqual(result['delivery_metrics']['path'],
                                     'open_pr_reuse' if reuse else 'draft_generation')
                    self.assertEqual('generation_work_seconds' in result['delivery_metrics'], not reuse)
                    followups.assert_called_once()
                    self.assertEqual(draft.call_count, 0 if reuse else 1)
                    expected_outcome = 'documentation PR already exists' if reuse else 'draft ready for human review'
                    notify.assert_called_once()
                    self.assertEqual(notify.call_args.args[3], expected_outcome)
                    w.process(event())
                    notify.assert_called_once()
                    self.assertEqual(draft.call_count, 0 if reuse else 1)

    def test_failure_before_pr_uses_summary_without_comment(self):
        env = {'PBM_DOCS_PILOT_ENABLED': 'true', 'PBM_DOCS_MODEL': 'model', 'OPENAI_API_KEY': 'key'}
        with tempfile.TemporaryDirectory() as directory:
            summary = Path(directory) / 'summary.md'
            env['GITHUB_STEP_SUMMARY'] = str(summary)
            with patch.dict(os.environ, {**PILOT_CONFIG, **env}, clear=True), \
                    patch.object(w, 'ensure_state_branch'), patch.object(w, 'State', return_value=self.state), \
                    patch.object(w, 'verify', return_value=self.info), patch.object(w, 'gh'), \
                    patch.object(w, 'existing_pr', return_value=None), \
                    patch.object(w, 'collect_sources', side_effect=w.Blocked('Incomplete evidence.')), \
                    patch.object(w, 'notify') as notify:
                with self.assertRaisesRegex(w.Blocked, 'Incomplete evidence'):
                    w.process(event())
                notify.assert_not_called()
            self.assertIn('retryable', summary.read_text())
            self.assertNotIn('No verified documentation PR', summary.read_text())

    def test_changed_eligibility_blocks_followups_on_reused_pr(self):
        env = {'PBM_DOCS_PILOT_ENABLED': 'true', 'PBM_DOCS_MODEL': 'model', 'OPENAI_API_KEY': 'key'}
        with patch.dict(os.environ, {**PILOT_CONFIG, **env}, clear=True), \
                patch.object(w, 'ensure_state_branch'), patch.object(w, 'State', return_value=self.state), \
                patch.object(w, 'verify', side_effect=[self.info, w.Blocked('Ticket is stale.')]), \
                patch.object(w, 'gh'), patch.object(w, 'existing_pr', return_value=self.pr), \
                patch.object(w, 'followups') as followups:
            with self.assertRaisesRegex(w.Blocked, 'Ticket is stale'):
                w.process(event())
            followups.assert_not_called()

class EvidenceAndMatching(unittest.TestCase):
    def setUp(self):
        w.PUBLIC_SOURCE_REPOSITORIES.clear()
        w.OMITTED_GITHUB_IDENTIFIERS.clear()

    def verify_public(self, repo):
        w.PUBLIC_SOURCE_REPOSITORIES[repo.lower()] = True
        return True

    def test_related_ticket_in_body_does_not_match(self):
        pr = {'title': 'PBM-111: docs', 'body': 'Related: PBM-436', 'base': {'ref': '1.2.0'}, 'state': 'open'}
        info = {'issue': {'key': 'PBM-436'}, 'base': '1.2.0'}
        with mock_pr_lookup([pr]):
            self.assertIsNone(w.existing_pr(info))

    def test_false_positive_label_skips_candidate_and_uses_next_match(self):
        info = {'issue': {'key': 'PBM-436'}, 'base': '1.2.0'}
        ignored = {'title': '[Doc] PBM-436: false positive',
                   'labels': [{'name': w.IGNORE_EXISTING_PR_LABEL}],
                   'base': {'ref': '1.2.0'}, 'state': 'open'}
        valid = {'title': '[Automation] [Doc] PBM-436: feature documentation',
                 'base': {'ref': '1.2.0'}, 'state': 'open'}
        with mock_pr_lookup([ignored, valid]):
            self.assertIs(w.existing_pr(info), valid)
        with mock_pr_lookup([ignored]):
            self.assertIsNone(w.existing_pr(info))

    def test_wontfix_label_skips_closed_candidate_and_allows_new_pr(self):
        info = {'issue': {'key': 'PBM-436'}, 'base': '1.2.0'}
        wontfix = {'title': '[Automation] [Doc] PBM-436: dismissed draft',
                   'labels': [{'name': 'WontFix'}],
                   'base': {'ref': '1.2.0'}, 'state': 'closed'}
        valid = {'title': '[Automation] [Doc] PBM-436: replacement',
                 'base': {'ref': '1.2.0'}, 'state': 'open'}
        with mock_pr_lookup([wontfix, valid]):
            self.assertIs(w.existing_pr(info), valid)
        with mock_pr_lookup([wontfix]):
            self.assertIsNone(w.existing_pr(info))

    def test_existing_pr_requires_exact_ticket_and_release_branch(self):
        info = {'issue': {'key': 'PBM-436'}, 'base': '1.2.0'}
        wrong_ticket = {'title': '[Doc] PBM-4360: docs',
                        'base': {'ref': '1.2.0'}, 'state': 'open'}
        wrong_release = {'title': '[Doc] PBM-436: docs',
                         'base': {'ref': 'main'}, 'state': 'open'}
        for pr in (wrong_ticket, wrong_release):
            with self.subTest(pr=pr), mock_pr_lookup([pr]):
                self.assertIsNone(w.existing_pr(info))

    def test_existing_pr_lookup_stays_in_documentation_repository(self):
        info = {'issue': {'key': 'PBM-436'}, 'base': '1.2.0'}
        with patch.object(w, 'gh_pages', return_value=[]) as pages:
            self.assertIsNone(w.existing_pr(info))
        self.assertEqual(w.REPO, 'percona/pbm-docs')
        pages.assert_called_once_with('pulls?state=open&base=1.2.0')

    def test_multiple_unmerged_prs_reuses_open_pr_without_blocking(self):
        open_pr = {'title': '[Doc] PBM-436: docs', 'base': {'ref': '1.2.0'},
                   'state': 'open', 'updated_at': '2026-12-04T10:00:00Z'}
        closed_pr = {'title': '[Doc] PBM-436: older docs', 'base': {'ref': '1.2.0'},
                     'state': 'closed', 'updated_at': '2026-12-03T10:00:00Z'}
        info = {'issue': {'key': 'PBM-436'}, 'base': '1.2.0'}
        with mock_pr_lookup([closed_pr, open_pr]):
            self.assertIs(w.existing_pr(info), open_pr)

    def test_documentation_branch_is_event_specific(self):
        info = {'issue': {'key': 'PBM-401'}, 'release': '1.2.0'}
        first = w.documentation_branch(info, {'event_id': 'pbm-1-100-10045'})
        second = w.documentation_branch(info, {'event_id': 'pbm-1-101-10045'})
        self.assertNotEqual(first, second)
        self.assertEqual(first, w.documentation_branch(info, {'event_id': 'pbm-1-100-10045'}))

    def source_fixture(self, file, changed=False):
        url = 'https://github.com/percona/percona-backup-mongodb/pull/302'
        info = {'issue': {'key': 'PBM-436', 'fields': {'description': url}}, 'release': '3.7.9', 'base': '3.7.9'}
        pr = {'head': {'sha': 'head'}, 'base': {'sha': 'base'}, 'state': 'closed', 'merged': True,
              'changed_files': 1, 'html_url': url}
        refreshed = copy.deepcopy(pr)
        if changed:
            refreshed['head']['sha'] = 'other-head'
        with patch.object(w, 'paged_jira', return_value=[]), patch.object(w, 'jira', return_value=[]), \
                patch.object(w, 'public_github_repository', side_effect=self.verify_public), \
                patch.object(w, 'gh', side_effect=[pr, refreshed]), \
                patch.object(w, 'gh_pages', side_effect=[[file], [], [], [], []]):
            return w.collect_sources(info)

    def test_missing_deleted_file_patch_blocks(self):
        with self.assertRaisesRegex(w.Blocked, 'diff is incomplete'):
            self.source_fixture({'status': 'removed', 'filename': 'old.go'})

    def test_mutated_source_pr_blocks_same_file_count(self):
        with self.assertRaisesRegex(w.Blocked, 'changed during evidence collection'):
            self.source_fixture({'status': 'modified', 'additions': 1, 'deletions': 1,
                                 'patch': '@@ -1 +1 @@\n-old\n+new'}, changed=True)

    def test_complete_deleted_patch_is_preserved(self):
        file = {'status': 'removed', 'filename': 'old.go', 'additions': 0, 'deletions': 1,
                'patch': '@@ -1 +0,0 @@\n-old'}
        self.assertEqual(self.source_fixture(file)['implementation_prs'][0]['files'], [file])

    def test_bot_authored_pr_comments_are_excluded_from_evidence(self):
        file = {'status': 'modified', 'filename': 'pbm.go', 'additions': 1, 'deletions': 1,
                'patch': '@@ -1 +1 @@\n-old\n+new'}
        human = {'user': {'login': 'reviewer', 'type': 'User'}, 'body': 'Older checkpoints use built-in defaults.'}
        bot = {'user': {'login': 'qodo-code-review[bot]', 'type': 'Bot'},
               'body': 'Older checkpoints restore server-configured options.'}
        url = 'https://github.com/percona/percona-backup-mongodb/pull/302'
        pr = {'head': {'sha': 'head'}, 'base': {'sha': 'base'}, 'state': 'closed', 'merged': True,
              'changed_files': 1, 'html_url': url}
        with (
            patch.object(w, 'paged_jira', return_value=[]),
            patch.object(w, 'jira', return_value=[]),
            patch.object(w, 'public_github_repository', side_effect=self.verify_public),
            patch.object(w, 'gh', side_effect=[pr, copy.deepcopy(pr)]),
            patch.object(w, 'gh_pages', side_effect=[[file], [], [bot, human], [bot], [human, bot]]),
        ):
            source = w.collect_sources({'issue': {'key': 'PBM-459', 'fields': {'description': url}},
                                        'release': '1.2.0', 'base': '1.2.0'})['implementation_prs'][0]
        self.assertEqual(source['discussion'], [human])
        self.assertEqual(source['reviews'], [])
        self.assertEqual(source['inline_comments'], [human])

    def test_truncated_patch_hunk_blocks_source_evidence(self):
        file = {'status': 'modified', 'additions': 2, 'deletions': 1,
                'patch': '@@ -1,2 +1,3 @@\n context\n-old\n+new'}
        with self.assertRaisesRegex(w.Blocked, 'diff is incomplete'):
            self.source_fixture(file)

    def test_patch_counts_must_match_file_metadata(self):
        file = {'status': 'modified', 'additions': 3, 'deletions': 1,
                'patch': '@@ -1 +1,2 @@\n-old\n+new\n+extra'}
        with self.assertRaisesRegex(w.Blocked, 'diff is incomplete'):
            self.source_fixture(file)

    def test_patch_hunk_lengths_must_match(self):
        file = {'status': 'modified', 'additions': 1, 'deletions': 1,
                'patch': '@@ -1,2 +1,2 @@\n-old\n+new'}
        with self.assertRaisesRegex(w.Blocked, 'diff is incomplete'):
            self.source_fixture(file)

    def test_both_model_passes_receive_canonical_sources(self):
        info = {'issue': {'key': 'PBM-436'}, 'release': '3.7.9', 'sha': 'base'}
        source = 'https://github.com/percona/percona-backup-mongodb/pull/302'
        evidence = {'jira': {'url': w.SITE + '/browse/PBM-436', 'description': 'User intent'},
                    'implementation_prs': [{'pr': {'html_url': source}}]}
        proposal = {'blocker': '', 'summary': 'Change', 'edits': [
            {'path': 'docs/start.md', 'old': 'Old text.', 'new': 'New text.'}],
            'claims': [{'claim': 'Behavior', 'source': source, 'locator': 'Test function'}]}
        first = {**proposal, 'clarifications': ['Does the implementation enable the behavior?']}
        second = {**proposal, 'clarifications': ['Which release includes the behavior?',
                                                'Which release includes the behavior?']}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'docs/docs').mkdir(parents=True)
            (root / 'docs/docs/start.md').write_text('Old text.')
            with patch.object(w, 'command'), patch.object(w, 'build_image'), patch.object(w, 'build_docs'), \
                    patch.object(w, 'validate_changed_markdown'), \
                    patch.object(w, 'model_response', side_effect=[first, second]) as model:
                reviewed, _ = w.draft_and_build(info, evidence, root)
            self.assertEqual(reviewed['clarifications'],
                             [w.COVERAGE_REVIEW_QUESTION, 'Which release includes the behavior?'])
            expected = sorted([source, w.SITE + '/browse/PBM-436'])
            self.assertEqual(model.call_args_list[0].args[0]['allowed_claim_sources'], expected)
            self.assertEqual(model.call_args_list[1].args[0]['sources']['allowed_claim_sources'], expected)
            self.assertFalse(model.call_args_list[0].kwargs['minimal_style_pass'])
            self.assertTrue(model.call_args_list[1].kwargs['minimal_style_pass'])


if __name__ == '__main__':
    unittest.main()
