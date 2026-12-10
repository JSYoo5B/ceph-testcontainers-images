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

    def test_images_select_catalogued_releases_and_promote_each_independently(self):
        workflow=(ROOT/'.github/workflows/images.yml').read_text()
        inputs=workflow[workflow.index('    inputs:'):workflow.index('permissions:')]
        self.assertIn('      releases:\n        type: string\n',inputs)
        self.assertIn("default: '20.2.4'",inputs)
        for removed in ('      release:','      mode:','choice'):
            self.assertNotIn(removed,inputs)
        self.assertIn('image/releases.py plan --releases "$RELEASES"',workflow)
        self.assertIn('matrix: ${{ fromJSON(needs.unit.outputs.matrix) }}',workflow)
        promote=workflow[workflow.index('  promote:'):]
        # A failed cohort of one release must not stop the others' promotion.
        self.assertIn('if: always() &&',promote)
        self.assertIn("needs.unit.result == 'success'",promote)
        self.assertIn('for release in',promote)
        self.assertIn('image/publish.py promote --release "$release"',promote)
        self.assertIn('image/publish.py health --promotion',promote)
        self.assertIn('[ "${#incomplete[@]}" -eq 0 ]',promote)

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
        # One release's failed promotion must not stop the others' distribution.
        self.assertIn("needs.promote.result == 'failure'",distribute)
        self.assertIn('    uses: ./.github/workflows/distribute.yml\n',distribute)
        self.assertIn('      artifact: promotions\n',distribute)
        test=jobs((ROOT/'.github/workflows/test.yml').read_text())
        promotions=[name for name in test if name.startswith('promote-')]
        self.assertEqual(len(promotions),5)
        for promote in promotions:
            with self.subTest(job=promote):
                distribution=[job for job in test.values() if '    needs: '+promote+'\n' in job
                              and 'distribute.yml' in job]
                self.assertEqual(len(distribution),1)
                # It runs exactly when the promotion runs, with the Docker Hub secrets.
                condition=[line for line in test[promote].splitlines() if line.startswith('    if: ')][0]
                self.assertIn(condition+'\n',distribution[0])
                self.assertIn('DOCKERHUB_TOKEN: ${{ secrets.DOCKERHUB_TOKEN }}',distribution[0])
        workflow=(ROOT/'.github/workflows/distribute.yml').read_text()
        self.assertIn('    concurrency:\n      group: images-distribution-${{ inputs.subject }}\n'
                      '      cancel-in-progress: false\n',workflow)
        self.assertIn('image/distribute.py distribute --promotion',workflow)
        self.assertIn('incomplete.txt',workflow)
        self.assertNotIn('docker buildx build',workflow)
        self.assertIn('image/distribute.py health',(ROOT/'.github/workflows/published-health.yml').read_text())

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
