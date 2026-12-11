"""Keep ordinary CI bounded and review-selected image execution read-only."""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[2]

def jobs(workflow):
    """The text of each top-level job of a workflow, by job name."""
    body=workflow[workflow.index('\njobs:\n')+7:]
    parts=re.split(r'^  ([a-z0-9-]+):\n',body,flags=re.M)
    return dict(zip(parts[1::2],parts[2::2]))


class ProductionWorkflowTests(unittest.TestCase):
    def test_default_checker_has_no_image_build_matrix(self):
        workflow = (ROOT/'.github/workflows/test.yml').read_text()
        self.assertIn('  unit:',workflow)
        self.assertIn('  netem-extension:',workflow)
        for job in ('official-image:', 'extracted-images:', 'distribution-images:', 'legacy_images:'):
            self.assertNotIn(job,workflow)

    def test_images_are_explicit_and_the_requirement_check_gates_publication(self):
        workflow=(ROOT/'.github/workflows/images.yml').read_text()
        self.assertIn('  workflow_dispatch:',workflow)
        self.assertNotIn('  pull_request:',workflow)
        self.assertNotIn('  push:',workflow)
        # The functional scenarios still run in the publication workflow.
        self.assertIn('--scope full',workflow)
        stage=workflow[workflow.index('image/publish.py stage'):workflow.index('actions/upload-artifact')]
        # Staging is gated by the quick report; the functional summary is only recorded.
        self.assertIn('--report "$RUNNER_TEMP/images/quick/check-report.json"',stage)
        self.assertIn('--functional-summary "$RUNNER_TEMP/images/functional-summary.json"',stage)
        self.assertNotIn('full/check-report.json',stage)
        # Every report is uploaded.
        self.assertIn('${{ runner.temp }}/images\n',workflow)
        self.assertIn('needs: [unit, build]',workflow)
        self.assertIn("github.event_name == 'workflow_dispatch' && inputs.publish",workflow)

    def test_images_publish_exactly_one_release_refused_before_any_build(self):
        workflow=(ROOT/'.github/workflows/images.yml').read_text()
        inputs=workflow[workflow.index('    inputs:'):workflow.index('permissions:')]
        release=inputs[inputs.index('      release:'):inputs.index('      publish:')]
        self.assertIn('      release:\n        type: string\n        required: true\n',release)
        for removed in ('default:','all','comma'):
            self.assertNotIn(removed,release)
        for removed in ('      releases:','      mode:','choice'):
            self.assertNotIn(removed,inputs)
        self.assertNotIn('inputs.releases',workflow)
        self.assertNotIn('--releases',workflow)
        unit=jobs(workflow)['unit']
        steps=unit[unit.index('    steps:'):].split('\n      - ')
        # After the owner check, the first step refuses all, lists, patterns
        # and empty input.
        self.assertIn('uses: actions/checkout@v4',steps[1])
        self.assertIn('image/authorize.py require --scope build --publish "$PUBLISH"',steps[2])
        self.assertIn('python3 image/releases.py plan --release "$RELEASE"',steps[3])
        self.assertIn('RELEASE: ${{ inputs.release }}',steps[3])
        self.assertIn('    needs: unit\n',jobs(workflow)['build'])
        self.assertIn('matrix: ${{ fromJSON(needs.unit.outputs.matrix) }}',workflow)
        promote=jobs(workflow)['promote']
        self.assertIn('if: always() &&',promote)
        self.assertIn("needs.unit.result == 'success'",promote)
        self.assertNotIn('for release in',promote)
        self.assertIn('image/publish.py promote --release "$RELEASE"',promote)
        self.assertIn('image/publish.py health --promotion',promote)
        self.assertIn('incomplete.txt',promote)

    def test_overlapping_selections_promote_under_one_lock(self):
        workflow=(ROOT/'.github/workflows/images.yml').read_text()
        promote=workflow[workflow.index('  promote:'):]
        lock=promote[:promote.index('    steps:')]
        # "20.2.4", "all" and reordered lists overlap, so the lock must not
        # depend on the selection, the branch or the event.
        self.assertIn('    concurrency:\n      group: images-promotion\n      cancel-in-progress: false\n',lock)
        group=lock[lock.index('group:'):].splitlines()[0]
        for scoped in ('inputs.', 'github.ref', 'github.event_name', '${{'):
            self.assertNotIn(scoped,group)
        # Staging writes only run-unique candidate tags, outside the lock.
        stage=(ROOT/'image/publish.py').read_text()
        self.assertIn('":ci-" + args.run_id', stage)

    def test_every_promotion_starts_its_distribution(self):
        images=jobs((ROOT/'.github/workflows/images.yml').read_text())
        distribute=images['distribute']
        self.assertIn('    needs: promote\n',distribute)
        # The one release is distributed only after its promotion passed.
        self.assertNotIn('always()',distribute)
        self.assertNotIn("needs.promote.result == 'failure'",distribute)
        self.assertIn('    uses: ./.github/workflows/distribute.yml\n',distribute)
        self.assertIn('      artifact: promotions\n',distribute)
        self.assertIn('      subject: ${{ inputs.release }}\n      lock: releases\n',distribute)
        self.assertIn('      actions: read\n',distribute)
        test=jobs((ROOT/'.github/workflows/test.yml').read_text())
        promotions=[name for name in test if name.startswith('promote-')]
        self.assertEqual(len(promotions),5)
        for promote in promotions:
            with self.subTest(job=promote):
                distribution=[job for job in test.values() if '    needs: '+promote+'\n' in job
                              and 'distribute.yml' in job]
                self.assertEqual(len(distribution),1)
                # It runs exactly when the promotion runs; the Docker Hub
                # secrets come from the distribution's environment, not the caller.
                condition=[line for line in test[promote].splitlines() if line.startswith('    if: ')][0]
                self.assertIn(condition+'\n',distribution[0])
                self.assertIn("github.ref == format('refs/heads/{0}', github.event.repository.default_branch)",condition)
                self.assertNotIn('secrets',distribution[0])
                # One helper per distribution, under its own lock.
                subject=re.search(r'      subject: ([a-z]+)\n',distribution[0]).group(1)
                self.assertIn('      lock: '+subject+'\n',distribution[0])
                self.assertIn('      actions: read\n',distribution[0])
        workflow=(ROOT/'.github/workflows/distribute.yml').read_text()
        self.assertIn('    concurrency:\n      group: images-distribution-${{ inputs.lock }}\n'
                      '      cancel-in-progress: false\n',workflow)
        self.assertIn('image/distribute.py distribute --promotions',workflow)
        self.assertIn('--subject "$SUBJECT"',workflow)
        self.assertNotIn('find "$root" -name promotion.json',workflow)
        # The subject and runs are refused before any artifact is downloaded.
        self.assertLess(workflow.index('image/distribute.py admit'),workflow.index('actions/download-artifact'))
        self.assertNotIn('docker buildx build',workflow)
        self.assertIn('image/distribute.py health',(ROOT/'.github/workflows/published-health.yml').read_text())

    def test_redistribution_takes_one_release_of_an_earlier_run_and_never_rebuilds(self):
        workflow=(ROOT/'.github/workflows/redistribute.yml').read_text()
        self.assertIn('  workflow_dispatch:',workflow)
        for trigger in ('  push:','  pull_request:','  schedule:','  workflow_call:'):
            self.assertNotIn(trigger,workflow)
        inputs=workflow[workflow.index('    inputs:'):workflow.index('permissions:')]
        self.assertIn('      release:\n',inputs)
        self.assertIn('      run_id:\n',inputs)
        self.assertNotIn('      releases:',inputs)
        redistribute=jobs(workflow)
        self.assertEqual(set(redistribute),{'admit','distribute'})
        self.assertIn('image/distribute.py admit --subject "$RELEASE" --release-only',redistribute['admit'])
        self.assertNotIn('packages: write',redistribute['admit'])
        distribute=redistribute['distribute']
        self.assertIn('    needs: admit\n',distribute)
        self.assertIn('    uses: ./.github/workflows/distribute.yml\n',distribute)
        for line in ('      artifact: promotions\n','      subject: ${{ inputs.release }}\n','      lock: releases\n',
                     '      run_id: ${{ inputs.run_id }}\n'):
            self.assertIn(line,distribute)
        for rebuild in ('image/ci.py','publish.py','docker buildx build'):
            self.assertNotIn(rebuild,workflow)

    def test_no_workflow_hard_codes_a_release_list_or_a_separate_channel(self):
        for path in sorted((ROOT/'.github/workflows').glob('*.yml')):
            text=path.read_text()
            with self.subTest(workflow=path.name):
                self.assertNotIn('19.2.5',text)
                self.assertNotIn('discovery',text.lower())

    def test_comment_checks_cannot_publish_and_pin_the_requested_head(self):
        workflow=(ROOT/'.github/workflows/image-checks.yml').read_text()
        self.assertIn('ref: ${{ inputs.ref }}',workflow)
        self.assertIn('persist-credentials: false',workflow)
        self.assertNotIn('packages: write',workflow)
        self.assertNotIn('publish.py',workflow)
        command=(ROOT/'.github/workflows/ci-command.yml').read_text()
        self.assertIn('issue_comment:',command)
        self.assertIn('HEAD_SHA: ${{ needs.command.outputs.sha }}',command)
        self.assertNotIn('pull-requests: write',command)

    def test_health_and_extension_use_immutable_published_roles(self):
        for name in ('test.yml','published-extension.yml'):
            text=(ROOT/'.github/workflows'/name).read_text()
            self.assertIn('image/releases.py role',text)
            # Extensions target the releases with published role images only.
            self.assertIn('$(python3 image/releases.py published)',text)
            self.assertNotIn('releases.py list',text)
        self.assertIn('image/publish.py health',(ROOT/'.github/workflows/published-health.yml').read_text())


def effective_permissions(workflow, job):
    """The permissions block of a job, or the workflow's when it has none."""
    match=re.search(r'^    permissions:\n((?:      .*\n)+)',job,flags=re.M)
    if match:
        return match.group(1)
    match=re.search(r'^permissions:\n((?:  .*\n)+)',workflow,flags=re.M)
    return match.group(1) if match else ''


def steps(job):
    """The steps of a job, in order."""
    return job[job.index('    steps:\n'):].split('\n      - ')[1:] if '    steps:\n' in job else []


REGISTRY_USE=('docker/login-action','publish.py stage','publish.py promote','distribute.py distribute',
              'BUILD_CACHE_WRITE','secrets.DOCKERHUB')


class OwnerAuthorizationTests(unittest.TestCase):
    """Builds on request and registry writes need the owner (docs/CI_ACCESS.md)."""

    def test_every_registry_writing_job_authorizes_each_attempt_first(self):
        checked=set()
        for path in sorted((ROOT/'.github/workflows').glob('*.yml')):
            workflow=path.read_text()
            for name,job in jobs(workflow).items():
                if ('packages: write' not in effective_permissions(workflow,job)
                        or re.search(r'^    uses: ',job,flags=re.M)):
                    continue
                with self.subTest(workflow=path.name,job=name):
                    checked.add(path.name+':'+name)
                    ordered=steps(job)
                    first=next((i for i,step in enumerate(ordered) if 'image/authorize.py' in step),None)
                    self.assertIsNotNone(first,'no owner authorization step')
                    # Nothing before the check builds, logs in or holds a
                    # persisted token.
                    for step in ordered[:first]:
                        self.assertIn('uses: actions/checkout@v4',step)
                        self.assertIn('persist-credentials: false',step)
                    for step in ordered:
                        if 'uses: actions/checkout@v4' in step:
                            self.assertIn('persist-credentials: false',step)
                    used=[i for i,step in enumerate(ordered) if any(use in step for use in REGISTRY_USE)]
                    self.assertTrue(used)
                    self.assertLess(first,min(used))
        self.assertEqual(checked,{
            'distribute.yml:distribute','images.yml:build','images.yml:promote',
            'test.yml:netem-extension','test.yml:capture-extension','test.yml:blockio-extension',
            'test.yml:clock-extension','test.yml:insmoder-extension','test.yml:promote-extension',
            'test.yml:promote-capture-extension','test.yml:promote-blockio-extension',
            'test.yml:promote-clock-extension','test.yml:promote-insmoder-extension'})

    def test_checker_writes_only_what_the_registry_decision_allows(self):
        test=jobs((ROOT/'.github/workflows/test.yml').read_text())
        for name in ('netem-extension','capture-extension','blockio-extension','clock-extension','insmoder-extension'):
            with self.subTest(job=name):
                job=test[name]
                self.assertIn('image/authorize.py registry --publish "$PUBLISH" --github-output "$GITHUB_OUTPUT"',job)
                self.assertNotIn('inputs.publish ||',job)
                for step in steps(job):
                    if any(use in step for use in ('docker/login-action','publish.py stage','extension-candidate-')):
                        self.assertRegex(step,r"if: steps\.registry\.outputs\.(publish|write) == 'true'")
        self.assertIn('BUILD_CACHE_WRITE: ${{ steps.registry.outputs.write }}',test['netem-extension'])
        for name,job in test.items():
            if name.startswith(('promote-','verify-published-','distribute-')):
                with self.subTest(job=name):
                    self.assertIn("    if: inputs.publish && github.ref == format('refs/heads/{0}', "
                                  "github.event.repository.default_branch)\n",job)

    def test_publication_credentials_stay_in_the_authorized_environment(self):
        for path in sorted((ROOT/'.github/workflows').glob('*.yml')):
            text=path.read_text()
            with self.subTest(workflow=path.name):
                if path.name!='distribute.yml':
                    self.assertNotIn('DOCKERHUB',text)
        distribute=jobs((ROOT/'.github/workflows/distribute.yml').read_text())['distribute']
        self.assertIn('    environment: publication\n',distribute)
        self.assertIn('image/authorize.py require --scope publication',distribute)
        redistribute=jobs((ROOT/'.github/workflows/redistribute.yml').read_text())['admit']
        self.assertIn('image/authorize.py require --scope publication',redistribute)

    def test_requested_checks_need_the_owner_on_every_attempt(self):
        command=(ROOT/'.github/workflows/ci-command.yml').read_text()
        self.assertIn('--triggering-actor "$GITHUB_TRIGGERING_ACTOR"',command)
        native=steps(jobs((ROOT/'.github/workflows/image-checks.yml').read_text())['native'])
        # The trusted revision checks the attempt before the head is checked out.
        self.assertNotIn('ref:',native[0])
        self.assertIn('image/authorize.py require --scope build',native[1])
        self.assertIn('ref: ${{ inputs.ref }}',native[2])

    def test_unattended_and_pull_request_runs_are_read_only(self):
        for name in ('published-health.yml','published-images.yml','published-extension.yml','image-checks.yml'):
            text=(ROOT/'.github/workflows'/name).read_text()
            with self.subTest(workflow=name):
                self.assertNotIn('packages: write',text)
                self.assertNotIn('secrets.DOCKERHUB',text)
        for path in sorted((ROOT/'.github/workflows').glob('*.yml')):
            with self.subTest(workflow=path.name):
                self.assertNotIn('pull_request_target',path.read_text())
                self.assertNotIn('workflow_run',path.read_text())
