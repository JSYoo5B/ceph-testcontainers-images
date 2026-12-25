import io
import contextlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock
from ci import cohort
from ci import request

def fixture(command='/ci run netem packet-faults on 18.2.0'):
    repo={'full_name':'owner/repo','owner':{'login':'Owner'}}
    event={'action':'created','repository':repo,'issue':{'number':7,'pull_request':{'url':'https://api.github.com/repos/owner/repo/pulls/7'}},'comment':{'id':123,'author_association':'OWNER','user':{'type':'User','login':'Owner'},'body':command}}
    pull={'number':7,'state':'open','base':{'repo':repo},'head':{'sha':'a'*40,'repo':repo}}
    return event,pull

class CommandTests(unittest.TestCase):
    def test_a_command_is_frozen_to_the_head_in_its_plain_words(self):
        self.assertEqual(request.select(*fixture()),{'sha':'a'*40,'command':'/ci run netem packet-faults on 18.2.0'})
        self.assertEqual(request.select(*fixture('Please check:\n/ci  run   clock on reef  \n'))['command'],'/ci run clock on reef')
        self.assertEqual(request.select(*fixture('/ci list'))['command'],'/ci list')

    def test_only_the_owner_may_request_or_retry_checks(self):
        # The owner's command, and its re-run by the owner, are accepted.
        self.assertIsNotNone(request.select(*fixture(),'owner'))
        for kind in ('member','collaborator','other-login','retry','unknown-retry'):
            e,p=fixture()
            triggering=None
            if kind in ('member','collaborator'):
                e['comment']['author_association']=kind.upper()
                e['comment']['user']['login']='helper'
            if kind=='other-login':e['comment']['user']['login']='helper'
            if kind=='retry':triggering='helper'
            if kind=='unknown-retry':triggering=''
            with self.subTest(kind=kind),self.assertRaisesRegex(ValueError,'Only the repository owner'):
                request.select(e,p,triggering)

    def test_unauthorized_forks_closed_and_bad_heads_are_refused(self):
        for kind in ('author','fork','closed','sha','number'):
            e,p=fixture()
            if kind=='author':e['comment']['author_association']='NONE'
            if kind=='fork':p['head']['repo']={'full_name':'fork/repo'}
            if kind=='closed':p['state']='closed'
            if kind=='sha':p['head']['sha']='main; bad'
            if kind=='number':p['number']=9
            with self.subTest(kind=kind),self.assertRaises(ValueError):request.select(e,p)

    def test_text_that_is_not_one_command_of_plain_words_is_refused(self):
        for command in ('/ci','/ci run','/ci publish','/ci run netem --publish','/ci run netem;id','/ci run $(id)',
                        '/ci run netem\n/ci run clock','/ci list all','/ci run '+'a'*100):
            with self.subTest(command=command),self.assertRaises(ValueError):request.select(*fixture(command))

    def test_plain_quoted_fenced_bot_and_edited_comments_are_ignored(self):
        for command in ('ordinary review','> /ci run netem','```sh\n/ci run netem\n```'):
            self.assertIsNone(request.select(*fixture(command)))
        for kind in ('bot','edited','issue'):
            e,p=fixture()
            if kind=='bot':e['comment']['user']['type']='Bot'
            if kind=='edited':e['action']='edited'
            if kind=='issue':e['issue'].pop('pull_request')
            self.assertIsNone(request.select(e,p))


class CohortBuildTests(unittest.TestCase):
    def run_cohort(self, *options, raising=(), no_plan=False, variant='official', code=0, versions={}):
        calls=[]
        def execute(command, check):
            self.assertTrue(check)
            calls.append([Path(command[0]).name,*command[1:]])
            name=calls[-1][0]
            if name in raising or name=='check-role' and command[1] in raising:
                raise cohort.subprocess.CalledProcessError(1, command)
            if name=='check-role':
                report=Path(command[command.index('--output-dir')+1])
                report.mkdir(parents=True)
                (report/'check-report.json').write_text(json.dumps({'images':{command[1]:{
                    'versions':{'ceph':{'release':versions.get(command[1],'20.2.4')}}}}}))
            if name=='extract-roles' and not no_plan:
                build=Path(command[command.index('--output-dir')+1])
                build.mkdir(parents=True)
                (build/'plan.json').write_text(json.dumps({'roles':{'mgr-modules':{'mgr_modules':['dashboard','influx','volumes'],
                    'mgr_modules_source_cannot_run':{'influx':'influxdb python module not found'}}}}))
        self.calls=calls
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(cohort.main(['--release','20.2.4','--variant',variant,'--architecture','amd64','--output',directory,*options],
                                         probe=lambda:'',execute=execute),code)
        return calls

    def test_a_cohort_is_extracted_then_each_role_is_checked_on_its_own(self):
        extract,*checks=self.run_cohort()
        self.assertEqual(extract[:6],['extract-roles',cohort.releases.official('20.2.4','amd64'),'--platform','linux/amd64',
                                      '--output-name','ceph-testcontainers:official-20.2.4'])
        self.assertEqual([command[:3] for command in checks],
                         [['check-role',role,'ceph-testcontainers:official-20.2.4-'+role] for role in cohort.releases.roles('official')])
        reports=[command[command.index('--output-dir')+1] for command in checks]
        self.assertEqual(len(set(reports)),len(checks))
        # A packaged module that cannot run in the source either is not required.
        self.assertEqual(checks[-1][-4:],['--mgr-module','dashboard','--mgr-module','volumes'])
        self.assertFalse(any('--mgr-module' in command for command in checks[:-1]))
        # Distribution variants build their source first and publish no mgr-modules role.
        source,extract,*checks=self.run_cohort(variant='debian-12')
        self.assertEqual(source,['build-source','debian-12','20.2.4','--platform','linux/amd64'])
        self.assertEqual(extract[1],'ceph-source:debian12-20.2.4')
        self.assertFalse(any('mgr-module' in item for command in checks for item in command))

    def test_only_checked_images_are_saved(self):
        save=self.run_cohort('--save','images.tar')[-1]
        self.assertEqual(save[:4],['docker','save','--output','images.tar'])
        self.assertEqual(set(save[4:]),set(cohort.image_tags('20.2.4','official').values()))
        for variant,failed in (('debian-12','build-source'),('official','extract-roles')):
            with self.subTest(failed=failed),self.assertRaises(cohort.subprocess.CalledProcessError):
                self.run_cohort('--save','images.tar',raising=(failed,),variant=variant)

    def test_a_failed_role_check_fails_the_cohort_after_every_role_was_checked(self):
        calls=self.run_cohort('--save','images.tar',raising=('client',),code=1)
        self.assertEqual([command[1] for command in calls if command[0]=='check-role'],list(cohort.releases.roles('official')))
        self.assertNotIn('docker',[command[0] for command in calls])

    def test_a_role_with_another_release_fails_the_cohort_without_saving(self):
        errors=io.StringIO()
        with contextlib.redirect_stderr(errors):
            calls=self.run_cohort('--save','images.tar',versions={'rgw':'20.2.3'},code=1)
        self.assertEqual([command[1] for command in calls if command[0]=='check-role'],list(cohort.releases.roles('official')))
        self.assertNotIn('docker',[command[0] for command in calls])
        self.assertIn('The rgw image has Ceph 20.2.3, not 20.2.4',errors.getvalue())

    def test_a_build_without_the_mgr_inventory_fails(self):
        with self.assertRaises(FileNotFoundError):
            self.run_cohort(no_plan=True)


class CohortPreflightTests(unittest.TestCase):
    def run_ci(self, release, variant, architecture, levels):
        calls = []
        def probe():
            if isinstance(levels, Exception):
                raise levels
            return levels
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(cohort, 'checked_mgr_modules', return_value=['volumes']):
            code = cohort.main(['--release', release, '--variant', variant, '--architecture', architecture,
                            '--output', directory],
                           probe=probe, execute=lambda command, check: calls.append(command))
            record = json.loads((Path(directory) / 'preflight.json').read_text())
        return code, record, calls

    def test_umbrella_official_amd64_needs_x86_64_v3_before_any_build(self):
        v2 = '  x86-64-v2 (supported, searched)\n  x86-64-v3\n'
        v3 = '  x86-64-v3 (supported, searched)\n  x86-64-v2 (supported, searched)\n'
        for levels in (v2, OSError('no loader')):
            with self.subTest(levels=levels):
                code, record, calls = self.run_ci('21.2.0', 'official', 'amd64', levels)
                self.assertEqual((code, record['status'], calls), (cohort.INELIGIBLE, 'environment_ineligible', []))
        code, record, calls = self.run_ci('21.2.0', 'official', 'amd64', v3)
        self.assertEqual((code, record['status'], len(calls)), (0, 'passed', 8))
        # Other cohorts never consult the CPU probe.
        for release, variant, architecture in (('21.2.0', 'official', 'arm64'), ('21.2.0', 'debian-12', 'amd64'),
                                               ('20.2.4', 'official', 'amd64')):
            code, record, calls = self.run_ci(release, variant, architecture, OSError('not consulted'))
            self.assertEqual((code, record['status']), (0, 'passed'))
            self.assertTrue(calls)

    def test_unavailable_cohorts_are_refused_before_any_build(self):
        for release, variant in (('19.2.0', 'debian-12'), ('19.2.6', 'ubuntu-22.04')):
            with self.subTest(release=release):
                code, record, calls = self.run_ci(release, variant, 'arm64', '')
                self.assertEqual((code, record['status'], calls), (2, 'unavailable', []))
                self.assertIn('unavailable', record['reason'])
