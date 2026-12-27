"""Failure diagnostics must remain useful without exposing credentials or markup."""
from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import worker as w


class Diagnostics(unittest.TestCase):
    def test_failed_command_preserves_page_error_and_status_in_log_and_summary(self):
        with tempfile.TemporaryDirectory() as directory:
            summary = Path(directory) / 'summary.md'
            log = io.StringIO()
            script = "import sys; print('Building documentation'); sys.stderr.write('ERROR - docs/start.md: missing page target\\n'); sys.exit(12)"
            with patch.dict(os.environ, {'GITHUB_STEP_SUMMARY': str(summary)}), redirect_stdout(log):
                with self.assertRaisesRegex(w.Blocked, r'MkDocs strict build failed \(exit 12\)'):
                    w.command([sys.executable, '-c', script], label='MkDocs strict build')
            for output in (log.getvalue(), summary.read_text()):
                self.assertIn('Building documentation', output)
                self.assertIn('docs/start.md: missing page target', output)
                self.assertIn('MkDocs strict build failed (exit 12)', output)

    def test_secrets_urls_and_markup_are_sanitized(self):
        raw = (b'\x1b[31mERROR\x1b[0m configured-secret\n'
               b'https://user:password@host/path?key=private-query\n'
               b'Authorization: Bearer unknown-token\n'
               b'</pre><script>alert(1)</script>\n::warning::injected\n##[warning]injected')
        with patch.dict(os.environ, {'GH_TOKEN': 'configured-secret'}), \
                patch.object(w, 'job_summary') as summary, redirect_stdout(io.StringIO()) as log:
            with self.assertRaises(w.Blocked):
                w.command_failure('Git clone', 'exit 1', stderr=raw)
        for output in (summary.call_args.args[0], log.getvalue()):
            for secret in ('configured-secret', 'user:password', 'private-query', 'unknown-token', '\x1b'):
                self.assertNotIn(secret, output)
            self.assertIn('ERROR', output)
            self.assertIn('[REDACTED]', output)
        self.assertIn('&lt;script&gt;', summary.call_args.args[0])
        self.assertNotIn('<script>', summary.call_args.args[0])
        self.assertNotIn('::warning::', log.getvalue())
        self.assertNotIn('##[warning]', log.getvalue())

    def test_redacts_before_truncation_and_bounds_both_streams(self):
        raw = 'x' * 6000 + 'boundary-secret' + 'y' * 3995
        with patch.dict(os.environ, {'OPENAI_API_KEY': 'boundary-secret'}):
            cleaned = w.diagnostic_text(raw)
        self.assertTrue(cleaned.startswith('[Earlier output truncated]\n'))
        self.assertLess(len(cleaned), 4050)
        self.assertNotIn('secret', cleaned)
        with patch.object(w, 'job_summary') as summary, redirect_stdout(io.StringIO()) as log:
            with self.assertRaises(w.Blocked):
                w.command_failure('Docker image build', 'exit 1', b'x' * 20000, b'y' * 20000)
        self.assertLess(len(summary.call_args.args[0]), 8500)
        self.assertLess(len(log.getvalue()), 8500)

    def test_timeout_preserves_partial_output_without_command_arguments(self):
        error = subprocess.TimeoutExpired(['git', 'private-argument'], 600,
                                         output=b'Fetching repository', stderr=b'Connection stalled')
        with patch.object(w.subprocess, 'run', side_effect=error), \
                patch.object(w, 'job_summary') as summary, redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(w.Blocked, 'timed out'):
                w.command(['git', 'private-argument'], label='Git clone')
        self.assertIn('Fetching repository', summary.call_args.args[0])
        self.assertIn('Connection stalled', summary.call_args.args[0])
        self.assertNotIn('private-argument', summary.call_args.args[0])

    def test_start_failure_reports_tool_without_exception_arguments(self):
        with patch.object(w.subprocess, 'run', side_effect=FileNotFoundError(2, 'private-path')), \
                patch.object(w, 'job_summary') as summary, redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(w.Blocked, 'Docker image build failed'):
                w.command(['docker'], label='Docker image build')
        self.assertIn('OS error 2', summary.call_args.args[0])
        self.assertIn('No output captured', summary.call_args.args[0])
        self.assertNotIn('private-path', summary.call_args.args[0])

    def test_success_does_not_publish_captured_output(self):
        result = subprocess.CompletedProcess(['git'], 0, b'ordinary output', b'')
        with patch.object(w.subprocess, 'run', return_value=result), \
                patch.object(w, 'job_summary') as summary, redirect_stdout(io.StringIO()) as log:
            w.command(['git'], label='Git checkout')
        summary.assert_not_called()
        self.assertEqual(log.getvalue(), '')


if __name__ == '__main__':
    unittest.main()
