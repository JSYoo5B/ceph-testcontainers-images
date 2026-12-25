import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
import ci
import ci_command

def fixture(command='/ci run netem packet-faults on 18.2.0'):
    repo={'full_name':'owner/repo','owner':{'login':'Owner'}}
    event={'action':'created','repository':repo,'issue':{'number':7,'pull_request':{'url':'https://api.github.com/repos/owner/repo/pulls/7'}},'comment':{'id':123,'author_association':'OWNER','user':{'type':'User','login':'Owner'},'body':command}}
    pull={'number':7,'state':'open','base':{'repo':repo},'head':{'sha':'a'*40,'repo':repo}}
    return event,pull

class CommandTests(unittest.TestCase):
    def test_a_command_is_frozen_to_the_head_in_its_plain_words(self):
        self.assertEqual(ci_command.select(*fixture()),{'sha':'a'*40,'command':'/ci run netem packet-faults on 18.2.0'})
        self.assertEqual(ci_command.select(*fixture('Please check:\n/ci  run   clock on reef  \n'))['command'],'/ci run clock on reef')
        self.assertEqual(ci_command.select(*fixture('/ci list'))['command'],'/ci list')

    def test_only_the_owner_may_request_or_retry_checks(self):
        # The owner's command, and its re-run by the owner, are accepted.
        self.assertIsNotNone(ci_command.select(*fixture(),'owner'))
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
                ci_command.select(e,p,triggering)

    def test_unauthorized_forks_closed_and_bad_heads_are_refused(self):
        for kind in ('author','fork','closed','sha','number'):
            e,p=fixture()
            if kind=='author':e['comment']['author_association']='NONE'
            if kind=='fork':p['head']['repo']={'full_name':'fork/repo'}
            if kind=='closed':p['state']='closed'
            if kind=='sha':p['head']['sha']='main; bad'
            if kind=='number':p['number']=9
            with self.subTest(kind=kind),self.assertRaises(ValueError):ci_command.select(e,p)

    def test_text_that_is_not_one_command_of_plain_words_is_refused(self):
        for command in ('/ci','/ci run','/ci publish','/ci run netem --publish','/ci run netem;id','/ci run $(id)',
                        '/ci run netem\n/ci run clock','/ci list all','/ci run '+'a'*100):
            with self.subTest(command=command),self.assertRaises(ValueError):ci_command.select(*fixture(command))

    def test_plain_quoted_fenced_bot_and_edited_comments_are_ignored(self):
        for command in ('ordinary review','> /ci run netem','```sh\n/ci run netem\n```'):
            self.assertIsNone(ci_command.select(*fixture(command)))
        for kind in ('bot','edited','issue'):
            e,p=fixture()
            if kind=='bot':e['comment']['user']['type']='Bot'
            if kind=='edited':e['action']='edited'
            if kind=='issue':e['issue'].pop('pull_request')
            self.assertIsNone(ci_command.select(e,p))


class CohortBuildTests(unittest.TestCase):
    def run_ci(self, *options, raising=None, no_plan=False, variant='official'):
        calls=[]
        def execute(command, check):
            calls.append((command, check))
            name='check' if '--output-dir' in command else command[0]
            if name==raising:
                raise ci.subprocess.CalledProcessError(1, command)
            if name=='make' and not no_plan:
                build=Path(next(item for item in command if item.startswith('ROLE_OUTPUT=')).split('=',1)[1])
                build.mkdir(parents=True)
                (build/'plan.json').write_text(json.dumps({'roles':{'mgr-modules':{'mgr_modules':['dashboard','influx','volumes'],
                    'mgr_modules_source_cannot_run':{'influx':'influxdb python module not found'}}}}))
        with tempfile.TemporaryDirectory() as directory:
            code=ci.main(['--release','20.2.4','--variant',variant,'--architecture','amd64','--output',directory,*options],
                         probe=lambda:'',execute=execute)
        self.assertEqual(code,0)
        self.assertTrue(all(check for _,check in calls))
        return [command for command,_ in calls]

    def test_a_cohort_is_built_then_checked_with_its_packaged_modules(self):
        build,quick=self.run_ci()
        self.assertIn('ROLE_CHECK=none',build)
        self.assertNotIn('--full',quick)
        for item in ('linux/amd64','all=ceph-testcontainers:official-20.2.4-all',
                     'mgr-modules=ceph-testcontainers:official-20.2.4-mgr-modules'):
            self.assertIn(item,quick)
        # A packaged module that cannot run in the source either is not required.
        self.assertEqual(quick[-4:],['--mgr-module','dashboard','--mgr-module','volumes'])
        # Distribution variants publish no mgr-modules role.
        _,quick=self.run_ci(variant='debian')
        self.assertFalse(any('mgr-module' in item for item in quick))

    def test_only_checked_images_are_saved(self):
        save=self.run_ci('--save','images.tar')[-1]
        self.assertEqual(save[:4],['docker','save','--output','images.tar'])
        self.assertEqual(set(save[4:]),set(ci.image_tags('20.2.4','official').values()))
        for failed in ('make','check'):
            with self.subTest(failed=failed),self.assertRaises(ci.subprocess.CalledProcessError):
                self.run_ci('--save','images.tar',raising=failed)

    def test_a_build_without_the_mgr_inventory_fails(self):
        with self.assertRaises(FileNotFoundError):
            self.run_ci(no_plan=True)


class CohortPreflightTests(unittest.TestCase):
    def run_ci(self, release, variant, architecture, levels):
        calls = []
        def probe():
            if isinstance(levels, Exception):
                raise levels
            return levels
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(ci, 'checked_mgr_modules', return_value=['volumes']):
            code = ci.main(['--release', release, '--variant', variant, '--architecture', architecture,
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
                self.assertEqual((code, record['status'], calls), (ci.INELIGIBLE, 'environment_ineligible', []))
        code, record, calls = self.run_ci('21.2.0', 'official', 'amd64', v3)
        self.assertEqual((code, record['status'], len(calls)), (0, 'passed', 2))
        # Other cohorts never consult the CPU probe.
        for release, variant, architecture in (('21.2.0', 'official', 'arm64'), ('21.2.0', 'debian', 'amd64'),
                                               ('20.2.4', 'official', 'amd64')):
            code, record, calls = self.run_ci(release, variant, architecture, OSError('not consulted'))
            self.assertEqual((code, record['status'], len(calls)), (0, 'passed', 2))

    def test_unavailable_cohorts_are_refused_before_any_build(self):
        for release, variant in (('19.2.0', 'debian'), ('19.2.6', 'ubuntu')):
            with self.subTest(release=release):
                code, record, calls = self.run_ci(release, variant, 'arm64', '')
                self.assertEqual((code, record['status'], calls), (2, 'unavailable', []))
                self.assertIn('unavailable', record['reason'])
