"""Regression cases for evidence, editorial policy, and interrupted checkpoints."""
import base64
import copy
from contextlib import ExitStack
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import worker as w
from test_worker import event, FixtureState, PILOT_CONFIG


class StackReplay(unittest.TestCase):
    def test_replay_after_second_pr_response_is_lost_links_both_without_duplicates(self):
        transition = event()
        state = FixtureState()
        info = {'issue': {'key': transition['issue_key']}, 'release': '1.2.0', 'base': '1.2.0', 'sha': 'release-sha'}
        head = w.documentation_branch(info, transition)
        refs = {info['base']: info['sha']}
        opened, blobs, links = [], {}, {}
        first_files = {'docs/setup.md': 'First draft.'}
        second_files = {'docs/resume.md': 'Continuation.'}
        proposal = {'summary': 'Describe setup.', 'claims': [], '_continuation': (
            {'summary': 'Describe resume behavior.', 'claims': []}, second_files)}

        def github(path, method='GET', body=None, **kwargs):
            if path == 'git/blobs' and method == 'POST':
                sha = str(len(blobs) + 1)
                blobs[sha] = base64.b64encode(body['content'].encode()).decode()
                return {'sha': sha}
            if path.startswith('git/blobs/'):
                return {'content': blobs[path.split('/')[-1]]}
            if path == 'git/refs' and method == 'POST':
                refs[body['ref'].removeprefix('refs/heads/')] = body['sha']
                return {}
            if path == 'pulls' and method == 'POST':
                number = len(opened) + 1
                opened.append({'number': number, 'html_url': f'https://github.com/{w.REPO}/pull/{number}',
                               'draft': body['draft'], 'body': body['body'], 'state': 'open',
                               'base': {'ref': body['base'], 'repo': {'full_name': w.REPO}},
                               'head': {'ref': body['head'], 'sha': refs[body['head']],
                                        'repo': {'full_name': w.REPO}}})
                if number == 2:
                    raise w.ApiError(502)
                return opened[-1]
            if path.startswith('pulls/'):
                return opened[int(path.split('/')[-1]) - 1]
            self.fail(f'Unexpected GitHub call: {method} {path}')

        def github_pages(path, **kwargs):
            if path.startswith('pulls?'):
                from urllib.parse import parse_qs, urlsplit
                query = parse_qs(urlsplit(path).query)
                return [pr for pr in opened if pr['head']['ref'] == query['head'][0].split(':', 1)[1]
                        and pr['base']['ref'] == query['base'][0]]
            return [{'filename': 'docs/setup.md' if path == 'pulls/1/files' else 'docs/resume.md'}]

        def jira(path, method='GET', body=None):
            if method == 'POST':
                links[body['globalId']] = body
            return list(links.values())

        with ExitStack() as patches:
            for mock in (
                patch.dict(os.environ, {**PILOT_CONFIG, 'PBM_DOCS_PILOT_ENABLED': 'true',
                                        'OPENAI_API_KEY': 'key', 'PBM_DOCS_MODEL': 'model'}),
                patch.object(w, 'verify', return_value=info),
                patch.object(w, 'State', return_value=state),
                patch.object(w, 'ensure_state_branch'),
                patch.object(w, 'acquire_ticket_lock', return_value='lock-owner'),
                patch.object(w, 'release_lock'),
                patch.object(w, 'existing_pr', return_value=None),
                patch.object(w, 'collect_sources', return_value={'implementation_prs': []}),
                patch.object(w, 'draft_and_build', return_value=(proposal, first_files)),
                patch.object(w, 'create_draft_commit', side_effect=['first-sha', 'second-sha']),
                patch.object(w, 'current_lock_sha', side_effect=refs.get),
                patch.object(w, 'gh', side_effect=github),
                patch.object(w, 'gh_pages', side_effect=github_pages),
                patch.object(w, 'jira', side_effect=jira),
                patch.object(w, 'notify'),
            ):
                patches.enter_context(mock)
            with self.assertRaises(w.ApiError):
                w.process(transition)
            self.assertEqual(state.data['status'], 'retryable')
            self.assertEqual(list(links), ['pbm-docs-pr:1'])
            result = w.process(transition)
            self.assertEqual(w.process(transition), result)
            self.assertEqual(w.draft_and_build.call_count, 1)
            self.assertEqual(w.create_draft_commit.call_args_list[1].args, (transition['issue_key'], 'first-sha', second_files))
        self.assertEqual([pr['base']['ref'] for pr in opened], ['1.2.0', head])
        self.assertEqual([pr['head']['ref'] for pr in opened], [head, head + '-part-2'])
        self.assertEqual([pr['draft'] for pr in opened], [True, True])
        self.assertEqual(list(links), ['pbm-docs-pr:1', 'pbm-docs-pr:2'])
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(result['pr_url'], opened[0]['html_url'])
        self.assertEqual(result['continuation_pr_url'], opened[1]['html_url'])


class Evidence(unittest.TestCase):
    def setUp(self):
        w.PUBLIC_SOURCE_REPOSITORIES.clear()
        w.OMITTED_GITHUB_IDENTIFIERS.clear()

    def verify_public(self, repo):
        w.PUBLIC_SOURCE_REPOSITORIES[repo.lower()] = True
        return True

    def test_canonical_docs_use_the_merged_revision_and_keep_relevant_sections(self):
        repo = w.SOURCE_REPO
        sha = 'a' * 40
        pr_url = f'https://github.com/{repo}/pull/315'
        evidence = {'jira': {'summary': 'Namespace mapping'}, 'implementation_prs': [{
            'repo': repo, 'pr': {'html_url': pr_url, 'merged': True, 'merge_commit_sha': sha,
                                'head': {'sha': 'b' * 40}, 'body': 'See pbm/README.md#namespace-mapping.'},
            'files': [{'filename': 'pbm/README.md'}],
        }]}
        content = ('# PBM\n\n## Unrelated\n' + 'x' * 20_000
                   + '\n## Namespace mapping\nUse explicit names.\n## Recovery\nRead status after start.\n')
        response = {'type': 'file', 'encoding': 'base64', 'content': base64.b64encode(content.encode()).decode()}
        with patch.object(w, 'public_github_repository', side_effect=self.verify_public), \
                patch.object(w, 'api', return_value=response) as request:
            references, unavailable = w.collect_implementation_docs(evidence)
        self.assertFalse(unavailable)
        self.assertIn(f'https://api.github.com/repos/{repo}/contents/pbm/README.md?ref={sha}',
                      [call.args[0] for call in request.call_args_list])
        reference = next(item for item in references if item['path'] == 'pbm/README.md')
        self.assertEqual(reference['url'], f'https://github.com/{repo}/blob/{sha}/pbm/README.md')
        self.assertIn('Read status after start.', reference['content'])
        self.assertNotIn('## Unrelated', reference['content'])

    def test_canonical_evidence_reaches_first_draft_and_audit_repairs_a_gap(self):
        jira_url = w.SITE + '/browse/PBM-403'
        source = 'https://github.com/percona/percona-backup-mongodb/blob/' + 'a' * 40 + '/pbm/README.md'
        api_page, cli_page, usage_page = w.CORE_DOCUMENTATION
        reference = {'url': source, 'content': 'Check status after starting the run.'}
        evidence = {'jira': {'summary': 'Namespace mapping', 'url': jira_url},
                    'implementation_prs': [{'pr': {'html_url': 'https://github.com/percona/percona-backup-mongodb/pull/315'}}]}
        draft = {'blocker': '', 'summary': 'Explain mapping.', 'clarifications': [], 'edits': [
            {'path': api_page, 'old': 'Start here.', 'new': 'Use a database mapping.'}],
            'claims': [{'claim': 'Mapping', 'source': jira_url, 'locator': 'Description'}]}
        corrected = copy.deepcopy(draft)
        corrected['edits'].append({'path': usage_page, 'old': 'Run the command.',
                                   'new': 'Run the command, then check status.'})
        corrected['claims'].append({'claim': 'Check status after starting.', 'source': source, 'locator': 'Recovery'})

        def model(payload, instruction, **kwargs):
            if kwargs.get('schema') is w.COVERAGE_SCHEMA:
                pages = payload['documentation_after_edits']
                self.assertEqual(pages[api_page], 'Use a database mapping.')
                if 'then check status' in pages[usage_page]:
                    return {'gaps': []}
                return {'gaps': [{'path': usage_page, 'source': source, 'quote': reference['content'],
                                  'gap': 'Missing the status check after starting.'}]}
            context = payload.get('sources', payload)
            self.assertEqual(context['implementation_docs'], [reference])
            self.assertTrue(all(path in context['documentation'] for path in w.CORE_DOCUMENTATION))
            self.assertIn(source, context['allowed_claim_sources'])
            return copy.deepcopy(corrected if 'coverage_gaps' in payload else draft)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for path, content in {api_page: 'Start here.', cli_page: 'Flag list.', usage_page: 'Run the command.'}.items():
                file = root / 'docs' / path
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text(content)
            with patch.object(w, 'collect_implementation_docs', return_value=([reference], False)), \
                    patch.object(w, 'command'), patch.object(w, 'build_image'), patch.object(w, 'build_docs'), \
                    patch.object(w, 'validate_changed_markdown') as vale, \
                    patch.object(w, 'model_response', side_effect=model) as calls:
                reviewed, changes = w.draft_and_build({'sha': 'base'}, evidence, root)
        self.assertEqual(calls.call_count, 5)
        self.assertEqual(changes[usage_page], 'Run the command, then check status.')
        self.assertEqual(vale.call_args.args[1], changes)
        self.assertEqual(reviewed['clarifications'], [])

    def test_failed_coverage_check_preserves_draft_and_flags_review(self):
        draft = {'clarifications': [], 'edits': [{'path': 'docs/reference/configuration-options.md', 'old': 'Old.', 'new': 'New.'}]}
        evidence = {'documentation': {}, 'implementation_docs': [{'url': 'https://example.com/readme',
                                                                    'content': 'Source guidance.'}]}
        with patch.object(w, 'coverage_gaps', side_effect=w.Blocked('Unverified quote')) as coverage:
            result = w.review_draft_coverage({}, evidence, draft, set())
        coverage.assert_called_once()
        self.assertEqual(result['edits'], draft['edits'])
        self.assertEqual(result['clarifications'], [w.COVERAGE_REVIEW_QUESTION])

    def test_coverage_repair_preserves_unaffected_draft_text(self):
        path, other = 'docs/reference/configuration-options.md', 'docs/other.md'
        source = 'https://example.com/readme'
        files = {path: 'Old.', other: 'Before.'}
        evidence = {'jira': {}, 'documentation': files,
                    'implementation_docs': [{'url': source, 'content': 'Supported guidance.'}]}
        draft = {'blocker': '', 'summary': 'Update.', 'clarifications': [], 'edits': [
            {'path': path, 'old': 'Old.', 'new': 'Valid first.\n\n### Lone heading\n\nUnsupported claim.\n\nValid last.'},
            {'path': other, 'old': 'Before.', 'new': 'Keep this edit.'}],
            'claims': [{'claim': 'Guidance', 'source': source, 'locator': 'Readme'}]}
        gaps = [
            {'path': path, 'source': 'draft:' + path, 'quote': '### Lone heading',
             'gap': 'Remove the lone heading.'},
            {'path': path, 'source': 'draft:' + path, 'quote': 'Unsupported claim.',
             'gap': 'Remove the unsupported claim.'},
        ]

        def run_repair(new_text, *, other_text='Keep this edit.', reported_gaps=gaps, remaining=None):
            corrected = copy.deepcopy(draft)
            corrected['edits'][0]['new'] = new_text
            corrected['edits'][1]['new'] = other_text
            audit_results = iter([{'gaps': reported_gaps}, {'gaps': remaining or []}])

            def model(payload, instruction, **kwargs):
                if kwargs.get('schema') is w.COVERAGE_SCHEMA:
                    return next(audit_results)
                return copy.deepcopy(corrected)

            with patch.object(w, 'model_response', side_effect=model):
                return w.review_draft_coverage(files, evidence, copy.deepcopy(draft), {source})

        repaired = 'Valid first.\n\nSupported claim.\n\nValid last.'
        result = run_repair(repaired)
        self.assertEqual(result['edits'][0]['new'], repaired)
        self.assertEqual(result['edits'][1], draft['edits'][1])
        self.assertEqual(result['clarifications'], [])

        for kwargs in (
                {'new_text': 'Supported claim.\n\nValid last.'},
                {'new_text': repaired, 'other_text': 'Different edit.'},
                {'new_text': repaired, 'remaining': gaps},
                {'new_text': repaired, 'reported_gaps': [
                    {'path': path, 'source': source, 'quote': 'Supported guidance.',
                     'gap': 'Fix the draft.'}]}):
            with self.subTest(kwargs=kwargs):
                result = run_repair(**kwargs)
                self.assertEqual(result['edits'], draft['edits'])
                self.assertIn(w.COVERAGE_REVIEW_QUESTION, result['clarifications'])

    def test_coverage_repair_rejects_ambiguous_draft_quote(self):
        path = 'docs/reference/configuration-options.md'
        source = 'https://example.com/readme'
        files = {path: 'Old.'}
        evidence = {'jira': {}, 'documentation': files,
                    'implementation_docs': [{'url': source, 'content': 'Guidance.'}]}
        draft = {'blocker': '', 'summary': 'Update.', 'clarifications': [], 'edits': [
            {'path': path, 'old': 'Old.', 'new': 'Repeated. Valid text. Repeated.'}],
            'claims': [{'claim': 'Guidance', 'source': source, 'locator': 'Readme'}]}
        corrected = copy.deepcopy(draft)
        corrected['edits'][0]['new'] = 'Valid text. Repeated.'
        gap = {'path': path, 'source': 'draft:' + path, 'quote': 'Repeated.', 'gap': 'Remove one.'}
        audits = iter([{'gaps': [gap]}, {'gaps': []}])

        def model(payload, instruction, **kwargs):
            return next(audits) if kwargs.get('schema') is w.COVERAGE_SCHEMA else copy.deepcopy(corrected)

        with patch.object(w, 'model_response', side_effect=model):
            result = w.review_draft_coverage(files, evidence, copy.deepcopy(draft), {source})
        self.assertEqual(result['edits'], draft['edits'])
        self.assertIn(w.COVERAGE_REVIEW_QUESTION, result['clarifications'])

    def test_commit_file_pages_follow_next_link_and_verify_commit_sha(self):
        repo = 'percona/percona-backup-mongodb'
        sha = 'abcdef7000000000000000000000000000000000'
        next_url = f'https://api.github.com/repos/{repo}/commits/{sha}?per_page=100&page=2'
        headers = {'Link': f'<{next_url}>; rel="next"'}
        first = {'sha': sha, 'files': [{'filename': 'src/a.go'}]}
        second = {'sha': sha, 'files': [{'filename': 'tests/a_test.go'}]}
        with patch.object(w, 'api', side_effect=[(first, headers), (second, {})]) as request:
            detail, files = w.github_commit_file_pages(repo, sha[:7])
        self.assertEqual(detail, second)
        self.assertEqual([file['filename'] for file in files], ['src/a.go', 'tests/a_test.go'])
        self.assertEqual(request.call_count, 2)

    def test_commit_file_pages_reject_a_mismatched_second_page(self):
        repo = 'percona/percona-backup-mongodb'
        sha = 'abcdef7000000000000000000000000000000000'
        next_url = f'https://api.github.com/repos/{repo}/commits/{sha}?per_page=100&page=2'
        with patch.object(w, 'api', side_effect=[
                ({'sha': sha, 'files': []}, {'Link': f'<{next_url}>; rel="next"'}),
                ({'sha': '1111111000000000000000000000000000000000', 'files': []}, {})]):
            with self.assertRaisesRegex(w.Blocked, 'different commit'):
                w.github_commit_file_pages(repo, sha)

    def test_public_visibility_check_does_not_use_source_token(self):
        w.PUBLIC_SOURCE_REPOSITORIES.clear()
        with patch.dict(os.environ, {'PBM_SOURCE_TOKEN': 'read-token'}), \
                patch.object(w, 'api', return_value={'private': True}) as request:
            self.assertFalse(w.public_github_repository('percona/private-product'))
        self.assertEqual(request.call_args.args[1], '')

    def test_missing_commit_patch_is_a_gap_not_complete_evidence(self):
        commit = {'repository': 'percona/percona-backup-mongodb', 'sha': 'abcdef7',
                  'url': 'https://github.com/percona/percona-backup-mongodb/commit/abcdef7'}
        detail = {'sha': 'abcdef7000000000000000000000000000000000',
                  'commit': {'message': 'Change'},
                  'files': [{'filename': 'src/a.go', 'status': 'modified',
                             'additions': 1, 'deletions': 1}]}
        with patch.object(w, 'public_github_repository', side_effect=self.verify_public), \
                patch.object(w, 'api', return_value=(detail, {})):
            enriched, gaps, excluded_docs = w.development_commit_details([commit])
        self.assertEqual(excluded_docs, 0)
        self.assertFalse(enriched[0]['details_available'])
        self.assertNotIn('patch', enriched[0]['files'][0])
        self.assertEqual(enriched[0]['files'][0]['evidence_status'], 'missing_patch')
        self.assertEqual(len(gaps), 1)

    def test_pr_covered_commits_keep_messages_and_uncovered_backport_keeps_patch(self):
        repo = 'percona/percona-backup-mongodb'
        covered_sha = 'abcdef7' + '0' * 33
        backport_sha = 'abcdef7' + '1' * 33
        pr_url = f'https://github.com/{repo}/pull/302'
        prs = [{'repo': repo, 'pr': {'html_url': pr_url}, 'commits': [
            {'sha': covered_sha, 'message': 'Explain checkpoint default'}]}]
        commits = [{'repository': repo, 'sha': sha[:7], 'url': f'https://github.com/{repo}/commit/{sha}',
                    'message': 'Jira commit message'} for sha in (covered_sha[:7], backport_sha)]
        diff = '@@ -1 +1 @@\n-old\n+new'
        files = [{'filename': 'src/release.go', 'status': 'modified',
                  'additions': 1, 'deletions': 1, 'patch': diff}]
        with patch.object(w, 'public_github_repository', side_effect=self.verify_public), \
                patch.object(w, 'github_commit_file_pages', return_value=(
                    {'sha': backport_sha, 'commit': {'message': 'Backport checkpoint fix'}}, files)) as fetch:
            enriched, gaps, _ = w.development_commit_details(commits, prs)
        fetch.assert_called_once_with(repo, backport_sha)
        self.assertEqual(enriched[0]['represented_by_prs'], [pr_url])
        self.assertEqual(enriched[0]['message'], 'Explain checkpoint default')
        self.assertNotIn('files', enriched[0])
        self.assertEqual(enriched[1]['message'], 'Backport checkpoint fix')
        self.assertEqual(enriched[1]['files'][0]['patch'], diff)
        self.assertEqual(gaps, [])

    def test_administrative_commit_keeps_message_and_omits_patch(self):
        repo = 'percona/percona-backup-mongodb'
        sha = 'abcdef7' + '0' * 33
        commit = {'repository': repo, 'sha': sha, 'url': f'https://github.com/{repo}/commit/{sha}',
                  'message': 'Update code owners'}
        file = {'filename': '.github/CODEOWNERS', 'status': 'modified', 'additions': 1, 'deletions': 1}
        with patch.object(w, 'public_github_repository', side_effect=self.verify_public), \
                patch.object(w, 'github_commit_file_pages', return_value=({'sha': sha}, [file])):
            enriched, gaps, _ = w.development_commit_details([commit])
        self.assertEqual(enriched[0]['message'], 'Update code owners')
        self.assertTrue(enriched[0]['administrative_files_only'])
        self.assertNotIn('files', enriched[0])
        self.assertEqual(gaps, [])

    def test_commit_file_api_cap_without_next_page_is_incomplete(self):
        repo = 'percona/percona-backup-mongodb'
        sha = 'abcdef7000000000000000000000000000000000'
        page = {'sha': sha, 'files': [{'filename': f'file-{index}.go'} for index in range(300)]}
        with patch.object(w, 'api', return_value=(page, {})):
            with self.assertRaisesRegex(w.Blocked, 'API file cap'):
                w.github_commit_file_pages(repo, sha)

    def test_documentation_only_commit_cannot_bypass_implementation_guard(self):
        docs_commit = {'repository': 'percona/pbm-docs', 'repository_supported': True,
                       'sha': 'abcdef7', 'url': 'https://github.com/percona/pbm-docs/commit/abcdef7'}
        info = {'issue': {'id': '436', 'key': 'PBM-436', 'fields': {
            'summary': 'User-facing feature', 'description': None,
            'customfield_10000': '{"repository":{"overall":{"count":1}}}'}},
            'release': '1.2.0', 'base': '1.2.0'}
        with patch.object(w, 'paged_jira', return_value=[]), patch.object(w, 'jira', return_value=[]), \
                patch.object(w, 'development_commits', return_value=[docs_commit]), \
                patch.object(w, 'api') as api:
            with self.assertRaisesRegex(w.Blocked, 'No implementation PR'):
                w.collect_sources(info)
            api.assert_not_called()

    def test_private_pr_identifiers_are_omitted_from_public_evidence(self):
        private_url = 'https://github.com/percona/private-product/pull/73'
        public_url = 'https://github.com/percona/percona-backup-mongodb/pull/302'
        info = {'issue': {'key': 'PBM-436', 'fields': {
            'summary': 'User-facing feature',
            'description': f'{private_url} percona/private-product#73 {public_url}'}},
            'release': '1.2.0', 'base': '1.2.0'}

        def visibility(repo):
            value = repo == 'percona/percona-backup-mongodb'
            w.PUBLIC_SOURCE_REPOSITORIES[repo] = value
            return value

        evidence = {'repo': 'percona/percona-backup-mongodb',
                    'pr': {'html_url': public_url, 'title': 'Public feature', 'body': ''},
                    'files': [], 'commits': [], 'discussion': [], 'reviews': [], 'inline_comments': []}
        with patch.object(w, 'paged_jira', return_value=[]), patch.object(w, 'jira', return_value=[]), \
                patch.object(w, 'public_github_repository', side_effect=visibility), \
                patch.object(w, 'implementation_pr_evidence', return_value=(evidence, False)):
            result = w.collect_sources(info)
        serialized = json.dumps(result)
        self.assertNotIn('private-product', serialized)
        self.assertNotIn(private_url, serialized)
        self.assertNotIn('#73', serialized)
        self.assertIn(public_url, serialized)
        self.assertEqual(result['development_pr_gap'], [
            'The worker could not verify some linked PR sources. Please provide approved public evidence if they change behavior in this draft.'])

    def test_upstream_links_preserve_parentheses_and_prioritize_jira(self):
        jira_url = 'https://docs.percona.com/platform/guide(topic).html'
        comment_url = 'https://docs.python.org/3/library/pathlib.html'
        pr_url = 'https://docs.docker.com/reference/containers/example/'
        patch_only = 'https://docs.python.org/3/library/must-not-be-read.html'
        issue = {'fields': {'description': f'[Guide]({jira_url})'},
                 '_source_comments': [{'body': comment_url}],
                 '_source_remotelinks': []}
        prs = [{'pr': {'title': 'Feature', 'body': pr_url}, 'discussion': [], 'reviews': [],
                'inline_comments': [],
                'files': [{'patch': patch_only}]}]

        def fetch(url, **kwargs):
            return {'url': url, 'available': True, 'content': 'source'}

        with patch.object(w, 'public_upstream_reference', side_effect=fetch):
            refs = w.collect_upstream_references(issue, prs)
        self.assertEqual([ref['url'] for ref in refs], [jira_url, comment_url, pr_url])

    def test_github_pages_are_not_approved_upstream_documentation(self):
        parts = w.urlsplit('https://github.com/percona/product/blob/main/docs/setup.md')
        self.assertFalse(w.approved_upstream_url(parts))
        self.assertEqual(w.public_upstream_reference(
            'https://github.com/percona/product/blob/main/docs/setup.md')['status'], 'host_not_approved')

    def test_live_pbm_manual_is_not_used_for_release_specific_claims(self):
        url = 'https://docs.percona.com/pbm/install.html'
        self.assertEqual(w.public_upstream_reference(url)['status'], 'product_manual_uses_release_checkout')

    def test_malformed_upstream_html_becomes_unavailable_reference(self):
        class Response:
            headers = {'Content-Type': 'text/html'}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, size):
                return b'<html>broken'

        class Opener:
            def open(self, *args, **kwargs):
                return Response()

        class BrokenParser:
            def feed(self, text):
                raise ValueError('malformed document')

        with patch.object(w, 'build_opener', return_value=Opener()), \
                patch.object(w, 'ReferenceText', BrokenParser):
            ref = w.public_upstream_reference('https://docs.python.org/3/library/pathlib.html')
        self.assertEqual(ref['status'], 'malformed_html')
        self.assertFalse(ref['available'])

    def test_budget_trim_removes_source_from_citation_allowlist(self):
        url = 'https://docs.python.org/3/library/pathlib.html'
        evidence = {'upstream_references': [{'url': url, 'available': True, 'content': 'x' * 500_100}]}
        allowed = {url, 'https://perconadev.atlassian.net/browse/PBM-436'}
        w.trim_optional_upstream_content(evidence, allowed)
        ref = evidence['upstream_references'][0]
        self.assertNotIn('content', ref)
        self.assertEqual(ref['status'], 'content_budget_exceeded')
        self.assertNotIn(url, allowed)

    def test_continuation_uses_only_new_verified_findings_and_preserves_first_draft(self):
        source = 'https://github.com/percona/percona-backup-mongodb/pull/302'
        path = 'docs/resume.md'
        first = {'edits': [{'path': path, 'old': 'Setup steps.', 'new': 'New setup.'}],
                 'claims': [{'source': source, 'locator': 'setup.go', 'claim': 'Setup'}]}
        remaining = [{'pr': {'html_url': source}, 'research_findings': [
            {'locator': 'setup.go', 'finding': 'Setup', 'quote': 'setup'},
            {'locator': 'resume.go', 'finding': 'Resume', 'quote': 'checkpoint'}]}]
        evidence = {'jira': {'summary': 'Resume operations'}, 'documentation': {}}
        files = {path: '# Resume\n\nNew setup.\n\nResume steps.'}
        proposal = {'blocker': '', 'claims': [{'source': source, 'locator': 'resume.go', 'claim': 'Resume'}],
                    'edits': [{'path': path, 'old': 'Resume steps.', 'new': 'Resume from a checkpoint.'}]}
        with patch.object(w, 'validated_model_response', return_value=proposal) as model:
            _, changes = w.draft_continuation(files, evidence, remaining, first)
        self.assertIn('New setup.\n\nResume from a checkpoint.', changes[path])
        context = model.call_args_list[0].args[1]
        self.assertEqual(context['documentation'][path], files[path])
        self.assertEqual([f['locator'] for f in context['implementation_prs'][0]['research_findings']], ['resume.go'])
        proposal['edits'][0]['old'] = 'New setup.'
        with patch.object(w, 'validated_model_response', return_value=proposal), \
                self.assertRaisesRegex(w.Blocked, 'preserve the first draft'):
            w.draft_continuation(files, evidence, remaining, first)
        remaining[0]['research_findings'].pop()
        with patch.object(w, 'validated_model_response') as model:
            self.assertIsNone(w.draft_continuation(files, evidence, remaining, first))
            model.assert_not_called()

    def test_first_draft_budget_retains_overflow_findings_for_the_continuation(self):
        source = 'https://github.com/percona/percona-backup-mongodb/pull/302'
        evidence = {'jira': {'summary': 'Resume'}, 'implementation_prs': [
            {'pr': {'html_url': source}, 'files': [{'patch': 'x' * 10_000}]}]}
        findings = [{'locator': f'resume.go:{i}', 'finding': f'Finding {i}', 'quote': 'Exact evidence. ' * 20}
                    for i in range(40)]
        remaining = []

        def summarize(context):
            context['implementation_prs'] = [{'pr': {'html_url': source}, 'research_findings': findings}]
            return False

        with patch.object(w, 'MAX_MODEL_INPUT_CHARS', 10_000), \
                patch.object(w, 'summarize_implementation', side_effect=summarize):
            self.assertTrue(w.fit_draft_context(evidence, {source}, remaining))
        first = evidence['implementation_prs'][0]['research_findings']
        self.assertTrue(first)
        self.assertEqual(remaining[0]['pr']['html_url'], source)
        self.assertEqual(first + remaining[0]['research_findings'], findings)

    def test_oversized_implementation_reaches_build_with_source_and_review_question(self):
        jira_url = w.SITE + '/browse/PBM-232'
        pr_url = 'https://github.com/percona/percona-backup-mongodb/pull/302'
        evidence = {'jira': {'url': jira_url, 'summary': 'Resume checkpoint synchronization'},
                    'implementation_prs': [{'pr': {'html_url': pr_url, 'merged': True,
                                                   'base': {'ref': '1.2.0'}},
                                            'files': [{'filename': 'resume.go', 'patch':
                                                       'resume from checkpoint\n' + 'x' * 510_000}]}]}
        proposal = {'blocker': '', 'summary': 'Explain resume behavior.', 'clarifications': [],
                    'edits': [{'path': 'docs/resume.md', 'old': 'Old.', 'new': 'Resume from a checkpoint.'}],
                    'claims': [{'claim': 'Resume uses a checkpoint', 'source': pr_url, 'locator': 'resume.go'}]}
        batch_calls = []
        draft_calls = []
        audit_calls = []

        def model(payload, instruction, **kwargs):
            self.assertLessEqual(len(json.dumps(payload)), w.MAX_MODEL_INPUT_CHARS)
            if kwargs.get('schema') is w.RESEARCH_SCHEMA:
                batch_calls.append(payload)
                findings = []
                if any('resume from checkpoint' in row['content'] for row in payload['records']):
                    findings = [{'finding': 'Resume uses a checkpoint', 'locator': 'resume.go',
                                 'quote': 'resume from checkpoint'},
                                {'finding': 'Unverified behavior', 'locator': 'resume.go',
                                 'quote': 'not in the source'}]
                return {'findings': findings}
            if kwargs.get('schema') is w.COVERAGE_SCHEMA:
                audit_calls.append(payload)
                return {'gaps': []}
            context = payload.get('sources', payload)
            draft_calls.append(context)
            self.assertEqual(context['documentation']['docs/resume.md'], '# Resume checkpoint\n\nOld.')
            self.assertIn('docs/unrelated.md', context['documentation_index'])
            self.assertNotIn('docs/unrelated.md', context['documentation'])
            self.assertEqual(context['implementation_prs'][0]['pr']['html_url'], pr_url)
            self.assertEqual(context['implementation_prs'][0]['research_findings'], [
                {'finding': 'Resume uses a checkpoint', 'locator': 'resume.go', 'quote': 'resume from checkpoint'}])
            return copy.deepcopy(proposal)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            docs = root / 'docs/docs'
            docs.mkdir(parents=True)
            (docs / 'resume.md').write_text('# Resume checkpoint\n\nOld.')
            (docs / 'unrelated.md').write_text('# Unrelated\n' + 'z' * 90_000)
            with patch.object(w, 'command'), patch.object(w, 'build_image'), patch.object(w, 'build_docs') as build, \
                    patch.object(w, 'validate_changed_markdown'), patch.object(w, 'model_response', side_effect=model), \
                    patch.object(w, 'job_summary') as summary:
                reviewed, changes = w.draft_and_build({'sha': 'base'}, evidence, root)
        self.assertGreater(len(batch_calls), 1)
        self.assertEqual(len(draft_calls), 2)
        self.assertEqual(len(audit_calls), 1)
        self.assertEqual(audit_calls[0]['implementation_sources'][0]['source_findings'], [
            {'finding': 'Resume uses a checkpoint', 'locator': 'resume.go', 'quote': 'resume from checkpoint'}])
        summary.assert_any_call('Canonical coverage check found no verified gaps in the draft.')
        self.assertEqual(build.call_count, 2)
        self.assertIn(w.BUDGET_REVIEW_QUESTION, reviewed['clarifications'])
        self.assertIn(w.COVERAGE_REVIEW_QUESTION, reviewed['clarifications'])
        self.assertEqual(changes, {'docs/resume.md': '# Resume checkpoint\n\nResume from a checkpoint.'})
        self.assertIn('patch', evidence['implementation_prs'][0]['files'][0])

    def test_invalid_proposal_correction_uses_trimmed_evidence_and_sources(self):
        url = 'https://docs.python.org/3/library/pathlib.html'
        jira_url = 'https://perconadev.atlassian.net/browse/PBM-436'
        evidence = {'jira': {'url': jira_url}, 'allowed_claim_sources': [jira_url, url],
                    'upstream_references': [{'url': url, 'available': True, 'content': 'x' * 500_100}]}
        allowed = {jira_url, url}
        invalid = {'blocker': '', 'summary': 'Draft', 'edits': [
            {'path': 'docs/start.md', 'old': 'Old.', 'new': 'New.'}],
            'claims': [{'claim': 'Feature', 'source': url, 'locator': 'Page'}],
            'clarifications': []}
        corrected = copy.deepcopy(invalid)
        corrected['claims'][0]['source'] = jira_url

        def model_response(payload, *args, **kwargs):
            if isinstance(payload, dict) and 'invalid_proposal' in payload:
                ref = payload['evidence']['upstream_references'][0]
                self.assertEqual(ref['status'], 'content_budget_exceeded')
                self.assertNotIn(url, payload['evidence']['allowed_claim_sources'])
                self.assertNotIn(url, allowed)
                return corrected
            return invalid

        with patch.object(w, 'model_response', side_effect=model_response):
            result = w.validated_model_response({'docs/start.md': 'Old.'}, evidence, allowed, 'Draft')
        self.assertEqual(result, corrected)

    def test_identical_commit_patch_is_removed_only_when_already_in_pr(self):
        patch_text = '@@ -1 +1 @@\n-old\n+new'
        prs = [{'repo': 'percona/percona-backup-mongodb', 'files': [
            {'filename': 'src/a.go', 'patch': patch_text}]}]
        commits = [{'repository': 'percona/percona-backup-mongodb', 'sha': 'abcdef7',
                    'files': [{'filename': 'src/a.go', 'patch': patch_text},
                              {'filename': 'src/b.go', 'patch': patch_text}]}]
        result = w.deduplicate_commit_patches(prs, commits)
        self.assertNotIn('patch', result[0]['files'][0])
        self.assertTrue(result[0]['files'][0]['patch_represented_by_pr'])
        self.assertEqual(result[0]['files'][1]['patch'], patch_text)

    def test_commit_uses_ticket_fix_version_unless_source_targets_another_release(self):
        commit_sha = 'abcdef7'
        prs = [
            {'repo': 'percona/percona-backup-mongodb',
             'pr': {'merged': True, 'base': {'ref': '1.2.0'}},
             'commits': [{'sha': 'abcdef7000000000000000000000000000000000'}]},
            {'repo': 'percona/percona-backup-mongodb',
             'pr': {'merged': True, 'base': {'ref': 'main'}},
             'commits': [{'sha': '1234567000000000000000000000000000000000'}]},
            {'repo': 'percona/other-repo',
             'pr': {'merged': True, 'base': {'ref': '1.1.0'}},
             'commits': [{'sha': '7654321000000000000000000000000000000000'}]},
        ]
        commits = [{'repository': 'percona/percona-backup-mongodb', 'sha': commit_sha},
                   {'repository': 'percona/percona-backup-mongodb', 'sha': '1234567'},
                   {'repository': 'percona/other-repo', 'sha': '7654321'}]
        result = w.mark_commit_release_applicability(prs, commits, '1.2.0')
        self.assertEqual(result[0]['release_applicability'], 'verified_by_merged_release_pr')
        self.assertEqual(result[1]['release_applicability'], 'assumed_for_ticket_fix_version')
        self.assertEqual(result[2]['release_applicability'], 'explicitly_other_release')

    def test_ticket_requirements_and_comment_context_are_model_evidence(self):
        url = 'https://github.com/percona/percona-backup-mongodb/pull/302'
        description = {'type': 'doc', 'content': [{'type': 'text', 'text': 'Acceptance criteria: ' + url}]}
        comment_body = {'type': 'doc', 'content': [{'type': 'text', 'text': 'User-facing limit'}]}
        info = {'issue': {'key': 'PBM-436', 'fields': {
            'summary': 'User-facing feature', 'description': description,
            'assignee': {'emailAddress': 'private@example.com'}}}, 'release': '1.2.0', 'base': '1.2.0'}
        pr = {'html_url': url, 'head': {'sha': 'head'}, 'base': {'sha': 'base'},
              'state': 'closed', 'merged': True, 'changed_files': 1}
        file = {'additions': 1, 'deletions': 1, 'patch': '@@ -1 +1 @@\n-old\n+new'}
        with patch.object(w, 'paged_jira', return_value=[{
                'id': '123', 'body': comment_body, 'created': '2026-12-06T14:30:00.000+0000',
                'author': {'displayName': 'Engineer', 'emailAddress': 'private@example.com'}}]), \
                patch.object(w, 'jira', return_value=[{'object': {'url': url, 'title': 'private link metadata'}}]), \
                patch.object(w, 'public_github_repository', side_effect=self.verify_public), \
                patch.object(w, 'gh', return_value=pr), \
                patch.object(w, 'gh_pages', side_effect=[[file], [], [], [], []]):
            result = w.collect_sources(info)
        self.assertEqual(result['jira'], {'key': 'PBM-436', 'url': w.SITE + '/browse/PBM-436',
            'summary': 'User-facing feature', 'description': description,
            'comments': [{'id': '123', 'author': 'Engineer',
                          'created': '2026-12-06T14:30:00.000+0000', 'body': comment_body}]})
        self.assertNotIn('private@example.com', json.dumps(result))
        self.assertNotIn('private link metadata', json.dumps(result))

    def test_linked_docs_and_build_prs_have_correct_implementation_count(self):
        code_urls = [
            'https://github.com/percona/percona-backup-mongodb/pull/302',
            'https://github.com/percona/percona-backup-mongodb/pull/314',
            'https://github.com/Percona-Lab/jenkins-pipelines/pull/4741',
        ]
        docs_url = 'https://github.com/percona/pbm-docs/pull/129'
        info = {'issue': {'id': '436', 'key': 'PBM-436', 'fields': {
            'summary': 'User-facing feature',
            'description': 'Implementation: ' + ' '.join(code_urls + [docs_url]),
            'customfield_10000': (
                '{"pullrequest":{"overall":{"count":4}},'
                '"repository":{"overall":{"count":1}}}') }},
            'release': '1.2.0', 'base': '1.2.0'}
        prs = {url.rsplit('/', 1)[-1]: {
            'html_url': url, 'head': {'sha': 'head'}, 'base': {'sha': 'base', 'ref': '1.2.0'},
            'state': 'closed', 'merged': True, 'changed_files': 0,
        } for url in code_urls}
        refs = {
            ('percona/percona-backup-mongodb', '302'),
            ('percona/percona-backup-mongodb', '314'),
            ('percona-lab/jenkins-pipelines', '4741'),
            ('percona/pbm-docs', '129'),
        }
        commit = {'repository': 'percona-lab/jenkins-pipelines', 'repository_supported': True,
                  'sha': 'abcdef7', 'message': 'Add Ubuntu 26.04 package builds',
                  'url': 'https://github.com/Percona-Lab/jenkins-pipelines/commit/abcdef7',
                  'files': ['Jenkinsfile']}
        commit_detail = {
            'sha': 'abcdef7000000000000000000000000000000000',
            'html_url': commit['url'],
            'commit': {'message': 'Add Ubuntu 26.04 package builds'},
            'files': [{'filename': 'Jenkinsfile', 'status': 'modified', 'additions': 4,
                       'deletions': 1, 'patch': '@@ -1 +1,4 @@\n-old\n+new1\n+new2\n+new3\n+new4'}],
        }

        def get_pr(path, *args, **kwargs):
            if path.startswith('commits/'):
                return copy.deepcopy(commit_detail)
            number = path.split('/')[1]
            return copy.deepcopy(prs[number])

        with patch.object(w, 'paged_jira', return_value=[]), \
                patch.object(w, 'jira', return_value=[]), \
                patch.object(w, 'development_pull_request_refs', return_value=refs), \
                patch.object(w, 'development_commits', return_value=[commit]), \
                patch.object(w, 'public_github_repository', side_effect=self.verify_public), \
                patch.object(w, 'api', return_value=(copy.deepcopy(commit_detail), {})), \
                patch.object(w, 'gh', side_effect=get_pr), \
                patch.object(w, 'gh_pages', return_value=[]):
            result = w.collect_sources(info)

        self.assertEqual(set(result['implementation_pr_urls']), set(code_urls))
        self.assertEqual(result['development_pr_summary']['reported_count'], 4)
        self.assertEqual(result['development_pr_summary']['development_panel_resolved_count'], 4)
        self.assertEqual(result['development_pr_summary']['excluded_documentation_pr_count'], 1)
        self.assertEqual(result['development_pr_summary']['expected_implementation_count'], 3)
        self.assertTrue(result['development_commits'][0]['details_available'])
        self.assertEqual(result['development_commits'][0]['files'][0]['filename'], 'Jenkinsfile')
        self.assertEqual(result['development_commits'][0]['files'][0]['patch'],
                         '@@ -1 +1,4 @@\n-old\n+new1\n+new2\n+new3\n+new4')
        self.assertEqual(result['unavailable_development_commit_details'], [])
        self.assertEqual(result['development_commits'][0]['release_applicability'],
                         'assumed_for_ticket_fix_version')
        self.assertEqual(result['development_pr_gap'], [])

    def test_development_panel_reads_percona_lab_pull_requests_and_commits(self):
        pr_url = 'https://github.com/Percona-Lab/jenkins-pipelines/pull/4741'
        commit_url = 'https://github.com/Percona-Lab/jenkins-pipelines/commit/abcdef7'
        pull_request_detail = [{'pullRequests': [{'url': pr_url}]}]
        commit_detail = [{'repositories': [{'url': 'https://github.com/Percona-Lab/jenkins-pipelines',
            'commits': [{'id': 'abcdef7', 'message': 'Add Ubuntu package build', 'url': commit_url,
                        'authorTimestamp': '2026-12-03T12:00:00Z', 'files': ['Jenkinsfile']}]}]}]
        with patch.object(w, 'development_detail', side_effect=[pull_request_detail, commit_detail]):
            refs = w.development_pull_request_refs('436')
            commits = w.development_commits('436')
        self.assertEqual(refs, {('percona-lab/jenkins-pipelines', '4741')})
        self.assertEqual(commits[0]['repository'], 'percona-lab/jenkins-pipelines')
        self.assertTrue(commits[0]['repository_supported'])
        self.assertEqual(commits[0]['url'], commit_url)
        api_commit = {'sha': 'abcdef7000000000000000000000000000000000',
                      'commit': {'message': 'Add Ubuntu package build'},
                      'files': [{'filename': 'Jenkinsfile', 'status': 'modified',
                                 'additions': 1, 'deletions': 1,
                                 'patch': '@@ -1 +1 @@\n-old\n+new'}]}
        with patch.object(w, 'public_github_repository', side_effect=self.verify_public), \
                patch.object(w, 'api', return_value=(api_commit, {})) as github:
            enriched, gaps, excluded_docs = w.development_commit_details(commits)
        self.assertEqual(excluded_docs, 0)
        self.assertEqual(github.call_args.args[0],
                         'https://api.github.com/repos/percona-lab/jenkins-pipelines/commits/abcdef7?per_page=100&page=1')
        self.assertTrue(enriched[0]['details_available'])
        self.assertEqual(enriched[0]['files'][0]['filename'], 'Jenkinsfile')
        self.assertEqual(gaps, [])

    def test_unavailable_linked_pr_becomes_a_review_gap(self):
        pr_url = 'https://github.com/Percona-Lab/jenkins-pipelines/pull/4741'
        info = {'issue': {'key': 'PBM-436', 'fields': {
            'summary': 'User-facing feature', 'description': 'Implementation: ' + pr_url}},
            'release': '1.2.0', 'base': '1.2.0'}
        with patch.object(w, 'paged_jira', return_value=[]), \
                patch.object(w, 'jira', return_value=[]), \
                patch.object(w, 'public_github_repository', side_effect=self.verify_public), \
                patch.object(w, 'gh', side_effect=w.Blocked('GitHub access denied')):
            result = w.collect_sources(info)
        self.assertEqual(result['unavailable_source_pr_details'], [
            'https://github.com/percona-lab/jenkins-pipelines/pull/4741'])
        self.assertEqual(result['development_pr_gap'], [
            'The worker could not retrieve full details for 1 linked PRs. Please provide public evidence for any change that affects this draft.'])

    def test_ticket_claim_is_allowed_in_both_model_passes(self):
        url = w.SITE + '/browse/PBM-436'
        commit_url = 'https://github.com/percona/percona-backup-mongodb/commit/abcdef7'
        unavailable_url = 'https://github.com/percona/percona-backup-mongodb/commit/1234567'
        evidence = {'jira': {'url': url, 'description': 'User intent'}, 'implementation_prs': []}
        evidence['development_commits'] = [{'url': commit_url, 'details_available': True,
                                            'release_applicability': 'unverified'},
                                           {'url': unavailable_url, 'details_available': False}]
        proposal = {'blocker': '', 'edits': [{'path': 'docs/start.md', 'old': 'Old.', 'new': 'New.'}],
                    'claims': [{'claim': 'Intent', 'source': url, 'locator': 'Description: acceptance criteria'}]}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'docs/docs').mkdir(parents=True)
            (root / 'docs/docs/start.md').write_text('Old.')
            with patch.object(w, 'command'), patch.object(w, 'build_image'), patch.object(w, 'build_docs'), \
                    patch.object(w, 'validate_changed_markdown'), \
                    patch.object(w, 'model_response', return_value=proposal) as model:
                w.draft_and_build({'sha': 'base'}, evidence, root)
            self.assertEqual(model.call_count, 2)
            for payload in [model.call_args_list[0].args[0], model.call_args_list[1].args[0]['sources']]:
                self.assertEqual(payload['jira']['description'], 'User intent')
                self.assertIn(url, payload['allowed_claim_sources'])
                self.assertIn(commit_url, payload['allowed_claim_sources'])
                self.assertNotIn(unavailable_url, payload['allowed_claim_sources'])

    def test_commits_tab_timeout_does_not_discard_complete_pr_evidence(self):
        pr_url = 'https://github.com/percona/percona-backup-mongodb/pull/302'
        info = {'issue': {'id': '436', 'key': 'PBM-436', 'fields': {
            'summary': 'Feature', 'description': pr_url,
            'customfield_10000': '{"pullrequest":{"overall":{"count":1}},'
                                 '"repository":{"overall":{"count":1}}}'}},
            'release': '1.2.0', 'base': '1.2.0'}
        pr_evidence = {'repo': 'percona/percona-backup-mongodb',
                       'pr': {'html_url': pr_url, 'title': 'Feature', 'body': ''},
                       'files': [], 'commits': [], 'discussion': [], 'reviews': [], 'inline_comments': []}
        with patch.object(w, 'paged_jira', return_value=[]), patch.object(w, 'jira', return_value=[]), \
                patch.object(w, 'development_pull_request_refs', return_value={
                    ('percona/percona-backup-mongodb', '302')}), \
                patch.object(w, 'development_commits', side_effect=OSError('temporary timeout')), \
                patch.object(w, 'public_github_repository', side_effect=self.verify_public), \
                patch.object(w, 'implementation_pr_evidence', return_value=(pr_evidence, False)):
            result = w.collect_sources(info)
        self.assertEqual(len(result['implementation_prs']), 1)
        self.assertEqual(result['development_pr_gap'], [
            'The worker could not verify the full Jira commit list. Please identify any missing commit that changes behavior in this draft.'])


class EditorialPolicy(unittest.TestCase):
    def alert(self, line, severity='error', span=(1, 5)):
        return ('docs/start.md', line, span, 'Google.Test', severity, 'Use another word', 'draft text')

    def validate(self, old, new, baseline, updated):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'docs').mkdir()
            (root / 'docs/start.md').write_text(old)
            with patch.object(w, 'vale_alerts', side_effect=[baseline, updated]), \
                    patch.object(w, 'command') as command, patch.object(w, 'job_summary') as summary:
                try:
                    w.validate_changed_markdown(root, {'docs/start.md': new})
                finally:
                    command.assert_not_called()  # In particular, no rule-download/sync step.
                    self.summary = summary.call_args.args[0]

    def test_reports_warnings_and_suggestions_without_blocking(self):
        self.validate('Old.', 'New.', [], [self.alert(1, 'warning'), self.alert(1, 'suggestion')])
        self.assertIn('New alerts: 2; blocking errors: 0', self.summary)
        self.assertNotIn('draft text', self.summary)

    def test_new_errors_block(self):
        with self.assertRaisesRegex(w.Blocked, 'error-level'):
            self.validate('Old.', 'New.', [], [self.alert(1)])

    def test_removed_alert_cannot_cancel_identical_alert_elsewhere(self):
        with self.assertRaises(w.Blocked):
            self.validate('Bad old text.\nClean old text.', 'Clean revised text.\nBad revised text.',
                          [self.alert(1)], [self.alert(2)])

    def test_baseline_alert_survives_unchanged_line_shift(self):
        self.validate('Bad baseline.\nKeep.', 'New introduction.\nBad baseline.\nKeep.',
                      [self.alert(1)], [self.alert(2)])
        self.assertIn('New alerts: 0', self.summary)

    def test_new_span_on_same_line_cannot_cancel_removed_alert(self):
        with self.assertRaises(w.Blocked):
            self.validate('Bad baseline.', 'Bad baseline.', [self.alert(1)], [self.alert(1, span=(9, 13))])

    def test_vale_parser_preserves_locations(self):
        response = type('Response', (), {'returncode': 0, 'stdout': json.dumps({
            'docs/start.md': [{'Line': 7, 'Span': [3, 8], 'Check': 'Google.Test',
                               'Severity': 'error', 'Message': 'message', 'Match': 'match'}]})})()
        with patch.object(w.subprocess, 'run', return_value=response):
            alerts = w.vale_alerts(Path('/tmp/checkout'), ['docs/start.md'])
        self.assertEqual(alerts[0][:3], ('docs/start.md', 7, (3, 8)))


class PersistedState(FixtureState):
    def __init__(self):
        super().__init__()
        self.saved_data = copy.deepcopy(self.data)

    def save(self):
        super().save()
        self.saved_data = copy.deepcopy(self.data)


class Recovery(unittest.TestCase):
    def setUp(self):
        self.state = PersistedState()
        self.info = {'issue': {'key': 'PBM-436'}, 'sha': 'base', 'base': '1.2.0', 'release': '1.2.0'}
        self.pr = {'number': 42, 'html_url': 'https://github.com/percona/pbm-docs/pull/42'}
        self.lock = 'automation/pbm-lock-pbm-436'

    def process_context(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(os.environ, {**PILOT_CONFIG, 'PBM_DOCS_PILOT_ENABLED': 'true',
            'OPENAI_API_KEY': 'key', 'PBM_DOCS_MODEL': 'model'}))
        stack.enter_context(patch.object(w, 'ensure_state_branch'))
        stack.enter_context(patch.object(w, 'State', return_value=self.state))
        self.verify = stack.enter_context(patch.object(w, 'verify', return_value=self.info))
        stack.enter_context(patch.object(w, 'acquire_ticket_lock', return_value='owner'))
        self.release = stack.enter_context(patch.object(w, 'release_lock'))
        self.lookup = stack.enter_context(patch.object(w, 'existing_pr', return_value=self.pr))
        stack.enter_context(patch.object(w, 'verify_open_draft', side_effect=lambda pr, *a, **kw: pr))
        stack.enter_context(patch.object(w, 'followups'))
        self.notify = stack.enter_context(patch.object(w, 'notify'))
        self.summary = stack.enter_context(patch.object(w, 'job_summary'))

    def test_completed_replay_is_noop_when_new_event_owns_lock(self):
        self.process_context()
        self.state.data.update(status='completed', lock=self.lock, lock_sha='old-owner')
        self.release.side_effect = lambda *a, **kw: release(*a, **kw)
        with patch.object(w, 'current_lock_sha', return_value='new-owner'), patch.object(w, 'gh') as github:
            result = w.process(event())
        self.assertEqual(result['status'], 'completed')
        github.assert_not_called()
        self.verify.assert_not_called()
        self.notify.assert_not_called()

    def test_completed_replay_releases_owned_lock(self):
        self.process_context()
        self.state.data.update(status='completed', lock=self.lock, lock_sha='owner')
        self.assertEqual(w.process(event())['status'], 'completed')
        self.release.assert_called_once_with(self.lock, 'owner', missing_owner_ok=True)
        self.verify.assert_not_called()

    def test_unconfirmed_final_save_does_not_promise_replay_cleanup(self):
        self.process_context()
        ordinary_save = self.state.save
        def save():
            if self.state.data['status'] == 'completed':
                raise w.ApiError(409)
            ordinary_save()
        self.state.save = save
        self.state.confirm_saved = lambda: False
        with self.assertRaises(w.ApiError):
            w.process(event())
        self.assertEqual(self.state.saved_data['status'], 'running')
        self.release.assert_not_called()
        text = '\n'.join(c.args[0] for c in self.summary.call_args_list)
        self.assertIn('Completion checkpoint could not be verified', text)
        self.assertNotIn('Documentation processing completed:', text)
        self.assertNotIn('lock cleanup can be retried', text)

    def test_uncertain_final_save_is_read_back_before_release(self):
        self.process_context()
        ordinary_save = self.state.save
        def save():
            ordinary_save()
            if self.state.data['status'] == 'completed':
                raise TimeoutError('uncertain response')
        self.state.save = save
        confirmations = []
        def confirm():
            confirmations.append(copy.deepcopy(self.state.saved_data))
            return True
        self.state.confirm_saved = confirm
        result = w.process(event())
        self.assertEqual(confirmations[0]['status'], 'completed')
        self.assertEqual(result['status'], 'completed')
        self.release.assert_called_once_with(self.lock, 'owner')

    def test_failed_completion_readback_keeps_lock(self):
        self.process_context()
        ordinary_save = self.state.save
        def save():
            if self.state.data['status'] == 'completed':
                raise TimeoutError()
            ordinary_save()
        self.state.save = save
        def confirm():
            raise w.ApiError(503)
        self.state.confirm_saved = confirm
        with self.assertRaises(w.ApiError):
            w.process(event())
        self.release.assert_not_called()
        self.assertIn('could not be verified', self.summary.call_args.args[0])

    def test_retryable_failure_releases_before_failed_notification(self):
        self.process_context()
        ordinary_save = self.state.save
        attempts = []
        def save():
            attempts.append(self.state.data['status'])
            if len(attempts) == 2:  # Existing PR found; its preparation checkpoint fails.
                raise w.ApiError(409)
            ordinary_save()
        self.state.save = save
        def failed_notification(*args):
            self.release.assert_called_once_with(self.lock, 'owner')
            raise TimeoutError('notification failed')
        self.notify.side_effect = failed_notification
        with self.assertRaises(w.ApiError):
            w.process(event())
        self.assertEqual(self.state.saved_data['status'], 'retryable')
        self.notify.assert_called_once()
        self.release.assert_called_once_with(self.lock, 'owner')

    def test_retryable_replay_preserves_old_owner_until_release(self):
        for interrupted_at in ('after checkpoint', 'during notification'):
            with self.subTest(interrupted_at=interrupted_at):
                self.state.data.update(status='retryable', lock=self.lock, lock_sha='old-owner')
                if interrupted_at == 'during notification':
                    self.state.data['stages']['notification_comment'] = 'unverified'
                calls = []
                def github(path, method='GET', body=None):
                    calls.append((path, method, body))
                    if path == 'git/ref/heads/' + self.lock:
                        return {'object': {'sha': 'old-owner' if len(calls) == 1 else 'new-owner'}}
                    if path == 'git/commits/base':
                        return {'tree': {'sha': 'tree'}}
                    if path == 'git/commits':
                        self.assertEqual(self.state.data['lock_sha'], 'old-owner')
                        return {'sha': 'new-owner'}
                    return {}
                with patch.object(w, 'gh', side_effect=github), \
                        patch.object(w, 'current_lock_sha', side_effect=['old-owner', None, 'new-owner']):
                    self.assertEqual(w.acquire_ticket_lock(self.info, self.state, self.lock), 'new-owner')
                self.assertEqual(calls[0][:2], ('git/refs/heads/' + self.lock, 'DELETE'))
                self.assertEqual(self.state.saved_data['lock_sha'], 'new-owner')

    def test_retryable_replay_does_not_forget_owner_on_release_failure(self):
        self.state.data.update(status='retryable', lock=self.lock, lock_sha='old-owner')
        before = copy.deepcopy(self.state.data)
        with patch.object(w, 'current_lock_sha', return_value='another-owner'), patch.object(w, 'gh') as github:
            with self.assertRaises(w.Blocked):
                w.acquire_ticket_lock(self.info, self.state, self.lock)
        self.assertEqual(self.state.data, before)
        github.assert_not_called()

    def test_confirm_saved_requires_exact_persisted_contents(self):
        for status in ('running', 'completed'):
            desired = {'digest': w.digest(event()), 'status': 'completed', 'stages': {}}
            remote = {**desired, 'status': status}
            with patch.object(w, 'gh', side_effect=w.ApiError(404)):
                state = w.State(event())
            state.data = desired
            saved = {'sha': 'blob', 'content': base64.b64encode(json.dumps(remote).encode()).decode()}
            with patch.object(w, 'gh', return_value=saved):
                self.assertEqual(state.confirm_saved(), status == 'completed')

    def test_workflow_serializes_processing_and_cleanup_across_modes(self):
        workflow = Path(__file__).parents[2] / '.github/workflows/pbm-documentation.yml'
        process = workflow.read_text().split('\n  process:', 1)[1]
        self.assertIn('group: pbm-documentation-${{ fromJSON(inputs.event_json).issue_key }}', process)
        self.assertIn('cancel-in-progress: false', process)


release = w.release_lock

if __name__ == '__main__':
    unittest.main()
