"""Keep every workflow's purpose, token and hand-over of tested images fixed."""
import fnmatch
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[3]
WORKFLOWS = {path.name: path.read_text() for path in sorted((ROOT / '.github/workflows').glob('*.yml'))}
OWNER_GATE = 'github.actor == github.repository_owner && github.triggering_actor == github.repository_owner'
DEFAULT_REF = "github.ref == format('refs/heads/{0}', github.event.repository.default_branch)"
REGISTRY_USE = ('docker/login-action', 'publish.py stage', 'publish.py promote', 'distribute.py distribute',
                'secrets.DOCKERHUB')
# The workflows that run checks, on a pull request, on request or for a publication.
CHECKS = ('pull-request.yml', 'unit-tests.yml', 'helper-checks.yml', 'role-checks.yml', 'ci-command.yml')


def jobs(name):
    """The text of each job of a workflow, by job name."""
    body = WORKFLOWS[name].split('\njobs:\n', 1)[1]
    parts = re.split(r'^  ([a-z0-9-]+):\n', '\n' + body, flags=re.M)
    return dict(zip(parts[1::2], parts[2::2]))


def effective_permissions(name, job):
    """The permissions block of a job, or the workflow's when it has none."""
    match = (re.search(r'^    permissions:\n((?:      .*\n)+)', job, flags=re.M)
             or re.search(r'^permissions:\n((?:  .*\n)+)', WORKFLOWS[name], flags=re.M))
    return match.group(1) if match else ''


def steps(job):
    """The steps of a job, in order."""
    return ('\n' + job.split('    steps:\n', 1)[1]).split('\n      - ')[1:] if '    steps:\n' in job else []


def position(ordered, text):
    return next(i for i, step in enumerate(ordered) if text in step)


class StepTests(unittest.TestCase):
    def test_pull_requests_run_only_the_steps_their_paths_select(self):
        checks = jobs('pull-request.yml')
        self.assertEqual(set(checks), {'select', 'unit', 'helper', 'roles'})
        self.assertIn('image/ci_plan.py changed --base HEAD^1', checks['select'])
        for name, output, workflow in (('unit', 'units', 'unit-tests.yml'), ('helper', 'helpers', 'helper-checks.yml'),
                                       ('roles', 'roles', 'role-checks.yml')):
            for caller in ('pull-request.yml', 'ci-command.yml'):
                with self.subTest(job=name, workflow=caller):
                    job = jobs(caller)[name]
                    self.assertRegex(job, r"if: needs\.\w+\.outputs\." + output + " != '\\[\\]'")
                    self.assertIn('uses: ./.github/workflows/' + workflow + '\n', job)

    def test_a_check_job_takes_the_built_image_and_one_release(self):
        for name, test, command in (('helper-checks.yml', 'test', 'image/extension_test.py'),
                                    ('role-checks.yml', 'scenario', 'image/scenario.py')):
            with self.subTest(workflow=name):
                build, check = jobs(name)['build'], jobs(name)[test]
                self.assertIn('fail-fast: false', check)
                self.assertIn('docker load', check)
                self.assertNotIn('make ', check)
                self.assertEqual(check.count(command), 1)
                loaded = re.search(r'download-artifact@v4\n +with:\n +name: (.+)\n', check).group(1)
                self.assertIn('name: ' + loaded + '\n', build)

    def test_the_raw_capture_guard_precedes_every_helper_report_upload(self):
        for name, job in jobs('helper-checks.yml').items():
            with self.subTest(job=name):
                ordered = steps(job)
                guard, upload = position(ordered, 'check-artifacts'), position(ordered, '-report-')
                self.assertIn('if: always()\n', ordered[guard])
                self.assertIn("if: always() && steps.raw-captures.outcome == 'success'\n", ordered[upload])
                self.assertLess(guard, upload)

    def test_no_workflow_hard_codes_a_release(self):
        for name, text in WORKFLOWS.items():
            with self.subTest(workflow=name):
                lines = [line for line in text.splitlines() if 'description:' not in line]
                self.assertNotRegex('\n'.join(lines), r'\b(18|19|20|21)\.2\.[0-9]+')


class PublicationTests(unittest.TestCase):
    def test_a_helper_is_published_alone_after_its_complete_check(self):
        text, chain = WORKFLOWS['publish-helper.yml'], jobs('publish-helper.yml')
        options = re.search(r'options: \[(.+)\]', text).group(1).split(', ')
        import sys
        sys.path.insert(0, str(ROOT / 'image'))
        import extension_check
        self.assertEqual(set(options), set(extension_check.PUBLISHED))
        self.assertIn('image/ci_plan.py publication --helper ${{ inputs.helper }}', chain['plan'])
        self.assertIn('      publish: true\n', chain['check'])
        self.assertIn('    needs: [unit, check]\n', chain['stage'])
        stage = steps(chain['stage'])
        self.assertLess(position(stage, 'docker load'), position(stage, 'publish.py stage-extension --reports'))
        self.assertNotIn('make ', chain['stage'])
        for name, need in (('promote', 'stage'), ('verify', 'promote'), ('distribute', 'promote')):
            self.assertIn('    needs: ' + need + '\n', chain[name])

    def test_each_base_of_one_release_is_published_on_its_own(self):
        roles = jobs('publish-roles.yml')
        self.assertIn('image/ci_plan.py publication --release "$RELEASE"', roles['plan'])
        self.assertIn('fail-fast: false', roles['base'])
        self.assertIn('uses: ./.github/workflows/publish-base.yml\n', roles['base'])
        base = jobs('publish-base.yml')
        # The requirement check report is the gate.
        self.assertIn('--report "$RUNNER_TEMP/images/quick/check-report.json"', base['build'])
        self.assertIn('    needs: build\n', base['promote'])
        self.assertIn('group: images-promotion-${{ inputs.variant }}-${{ inputs.release }}\n'
                      '      cancel-in-progress: false\n', base['promote'])
        # The distributed receipt exists only after the promotion passed and
        # its registry indexes were read back.
        ordered = steps(base['promote'])
        receipt = position(ordered, 'name: promotion-${{ inputs.variant }}')
        self.assertLess(position(ordered, 'publish.py health --promotion'), receipt)
        self.assertNotIn('if:', ordered[receipt])
        self.assertIn('    needs: promote\n', base['distribute'])
        self.assertNotIn('always()', base['distribute'])

    def test_distribution_reads_one_admitted_subject(self):
        workflow = WORKFLOWS['distribute.yml']
        # The subject is the lock: the same tags are written one run at a time,
        # and another release or base is never held back or cancelled.
        self.assertIn('      group: images-distribution-${{ inputs.subject }}\n      cancel-in-progress: false\n', workflow)
        self.assertIn('image/distribute.py distribute --promotions', workflow)
        self.assertIn('--subject "$SUBJECT"', workflow)
        # The subject and runs are refused before any artifact is downloaded.
        self.assertLess(workflow.index('image/distribute.py admit'), workflow.index('actions/download-artifact'))
        again = jobs('redistribute.yml')
        self.assertEqual(set(again), {'admit', 'distribute'})
        self.assertIn('image/authorize.py require --scope publication', again['admit'])
        self.assertIn('image/distribute.py admit --subject "$SUBJECT"', again['admit'])
        self.assertIn('    needs: admit\n', again['distribute'])
        self.assertIn('      run_id: ${{ inputs.run_id }}\n', again['distribute'])
        published = jobs('publish-base.yml')['distribute']
        self.assertIn('      subject: ${{ inputs.variant }}-${{ inputs.release }}\n', published)
        for field in ('artifact: promotion-', 'subject: '):
            values = [re.search('      ' + field + '(.+)', job).group(1).replace('inputs.base', 'inputs.variant')
                      for job in (published, again['distribute'])]
            self.assertEqual(*values)

    def test_the_weekly_health_check_covers_every_repository(self):
        health = WORKFLOWS['published-health.yml']
        for command in ('image/publish.py health', 'image/publish.py extension-health', 'image/distribute.py health'):
            self.assertIn(command, health)

    def test_artifacts_another_publication_job_reads_outlive_the_re_run_window(self):
        """GitHub re-runs a failed job up to 30 days after its run, and the
        retry reads the artifacts of the run's earlier jobs."""
        def glob(name):
            return re.sub(r'\$\{\{[^}]*\}\}', '*', name.strip())

        def fields(step, *keys):
            return [glob(value) for key in keys for value in re.findall(r'^\s+' + key + r': (.+)$', step, flags=re.M)]
        chain = ('helper-checks.yml', 'publish-helper.yml', 'publish-base.yml', 'distribute.yml')
        every = [step for name in chain for job in jobs(name).values() for step in steps(job)]
        read = [value for step in every if 'actions/download-artifact' in step
                for value in fields(step, 'name', 'pattern') if value != '*']
        read += [glob(value) for name in chain for value in re.findall(r'^      artifact: (.+)$', WORKFLOWS[name], flags=re.M)]
        checked = set()
        for step in every:
            if 'actions/upload-artifact' not in step:
                continue
            uploaded = fields(step, 'name')[0]
            if any(fnmatch.fnmatchcase(uploaded.replace('*', 'x'), value) for value in read):
                checked.add(uploaded)
                with self.subTest(artifact=uploaded):
                    self.assertRegex(step, r'retention-days: (30\n|\$\{\{ inputs\.publish && 30 )')
        self.assertLessEqual({'helper-*-*-image', 'helper-*-*-report-check', 'helper-*-*-report-*-*',
                              'extension-candidate-*-*', 'promotion-*', 'images-*-*-*', 'distributions-*'}, checked)


class OwnerAuthorizationTests(unittest.TestCase):
    """Builds on request and registry writes need the owner (docs/CI_ACCESS.md)."""

    def test_only_authorized_default_branch_jobs_hold_a_writable_token(self):
        """A job, or a reusable workflow call, with packages: write must be
        selected only for an attempt that the owner started on the default
        branch."""
        writers = set()
        for name, text in WORKFLOWS.items():
            called_only = '\n  workflow_call:' in text and not re.search(
                r'^  (workflow_dispatch|push|pull_request|schedule|issue_comment):', text, flags=re.M)
            for job_name, job in jobs(name).items():
                if 'packages: write' not in effective_permissions(name, job):
                    continue
                writers.add(name + ':' + job_name)
                condition = re.search(r'^    if: (.*)$', job, flags=re.M)
                if called_only and condition is None:
                    # A reusable workflow's token is capped by its callers,
                    # which this test checks as writers of their own.
                    continue
                with self.subTest(workflow=name, job=job_name):
                    self.assertIsNotNone(condition, 'a writable job without a condition')
                    for term in (OWNER_GATE, DEFAULT_REF):
                        self.assertIn(term, condition.group(1))
                    self.assertNotIn('||', condition.group(1))
        self.assertEqual(writers, {
            'distribute.yml:distribute', 'redistribute.yml:distribute', 'publish-roles.yml:base',
            'publish-base.yml:build', 'publish-base.yml:promote', 'publish-base.yml:distribute',
            'publish-helper.yml:stage', 'publish-helper.yml:promote', 'publish-helper.yml:distribute'})

    def test_every_registry_writing_job_authorizes_each_attempt_first(self):
        checked = 0
        for name in WORKFLOWS:
            for job_name, job in jobs(name).items():
                ordered = steps(job)
                if 'packages: write' not in effective_permissions(name, job) or not ordered:
                    continue
                with self.subTest(workflow=name, job=job_name):
                    checked += 1
                    first = position(ordered, 'image/authorize.py require --scope publication')
                    for step in ordered[:first]:
                        self.assertIn('uses: actions/checkout@v4', step)
                    used = [i for i, step in enumerate(ordered) if any(use in step for use in REGISTRY_USE)]
                    self.assertTrue(used)
                    self.assertLess(first, min(used))
        self.assertEqual(checked, 5)

    def test_no_checkout_persists_a_token(self):
        for name in WORKFLOWS:
            if name == 'published-health.yml':
                continue
            for job_name, job in jobs(name).items():
                for step in steps(job):
                    if 'uses: actions/checkout@v4' in step:
                        with self.subTest(workflow=name, job=job_name):
                            self.assertIn('persist-credentials: false', step)

    def test_checks_are_read_only(self):
        for name in CHECKS + ('published-health.yml',):
            with self.subTest(workflow=name):
                self.assertNotIn('packages: write', WORKFLOWS[name])
                self.assertNotIn('pull-requests: write', WORKFLOWS[name])
                self.assertNotIn('secrets.DOCKERHUB', WORKFLOWS[name])
                self.assertNotIn('publish.py stage', WORKFLOWS[name])
        for name, text in WORKFLOWS.items():
            with self.subTest(workflow=name):
                self.assertNotIn('pull_request_target', text)
                self.assertNotIn('workflow_run', text)
                self.assertNotIn('secrets: inherit', text)

    def test_requested_checks_need_the_owner_on_every_attempt_before_the_head(self):
        command = WORKFLOWS['ci-command.yml']
        self.assertIn('--triggering-actor "$GITHUB_TRIGGERING_ACTOR"', command)
        self.assertIn('HEAD_SHA: ${{ needs.command.outputs.sha }}', command)
        requested = [(name, job) for name in ('unit-tests.yml', 'helper-checks.yml', 'role-checks.yml')
                     for job in jobs(name).values()] + [('ci-command.yml', jobs('ci-command.yml')['plan'])]
        self.assertEqual(len(requested), 6)
        for name, job in requested:
            with self.subTest(workflow=name):
                trusted, authorized, head = steps(job)[:3]
                self.assertNotIn('ref:', trusted)
                self.assertIn('image/authorize.py require --scope build', authorized)
                self.assertRegex(head, r'ref: \$\{\{ (inputs\.ref|needs\.command\.outputs\.sha) \}\}')
                for step in (trusted, authorized):
                    if 'if:' in step:
                        self.assertIn("if: github.event_name == 'issue_comment'", step)

    def test_publication_credentials_stay_in_the_authorized_environment(self):
        named = ('    secrets:\n'
                 '      DOCKERHUB_USERNAME: ${{ secrets.DOCKERHUB_USERNAME }}\n'
                 '      DOCKERHUB_TOKEN: ${{ secrets.DOCKERHUB_TOKEN }}\n')
        passed = {name for name, text in WORKFLOWS.items() if named in text}
        self.assertEqual(passed, {'publish-roles.yml', 'publish-base.yml', 'publish-helper.yml', 'redistribute.yml'})
        for name, text in WORKFLOWS.items():
            if name != 'distribute.yml':
                self.assertNotIn('secrets.DOCKERHUB', text.replace(named, ''))
        distribute = jobs('distribute.yml')['distribute']
        self.assertIn('    environment: publication\n', distribute)
        self.assertLess(distribute.index('image/authorize.py require --scope publication'),
                        distribute.index('id: dockerhub-login'))
        self.assertIn('      - name: Log in to Docker Hub\n        id: dockerhub-login\n'
                      '        uses: docker/login-action@v3\n        continue-on-error: true\n', distribute)
        self.assertIn("if: ${{ !cancelled() && steps.dockerhub-login.outcome == 'failure' }}\n"
                      '        run: exit 1\n', distribute)
        self.assertLess(distribute.index('uses: actions/upload-artifact'), distribute.index('Report failed Docker Hub login'))


if __name__ == '__main__':
    unittest.main()
