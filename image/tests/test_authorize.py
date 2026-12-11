"""Dry runs of the owner authorization: no registry is read or written."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import authorize


class AuthorizationTests(unittest.TestCase):
    def run_cli(self, argv, actor='JSYoo5B', triggering='JSYoo5B', event='workflow_dispatch',
                ref='refs/heads/main', default_branch='main'):
        with tempfile.TemporaryDirectory() as directory:
            payload = Path(directory) / 'event.json'
            payload.write_text(json.dumps({'repository': {'default_branch': default_branch}}))
            environ = {'GITHUB_EVENT_NAME': event, 'GITHUB_REPOSITORY_OWNER': 'JSYoo5B',
                       'GITHUB_ACTOR': actor, 'GITHUB_TRIGGERING_ACTOR': triggering,
                       'GITHUB_REF': ref, 'GITHUB_EVENT_PATH': str(payload)}
            stderr = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(stderr):
                code = authorize.main(argv, environ)
        return code, stderr.getvalue()

    def test_the_owner_may_build_and_publish_from_the_default_branch(self):
        for scope in ('build', 'publication'):
            self.assertEqual(self.run_cli(['require', '--scope', scope])[0], 0)
        # Logins compare without case, as GitHub does.
        self.assertEqual(self.run_cli(['require', '--scope', 'publication'], actor='jsyoo5b')[0], 0)
        self.assertEqual(self.run_cli(['require', '--scope', 'build', '--publish', 'true'])[0], 0)
        # A push to the default branch may write the build cache.
        self.assertEqual(self.run_cli(['require', '--scope', 'publication'], event='push')[0], 0)
        # The owner may build a branch, but never publish from it.
        self.assertEqual(self.run_cli(['require', '--scope', 'build'], ref='refs/heads/topic')[0], 0)

    def test_non_owner_requests_and_retries_stop_before_any_write(self):
        cases = {
            'non-owner request': {'actor': 'someone', 'triggering': 'someone'},
            'non-owner retry of an owner run': {'triggering': 'someone'},
            'owner retry of a non-owner run': {'actor': 'someone'},
            'unknown retry': {'triggering': ''},
        }
        for name, context in cases.items():
            for argv in (['require', '--scope', 'build'], ['require', '--scope', 'publication'],
                         ['require', '--scope', 'build', '--publish', 'true']):
                with self.subTest(case=name, argv=argv):
                    code, error = self.run_cli(argv, **context)
                    self.assertEqual(code, 1)
                    self.assertIn('::error::', error)
            with self.subTest(case=name, write='cache'):
                self.assertEqual(self.run_cli(['require', '--scope', 'publication'], event='push', **context)[0], 1)

    def test_unauthorized_refs_and_pull_requests_never_write(self):
        for context in ({'ref': 'refs/heads/topic'}, {'ref': 'refs/tags/v1'}, {'ref': 'refs/pull/7/merge'},
                        {'event': 'pull_request', 'ref': 'refs/pull/7/merge'},
                        {'event': 'pull_request', 'ref': 'refs/heads/main'}, {'default_branch': ''}):
            with self.subTest(context=context):
                self.assertEqual(self.run_cli(['require', '--scope', 'publication'], **context)[0], 1)
                self.assertEqual(self.run_cli(['require', '--scope', 'build', '--publish', 'true'], **context)[0], 1)

    def test_unknown_scopes_and_values_are_refused(self):
        with self.assertRaises(ValueError):
            authorize.refusal('cache', {})
        self.assertIsNotNone(authorize.refusal('build', {'actor': 'a', 'triggering_actor': 'a'}))
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.run_cli(['require', '--scope', 'build', '--publish', 'yes'])


if __name__ == '__main__':
    unittest.main()
