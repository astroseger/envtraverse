"""Safe account-check diagnostics, using synthetic outputs and no Docker/API calls."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from freehand_chatgpt_accounts import account_tools as accounts


SECRET = 'synthetic-private-token-value'


def result(status, summary, **extra):
    return (json.dumps({'type': 'result', 'status': status, 'summary': summary, **extra}) + '\n').encode()


class SafeAccountDiagnosticsTest(unittest.TestCase):
    def test_permission_error_reports_ownership_without_echoing_paths_or_traceback(self):
        stderr = ("Traceback (most recent call last):\n"
                  f"PermissionError: [Errno 13] Permission denied: '/home/user/.freehand/sessions/{SECRET}'\n")
        diagnostic = accounts.safe_failure_diagnostics(b'', stderr)
        self.assertIn('category=filesystem_permission_denied', diagnostic)
        self.assertIn('check account directory ownership', diagnostic)
        for hidden in (SECRET, '/home/user', 'Traceback', 'sign-in', 'refresh'):
            self.assertNotIn(hidden, diagnostic)

    def test_native_result_classifies_service_errors_without_response_contents(self):
        cases = [(401, 'authentication_rejected'), (402, 'quota_exhausted'),
                 (403, 'access_denied'), (404, 'model_or_endpoint_unavailable'),
                 (413, 'request_too_large'), (429, 'rate_limited'), (503, 'service_error'),
                 (400, 'invalid_request'), (422, 'invalid_request')]
        for code, category in cases:
            with self.subTest(code=code):
                diagnostic = accounts.safe_failure_diagnostics(result('error',
                    f'api.example answered HTTP {code}: Authorization: Bearer {SECRET}; private request text'))
                self.assertIn(f'category={category}', diagnostic)
                self.assertIn(f'HTTP {code}', diagnostic)
                self.assertIn('native_status=error', diagnostic)
                for hidden in (SECRET, 'Authorization', 'api.example', 'private request text'):
                    self.assertNotIn(hidden, diagnostic)

    def test_terminal_refresh_code_is_allowlisted_but_unknown_codes_are_hidden(self):
        diagnostic = accounts.safe_failure_diagnostics(result('error',
            f'the ChatGPT sign-in is no longer valid (invalid_grant); run `freehand login`; {SECRET}'))
        self.assertIn('category=authentication_refresh_rejected', diagnostic)
        self.assertIn('code=invalid_grant', diagnostic)
        self.assertNotIn(SECRET, diagnostic)
        diagnostic = accounts.safe_failure_diagnostics(result('error',
            f'token refresh failed (HTTP 400, {SECRET})'))
        self.assertIn('category=authentication_refresh_failed', diagnostic)
        self.assertIn('HTTP 400', diagnostic)
        self.assertNotIn('code=', diagnostic)
        self.assertNotIn(SECRET, diagnostic)

    def test_api_permission_denial_is_not_misreported_as_local_ownership(self):
        diagnostic = accounts.safe_failure_diagnostics(
            result('error', f'api.example refused the request (HTTP 403): Permission denied. {SECRET}'))
        self.assertIn('category=access_denied', diagnostic)
        self.assertNotIn('ownership', diagnostic)
        self.assertNotIn(SECRET, diagnostic)

    def test_native_status_and_traceback_categories_are_fixed(self):
        cases = [
            (result('stopped_usage_limit', SECRET), b'', 'chatgpt_usage_limit'),
            (result('context_full', SECRET), b'', 'context_limit'),
            (result('stopped_refusal', SECRET), b'', 'model_refusal'),
            (result('stopped_max_turns', SECRET), b'', 'turn_limit'),
            (result('interrupted', SECRET), b'', 'interrupted'),
            (b'', f'ModuleNotFoundError: {SECRET}', 'harness_dependency_error'),
            (b'', f'AuthError: token refresh failed (TimeoutError) {SECRET}', 'authentication_refresh_failed'),
            (b'', f'TimeoutError: {SECRET}', 'network_timeout'),
            (b'', f'URLError: {SECRET}', 'connection_error'),
            (b'', f'SSLError: certificate verify failed {SECRET}', 'tls_error'),
            (b'', f'gaierror: {SECRET}', 'dns_error'),
        ]
        for stdout, stderr, category in cases:
            with self.subTest(category=category):
                diagnostic = accounts.safe_failure_diagnostics(stdout, stderr)
                self.assertIn('category=' + category, diagnostic)
                self.assertNotIn(SECRET, diagnostic)

    def test_model_reply_reasoning_tool_content_and_arbitrary_status_are_not_diagnostics(self):
        model_text = f'PermissionError HTTP 401 invalid_grant {SECRET}'
        events = [
            {'type': 'reasoning', 'delta': model_text},
            {'type': 'text', 'delta': model_text},
            {'type': 'tool_end', 'result': model_text},
            {'type': 'result', 'status': 'done', 'summary': model_text},
        ]
        output = '\n'.join(json.dumps(event) for event in events)
        self.assertEqual(accounts.safe_failure_diagnostics(output),
                         'category=unexpected_live_check_reply; native_status=done')
        for status in (SECRET, ['error'], {'error': SECRET}):
            diagnostic = accounts.safe_failure_diagnostics(result(status, SECRET))
            self.assertEqual(diagnostic, 'category=unclassified_native_failure')
        self.assertEqual(accounts.safe_failure_diagnostics(b'\xff' + SECRET.encode()),
                         'category=unclassified_native_failure')

    def test_structured_error_only_discloses_allowlisted_code_and_http_status(self):
        output = json.dumps({'type': 'error', 'error': {'status_code': 401, 'code': 'invalid_token',
                            'message': SECRET, 'headers': {'Authorization': SECRET}}}).encode()
        diagnostic = accounts.safe_failure_diagnostics(output)
        self.assertIn('category=authentication_rejected', diagnostic)
        self.assertIn('HTTP 401', diagnostic)
        self.assertIn('code=invalid_token', diagnostic)
        self.assertNotIn(SECRET, diagnostic)
        self.assertNotIn('Authorization', diagnostic)

    def test_docker_failure_still_stops_container_and_returns_safe_diagnostic(self):
        completed = subprocess.CompletedProcess([], 1, stdout=b'', stderr=(
            f"PermissionError: [Errno 13] Permission denied: '/private/{SECRET}'").encode())
        with patch.object(accounts.subprocess, 'run', return_value=completed), \
                patch.object(accounts.Docker, 'stop') as stop:
            with self.assertRaises(accounts.AccountError) as raised:
                accounts.Docker('test-image', 10).run(Path('/synthetic-account'), ['freehand'],
                                                     operation='FreeHand account live check')
        stop.assert_called_once()
        self.assertEqual(raised.exception.status, 1)
        self.assertIn('failed (exit 1): category=filesystem_permission_denied', str(raised.exception))
        self.assertNotIn(SECRET, str(raised.exception))

    def test_zero_exit_native_failure_and_unexpected_reply_have_safe_explanations(self):
        with self.assertRaises(accounts.AccountError) as raised:
            accounts.validate_ping(result('error', f'HTTP 401: {SECRET}'))
        self.assertIn('authentication_rejected', str(raised.exception))
        self.assertIn('HTTP 401', str(raised.exception))
        self.assertNotIn(SECRET, str(raised.exception))
        with self.assertRaises(accounts.AccountError) as raised:
            accounts.validate_ping(result('done', SECRET))
        self.assertIn('unexpected_live_check_reply', str(raised.exception))
        self.assertNotIn(SECRET, str(raised.exception))
        accounts.validate_ping(result('done', 'PING'))


if __name__ == '__main__':
    unittest.main()
