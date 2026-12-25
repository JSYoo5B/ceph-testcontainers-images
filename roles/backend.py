"""Resolve installed package closures offline for the roles assembler."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

def run(args):
    return subprocess.check_output(args, universal_newlines=True).splitlines()

def load(kind, analyze):
    if kind == "rpm":
        return analyze.installed_inventory(), analyze.closure, analyze.BASE + ("procps-ng",)
    inventory = {}
    if kind == "deb":
        for line in run(["dpkg-query", "-W", "-f=${Package}\t${Architecture}\t${Version}\t${Depends}\t${Pre-Depends}\t${Provides}\t${Essential}\t${source:Package}\t${source:Version}\n"]):
            name, arch, version, deps, pre, provides, essential, source, source_version = line.split("\t")
            listing = next((p for p in [Path('/var/lib/dpkg/info')/(name+'.list'), Path('/var/lib/dpkg/info')/(name+':'+arch+'.list')] if p.exists()), None)
            if listing is None:
                continue
            files = listing.read_text().splitlines()
            inventory[name] = dict(files=files, licenses={p for p in files if p.endswith('/copyright')}, version=version,
                                   source_rpm=source+'='+source_version, vendor='Debian package source',
                                   depends=deps+','+pre, provides=provides, essential=essential=='yes')
        aliases = {name: name for name in inventory}
        for name, pkg in inventory.items():
            for item in pkg['provides'].split(','):
                key = item.strip().split(' ')[0]
                if key:
                    aliases.setdefault(key, name)
        def closure(names):
            selected, todo = set(), list(names) + [n for n,p in inventory.items() if p['essential']]
            while todo:
                name = todo.pop()
                if name in selected:
                    continue
                if name not in inventory:
                    raise RuntimeError('Missing installed package '+name)
                selected.add(name)
                for dep in inventory[name]['depends'].split(','):
                    if not dep.strip():
                        continue
                    choices = [re.split(r'\s|:', p.strip())[0] for p in dep.split('|')]
                    match = next((aliases[p] for p in choices if p in aliases), None)
                    if match is None:
                        raise RuntimeError('Unresolved installed dependency '+name+': '+dep)
                    todo.append(match)
            return selected
        return inventory, closure, ('bash','coreutils','hostname','mawk','ca-certificates','base-files','base-passwd','procps')
    if kind != "apk":
        raise RuntimeError('Unknown package backend '+kind)
    for record in Path('/lib/apk/db/installed').read_text().strip().split('\n\n'):
        fields, files, directory = {}, [], ''
        for line in record.splitlines():
            key, sep, value = line.partition(':')
            if not sep:
                continue
            fields[key] = value
            if key == 'F':
                directory = value
                files.append('/'+value)
            elif key == 'R':
                files.append('/'+directory+'/'+value)
        if 'P' in fields:
            inventory[fields['P']] = dict(files=files, licenses={p for p in files if '/licenses/' in p}, version=fields['V'],
                source_rpm=fields.get('o',fields['P'])+'@'+fields.get('c','unknown'), vendor='Alpine aports; SPDX '+fields.get('L','unknown'))
    original = Path('/etc/apk/world').read_text().splitlines()
    def closure(names):
        # APK's own installed solver handles soname providers and versioned
        # virtual dependencies; never infer those from package names.
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root/'lib/apk/db').mkdir(parents=True)
            (root/'etc/apk').mkdir(parents=True)
            shutil.copyfile('/lib/apk/db/installed',root/'lib/apk/db/installed')
            (root/'etc/apk/world').write_text('\n'.join(original)+'\n')
            command = ['apk','--root',folder,'--no-scripts','--no-network']
            run(command+['add',*names])
            remove = [re.split(r'[<>=~]',p)[0] for p in original if re.split(r'[<>=~]',p)[0] not in names]
            if remove:
                run(command+['del',*remove])
            return set(re.findall(r'^P:(.+)$',(root/'lib/apk/db/installed').read_text(),re.M))
    return inventory, closure, ('ca-certificates','coreutils','procps')


# Where the package manager of a backend records installed packages. The
# source's record lists every package of the source image, so no role copies
# it; each role image carries its own subset (write_package_database). The
# experimental apk backend writes none.
RPM_DATABASES = ('/var/lib/rpm', '/usr/lib/sysimage/rpm')
DPKG_STATUS = '/var/lib/dpkg/status'


def in_package_database(kind, path):
    """Whether a source path belongs to the source's package database."""
    if kind == 'rpm':
        return any(path.startswith(database + '/') for database in RPM_DATABASES)
    if kind == 'deb':
        return path in (DPKG_STATUS, DPKG_STATUS + '-old')
    return False


def write_rpm_database(selected, root):
    """Write the source RPM database reduced to the selected packages under
    root, at the source's database path; return that path. Only database
    records are removed: no package script, trigger or file is touched."""
    source = os.path.realpath(run(['rpm', '--eval', '%_dbpath'])[0].strip())
    selected = sorted(set(selected))
    with tempfile.TemporaryDirectory() as scratch:
        database = os.path.join(scratch, 'rpm')
        shutil.copytree(source, database, symlinks=True)
        query = ['rpm', '--dbpath', database, '-qa', '--qf', '%{NAME}\n']
        installed = set(run(query))
        if set(selected) - installed:
            raise RuntimeError('RPM database lacks role packages: ' + ', '.join(sorted(set(selected) - installed)))
        drop = sorted(installed - set(selected))
        if drop:
            subprocess.run(['rpm', '--dbpath', database, '-e', '--justdb', '--nodeps', '--noscripts',
                            '--notriggers', '--allmatches', *drop], check=True, stdout=subprocess.DEVNULL)
        subprocess.run(['rpmdb', '--dbpath', database, '--rebuilddb'], check=True)
        kept = sorted(run(query))
        if kept != selected:
            raise RuntimeError('Reduced RPM database differs from the role packages')
        target = Path(root) / source.lstrip('/')
        target.mkdir(parents=True)
        for name in sorted(os.listdir(database)):
            entry = os.path.join(database, name)
            if not os.path.isfile(entry) or os.path.islink(entry):
                raise RuntimeError('Unexpected RPM database entry: ' + name)
            shutil.copyfile(entry, target / name)
            (target / name).chmod(0o644)
    return source


def write_dpkg_status(selected, root, status=DPKG_STATUS):
    """Write dpkg's status reduced to the selected installed packages under
    root; return its path."""
    kept, names = [], []
    for stanza in re.split(r'\n[ \t]*\n', Path(status).read_text()):
        name = re.search(r'^Package:[ \t]*(\S+)[ \t]*$', stanza, re.M)
        state = re.search(r'^Status:[ \t]*(.+?)[ \t]*$', stanza, re.M)
        if name and name.group(1) in selected and state and state.group(1) == 'install ok installed':
            kept.append(stanza.strip('\n'))
            names.append(name.group(1))
    if sorted(names) != sorted(set(selected)):
        raise RuntimeError('dpkg status differs from the role packages: ' + ', '.join(
            sorted(set(selected).symmetric_difference(names))[:20]))
    target = Path(root) / status.lstrip('/')
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text('\n\n'.join(kept) + '\n')
    target.chmod(0o644)
    return status


def write_package_database(kind, selected, root):
    """Write the role's own package database under root; return its path."""
    if kind == 'rpm':
        return write_rpm_database(selected, root)
    if kind == 'deb':
        return write_dpkg_status(selected, root)
    raise RuntimeError('No package database for backend ' + kind)


def mgr_modules(inventory):
    """The MGR modules an installed source ships, by the package that owns each.

    The module path is the directory of the packaged mgr_module.py, and a
    module is a directory there with its own module.py. Returns (path,
    {module: package}); the path is None when no package ships mgr_module.py.
    """
    owners = {}
    paths = {str(Path(p).parent) for pkg in inventory.values() for p in pkg.get('files', ())
             if Path(p).name == 'mgr_module.py'}
    if not paths:
        return None, {}
    if len(paths) != 1:
        raise RuntimeError('Ambiguous MGR module paths: ' + ', '.join(sorted(paths)))
    root = paths.pop()
    for name, pkg in inventory.items():
        for p in pkg.get('files', ()):
            path = Path(p)
            if path.name == 'module.py' and str(path.parent.parent) == root:
                module = path.parent.name
                if owners.setdefault(module, name) != name:
                    raise RuntimeError('MGR module %s is owned by two packages' % module)
    return root, owners


# The packages of required MGR modules that Umbrella moved out of
# ceph-mgr-modules-core: mirroring and snap_schedule. volumes and rbd_support
# stay in modules-core.
SPLIT_MGR_PACKAGES = ('ceph-mgr-mirroring', 'ceph-mgr-snap-schedule')
# What the required MGR modules of some Debian and Ubuntu packages import
# without a dependency on it: volumes needs distutils up to Squid, and
# mgr_util needs bcrypt up to Reef 18.2.2.
UNDECLARED_MGR_IMPORTS = ('python3-distutils', 'python3-bcrypt')

def roots(kind, inventory):
    if kind == 'apk':
        # Alpine names the packages after the major version: ceph18, ceph19.
        majors = {match[1] for match in (re.fullmatch(r'ceph([0-9]+)-common', name) for name in inventory) if match}
        if len(majors) != 1:
            raise RuntimeError('Expected the packages of one Ceph major version, not of ' + (', '.join(sorted(majors)) or 'none'))
        n, = majors
        return {
            # Alpine splits ceph-bluestore-tool and the other offline OSD tools into
            # ceph<n>-osd-tools; the role filter selects the supported store tools.
            'essential': (f'ceph{n}-mon', f'ceph{n}-mgr', f'ceph{n}-osd-daemon', f'ceph{n}-osd-tools', f'ceph{n}-common', 'py3-setuptools'),
            'client': (f'ceph{n}-common', f'ceph{n}-base', f'py3-cephfs{n}', f'libradosstriper{n}', 'cryptsetup'),
            'cephfs': (f'ceph{n}-mds', f'cephfs{n}-mirror', f'ceph{n}-common', f'ceph{n}-utils', f'py3-cephfs{n}'),
            'rbd-aux': (f'ceph{n}', f'rbd-mirror{n}', f'ceph{n}-common', f'py3-rbd{n}', 'findutils', 'flock'),
            'rgw': (f'ceph{n}-radosgw', f'ceph{n}-common'),
        }
    common = ('ceph-common','python3-cephfs')
    result = {
        'essential': ('ceph-mon','ceph-mgr','ceph-osd','ceph-common'),
        'client': common+('ceph-base','libradosstriper1','cryptsetup' if kind=='rpm' else 'cryptsetup-bin'),
        'cephfs': common+('ceph-mds','cephfs-mirror'),
        'rbd-aux': ('ceph-common','rbd-mirror','ceph-immutable-object-cache'),
        'rgw': ('ceph-radosgw' if kind=='rpm' else 'radosgw','ceph-common'),
    }
    # Umbrella split the required mirroring and snap_schedule modules out of
    # modules-core. Select each one's own installed package instead of
    # weakening the module check; older sources keep their original closure
    # and an absent module still fails.
    extra = SPLIT_MGR_PACKAGES + (UNDECLARED_MGR_IMPORTS if kind == 'deb' else ())
    result['essential'] += tuple(package for package in extra if package in inventory)
    # The project MGR bundle: ceph-mgr, the local CLI and every installed
    # package that ships a MGR module, each with its dependency closure.
    _, owners = mgr_modules(inventory) if kind == 'rpm' else (None, {})
    if owners:
        result['mgr-modules'] = ('ceph-mgr', 'ceph-common') + tuple(sorted(set(owners.values()) - {'ceph-mgr'}))
    return result
