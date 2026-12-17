"""Keep ordinary CI bounded and review-selected image execution read-only."""
import fnmatch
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
        build=jobs(workflow)['build']
        stage=build[build.index('image/publish.py stage'):build.index('actions/upload-artifact')]
        # Staging is gated by the quick report; the functional summary is only recorded.
        self.assertIn('--report "$RUNNER_TEMP/images/quick/check-report.json"',stage)
        self.assertIn('--functional-summary "$RUNNER_TEMP/images/functional-summary.json"',stage)
        self.assertNotIn('full/check-report.json',stage)
        # Every report is uploaded.
        self.assertIn('${{ runner.temp }}/images\n',workflow)
        self.assertIn('needs: [unit, build]',workflow)
        # Only a publication builds in the writable job; other runs check.
        self.assertIn('    if: inputs.publish && ',build)
        self.assertIn('    needs: unit\n',jobs(workflow)['check'])
        self.assertIn('--scope full',jobs(workflow)['check'])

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
        shared = jobs((ROOT/'.github/workflows/publish-helper.yml').read_text())
        for helper in ('netem', 'capture', 'blockio', 'clock', 'insmoder'):
            caller = test['publish-' + helper]
            self.assertIn('    needs: ' + helper + '-extension\n', caller)
            self.assertIn('    if: inputs.publish && ', caller)
            self.assertIn('    uses: ./.github/workflows/publish-helper.yml\n', caller)
            self.assertIn('      helper: ' + helper + '\n', caller)
            artifact = 'extension-promotion' if helper == 'netem' else 'extension-' + helper + '-promotion'
            self.assertIn('      promotion: ' + artifact + '\n', caller)
        distribution = shared['distribute-extension']
        self.assertIn('    needs: promote-extension\n', distribution)
        self.assertIn('      artifact: ${{ inputs.promotion }}\n', distribution)
        self.assertIn('      subject: ${{ inputs.helper }}\n      lock: ${{ inputs.helper }}\n', distribution)
        self.assertIn('      actions: read\n', distribution)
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


OWNER_GATE='github.actor == github.repository_owner && github.triggering_actor == github.repository_owner'
DEFAULT_REF="github.ref == format('refs/heads/{0}', github.event.repository.default_branch)"
REGISTRY_USE=('docker/login-action','publish.py stage','publish.py promote','distribute.py distribute',
              'BUILD_CACHE_WRITE','secrets.DOCKERHUB')


class OwnerAuthorizationTests(unittest.TestCase):
    """Builds on request and registry writes need the owner (docs/CI_ACCESS.md)."""

    def test_only_authorized_default_branch_jobs_hold_a_writable_token(self):
        """A job, or a reusable workflow call, with packages: write must be
        selected only for an attempt that the owner started on the default
        branch: a pull request, an unpublished build or check, another ref or
        another user's attempt or retry gets a read-only token."""
        writers=set()
        for path in sorted((ROOT/'.github/workflows').glob('*.yml')):
            workflow=path.read_text()
            called_only='\n  workflow_call:' in workflow and not re.search(r'^  (workflow_dispatch|push|pull_request|schedule|issue_comment):',workflow,flags=re.M)
            for name,job in jobs(workflow).items():
                if 'packages: write' not in effective_permissions(workflow,job):
                    continue
                writers.add(path.name+':'+name)
                if called_only:
                    # A reusable workflow's token is capped by its callers,
                    # which this test checks as writers of their own.
                    continue
                with self.subTest(workflow=path.name,job=name):
                    condition=re.search(r'^    if: (.*)$',job,flags=re.M)
                    self.assertIsNotNone(condition,'a writable job without a condition')
                    for term in (OWNER_GATE,DEFAULT_REF):
                        self.assertIn(term,condition.group(1))
                    self.assertNotIn('||',condition.group(1))
        self.assertEqual(writers,{
            'distribute.yml:distribute','images.yml:build','images.yml:promote','images.yml:distribute',
            'redistribute.yml:distribute','test.yml:netem-build-cache','publish-helper.yml:stage-extension',
            'publish-helper.yml:promote-extension','publish-helper.yml:distribute-extension',
            'test.yml:publish-netem','test.yml:publish-capture','test.yml:publish-blockio',
            'test.yml:publish-clock','test.yml:publish-insmoder'})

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
        self.assertEqual(len(checked),6)

    def test_check_jobs_are_read_only_and_hand_the_tested_helper_to_stage_jobs(self):
        test=jobs((ROOT/'.github/workflows/test.yml').read_text())
        shared=(ROOT/'.github/workflows/publish-helper.yml').read_text()
        for name in ('netem-extension','capture-extension','clock-probe-extension','blockio-extension',
                     'clock-extension','insmoder-extension'):
            with self.subTest(job=name):
                job=test[name]
                self.assertNotIn('permissions:',job)
                for use in REGISTRY_USE+('publish.py stage',):
                    self.assertNotIn(use,job)
        for helper in ('netem','capture','blockio','clock','insmoder'):
            with self.subTest(helper=helper):
                check=steps(test[helper+'-extension'])
                # A publication the owner did not request on the default
                # branch fails before the build.
                refuse=next(i for i,step in enumerate(check) if 'image/authorize.py require --scope publication' in step)
                self.assertIn('if: inputs.publish\n',check[refuse])
                self.assertLess(refuse,next(i for i,step in enumerate(check) if 'docker/setup-buildx-action' in step))
                kept=[step for step in check if 'extension-tested-'+helper+'-' in step or 'docker save' in step]
                self.assertEqual(len(kept),2)
                for step in kept:
                    self.assertIn('if: inputs.publish\n',step)
                chain = jobs(shared.replace('${{ inputs.helper }}', helper))
                job = chain['stage-extension']
                self.assertIn('name: extension-tested-'+helper+'-${{ matrix.architecture }}', job)
                self.assertIn('--report "$RUNNER_TEMP/tested/report/extension-report.json"', job)
                ordered=steps(job)
                load=next(i for i,step in enumerate(ordered) if 'docker load -i "$RUNNER_TEMP/tested/image.tar"' in step)
                staged=next(i for i,step in enumerate(ordered) if 'publish.py stage-extension' in step)
                self.assertLess(load,staged)
                self.assertNotIn('docker buildx build',job)
                self.assertNotIn('make ',job)
                self.assertIn('--extension '+helper+' ',ordered[staged])
                promote = chain['promote-extension']
                self.assertIn('    needs: stage-extension\n', promote)
                self.assertIn('pattern: extension-candidate-'+helper+'-*\n', promote)
                self.assertIn('promote-extension --extension '+helper+' --candidates', promote)
                self.assertIn('name: ${{ inputs.promotion }}', promote)
                verify = chain['verify-published-extension']
                self.assertIn('    needs: promote-extension\n', verify)
                self.assertIn('      extension: '+helper+'\n', verify)
                self.assertIn('images: ${{ needs.promote-extension.outputs.images }}', verify)
        cache=test['netem-build-cache']
        self.assertIn("BUILD_CACHE_WRITE: 'true'",cache)
        self.assertIn("github.event_name != 'pull_request'",cache)
        self.assertNotIn('BUILD_CACHE_WRITE',test['netem-extension'])
        images=jobs((ROOT/'.github/workflows/images.yml').read_text())
        self.assertIn('    if: ${{ !inputs.publish }}\n',images['check'])
        self.assertNotIn('permissions:',images['check'])
        for use in REGISTRY_USE+('publish.py stage',):
            self.assertNotIn(use,images['check'])

    def test_artifacts_another_job_reads_outlive_the_re_run_window(self):
        """GitHub re-runs a failed job up to 30 days after its run, and the
        retry reads the artifacts of the run's earlier jobs."""
        def glob(name):
            return re.sub(r'\$\{\{[^}]*\}\}','*',name.strip())
        def fields(step,key):
            return [glob(value) for value in re.findall(r'^\s+'+key+r': (.+)$',step,flags=re.M)]
        workflows={path.name:path.read_text() for path in sorted((ROOT/'.github/workflows').glob('*.yml'))}
        shared = workflows.pop('publish-helper.yml')
        for caller in jobs(workflows['test.yml']).values():
            if 'uses: ./.github/workflows/publish-helper.yml' in caller:
                helper = fields(caller, 'helper')[0]
                promotion = fields(caller, 'promotion')[0]
                workflows[helper] = shared.replace('${{ inputs.helper }}', helper).replace(
                    '${{ inputs.promotion }}', promotion)
        # Artifacts that the reusable distribution reads are named by its callers.
        called=[glob(value) for text in workflows.values() for value in re.findall(r'^      artifact: (.+)$',text,flags=re.M)]
        checked=set()
        for name,text in workflows.items():
            consumed=[value for source in ([text] if name != "test.yml" else list(workflows.values())) for job in jobs(source).values() for step in steps(job) if 'actions/download-artifact' in step
                      for value in fields(step,'name')+fields(step,'pattern') if value!='*']+called
            for job_name,job in jobs(text).items():
                # A run without publish has no promotion to read its artifacts.
                if (name,job_name)==('images.yml','check'):
                    continue
                for step in steps(job):
                    if 'actions/upload-artifact' not in step:
                        continue
                    uploaded=fields(step,'name')[0]
                    sample=uploaded.replace('*','x')
                    if any(fnmatch.fnmatchcase(sample,value) or fnmatch.fnmatchcase(value.replace('*','x'),uploaded)
                           for value in consumed):
                        checked.add(name+':'+uploaded)
                        with self.subTest(workflow=name,artifact=uploaded):
                            self.assertIn('retention-days: 30\n',step)
        for artifact in ('test.yml:extension-tested-netem-*','capture:extension-candidate-capture-*',
                         'netem:extension-promotion','images.yml:images-*-*-*','images.yml:promotions',
                         'distribute.yml:distributions-*'):
            self.assertIn(artifact,checked)

    def test_a_failed_stage_keeps_its_record_and_a_rerun_check_replaces_its_image(self):
        test=jobs((ROOT/'.github/workflows/test.yml').read_text())
        for helper in ('netem','capture','blockio','clock','insmoder'):
            with self.subTest(helper=helper):
                tested=next(step for step in steps(test[helper+'-extension']) if 'extension-tested-'+helper+'-' in step)
                self.assertIn('overwrite: true\n',tested)
                stage=jobs((ROOT/'.github/workflows/publish-helper.yml').read_text().replace('${{ inputs.helper }}', helper))['stage-extension']
                failed=next(step for step in steps(stage) if 'extension-stage-'+helper+'-' in step)
                self.assertIn('if: failure()\n',failed)
                self.assertIn('path: ${{ runner.temp }}/candidate/\n',failed)

    def test_publication_credentials_stay_in_the_authorized_environment(self):
        named_secrets = ('    secrets:\n'
                         '      DOCKERHUB_USERNAME: ${{ secrets.DOCKERHUB_USERNAME }}\n'
                         '      DOCKERHUB_TOKEN: ${{ secrets.DOCKERHUB_TOKEN }}\n')
        expected_calls = {'images.yml': 1, 'redistribute.yml': 1, 'test.yml': 5, 'publish-helper.yml': 1}
        workflows = ROOT / '.github/workflows'
        for path in sorted(workflows.glob('*.yml')):
            if path.name == 'distribute.yml':
                continue
            with self.subTest(workflow=path.name):
                text = path.read_text()
                target = 'publish-helper.yml' if path.name == 'test.yml' else 'distribute.yml'
                call = '    uses: ./.github/workflows/' + target + '\n'
                if path.name == 'publish-helper.yml':
                    declaration = ('    secrets:\n'
                                   '      DOCKERHUB_USERNAME:\n        required: true\n'
                                   '      DOCKERHUB_TOKEN:\n        required: true\n')
                    self.assertIn(declaration, text)
                    text = text.replace(declaration, '', 1)
                self.assertEqual(text.count(call + named_secrets), expected_calls.get(path.name, 0))
                self.assertNotIn('DOCKERHUB', text.replace(call + named_secrets, call))
                self.assertNotIn('secrets: inherit', text)
        workflow = (workflows / 'distribute.yml').read_text()
        self.assertIn('  workflow_call:\n    secrets:\n'
                      '      DOCKERHUB_USERNAME:\n        required: true\n'
                      '      DOCKERHUB_TOKEN:\n        required: true\n', workflow)
        distribute = jobs(workflow)['distribute']
        self.assertIn('    environment: publication\n', distribute)
        self.assertLess(distribute.index('image/authorize.py require --scope publication'),
                        distribute.index('id: dockerhub-login'))
        self.assertIn('      - name: Log in to Docker Hub\n        id: dockerhub-login\n'
                      '        uses: docker/login-action@v3\n        continue-on-error: true\n', distribute)
        self.assertIn("if: ${{ !cancelled() && steps.dockerhub-login.outcome == 'failure' }}\n"
                      '        run: exit 1\n', distribute)
        self.assertLess(distribute.index('uses: actions/upload-artifact'), distribute.index('Report failed Docker Hub login'))
        redistribute = jobs((workflows / 'redistribute.yml').read_text())['admit']
        self.assertIn('image/authorize.py require --scope publication', redistribute)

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
