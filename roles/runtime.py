"""Configure one role build for the installed source's package backend."""
import functools
import os
from pathlib import Path
import shutil
import json
import subprocess

import analyze
import assemble
import backend
import contract
import package_roles as packaging
import ceph_license


def required_entrypoint_aliases(required):
    """Installed alternatives links need not appear in any package file list.

    Materialize only symlink entrypoints required by the existing contract.
    The assembler follows their original links; it does not synthesize aliases
    or copy every alternatives entry. Refuse broken/cyclic source chains.
    """
    aliases = set()
    for paths in required.values():
        for entrypoint in paths:
            if not os.path.islink(entrypoint):
                continue
            current, seen = os.path.normpath(entrypoint), set()
            for _ in range(40):
                if current in seen:
                    raise RuntimeError('Required executable has a cyclic alias: ' + entrypoint)
                seen.add(current)
                if not os.path.islink(current):
                    if not os.path.isfile(current) or not os.access(current, os.X_OK):
                        raise RuntimeError('Required executable alias target is missing/non-executable: ' + entrypoint)
                    aliases.add(entrypoint)
                    break
                target = os.readlink(current)
                current = os.path.normpath(target if os.path.isabs(target)
                                          else os.path.join(os.path.dirname(current), target))
            else:
                raise RuntimeError('Required executable alias chain exceeds its bound: ' + entrypoint)
    return aliases


def contract_utility_paths(role):
    """The source paths of the role's contract utilities; validated like its executables."""
    paths = []
    for name in sorted(contract.UTILITIES.get(role, ())):
        path = shutil.which(name)
        if path is None:
            raise RuntimeError('Role %s requires utility %s, which the source does not provide' % (role, name))
        paths.append(path)
    return paths


def distribution_source_notice(source, version):
    """The notice of a distribution source: its own SOURCES.txt, which names
    the corresponding source of the installed packages."""
    return ('roles runtime; see source-packages.txt for selected source packages. Extracted from ' + source + '\n'
            + version + '\n' + Path('/usr/share/ceph-testcontainers/SOURCES.txt').read_text())


def supplied_record():
    """The record of the packages and files that the user supplied to the
    source image (distros/own-packages.py and own-place.py), or None."""
    path = Path('/') / packaging.MANIFEST_DIRECTORY / 'supplied.json'
    return json.loads(path.read_text()) if path.is_file() else None


def supplied_paths(record, roles):
    """The new files of each role: no package lists them, so the record does."""
    return {role: frozenset(entry['path'] for entry in record['files'] if role in entry.get('roles', ()))
            for role in roles}


def supplied_source_notice(notice, source, version):
    return ("This image holds packages or files that its builder supplied. supplied.json lists them, and only\n"
            "the builder can provide their source. The notice below is about everything else.\n\n" + notice(source, version))


def assemble_installed(materializer, packages, inventory, closure, extras, copying):
    """Copy the installed closure of packages from a deb or apk inventory,
    with its license files, the extra paths and the writable directories."""
    selected = closure(packages)
    materializer.root.mkdir(parents=True, exist_ok=True)
    materializer.license_files.update(set().union(*(inventory[p]['licenses'] for p in selected)))
    # A restored COPYING is outside the package inventory and would otherwise
    # be filtered with the rest of /usr/share/doc.
    materializer.license_files.add(copying)
    files = set(extras).union(*(set(inventory[p]['files']) for p in selected))
    for p in sorted(files):
        materializer.copy_path(p)
    materializer.writable_dirs()
    (materializer.root / packaging.MANIFEST_DIRECTORY).mkdir(parents=True, exist_ok=True)


def configure(kind):
    """The build of the installed source for a package backend: rpm, deb or apk."""
    notices = {}
    release = os.environ.get('RESTORE_CEPH_LICENSE')
    if release:
        version = subprocess.check_output(['ceph', '--version'], universal_newlines=True).strip()
        supplement = ceph_license.restore(release, version, Path(__file__).resolve().parent)
        # A source that kept its COPYING needs no restore and no supplement.
        if supplement is not None:
            notices['license-supplement.json'] = (json.dumps(supplement, indent=2, sort_keys=True) + '\n').encode()
    inventory, closure, base = backend.load(kind, analyze)
    root_packages = backend.roots(kind, inventory)
    # An optional role is built only when its backend selected roots for it.
    roles = tuple(role for role in contract.roles(kind) if role in root_packages)
    module_path, modules = backend.mgr_modules(inventory)
    role_metadata = {}
    if 'mgr-modules' in roles:
        role_metadata['mgr-modules'] = {
            'mgr_module_path': module_path, 'mgr_modules': sorted(modules),
            'mgr_module_packages': dict(sorted(modules.items()))}
    # An optional tool must belong to this role's own package closure. A
    # source-wide presence check could select a tool whose package was added
    # solely for another role (Alpine's ceph19-utils holds ceph-dencoder).
    optional_available = {
        role: {Path(path).name for package in closure(root_packages[role])
               for path in inventory[package]['files']}
        for role in roles}
    executables = {role: contract.executables(role,
        {name for name in contract.OPTIONAL_EXECUTABLES.get(role, set())
         if name in optional_available[role] and shutil.which(name)})
        for role in roles}
    # Resolve executable paths in the source rather than impose a distro layout.
    required = {
        role: tuple(sorted({shutil.which(Path(p).name) or p for p in (
            '/usr/sbin/cryptsetup' if name == 'cryptsetup' else '/usr/bin/' + name for name in names)}
            | set(contract_utility_paths(role))))
        for role, names in executables.items()
    }
    ceph_bins = {Path(p).name for name,pkg in inventory.items() if any(x in name for x in ('ceph','rados','rbd'))
                 for p in pkg['files'] if str(Path(p).parent) in ('/usr/bin','/usr/sbin','/bin','/sbin')}
    excluded = {role: sorted(ceph_bins - executables[role] - contract.implementation_names(role, ceph_bins))
                for role in roles}
    copying = ceph_license.required_path()
    # The required COPYING probe follows the actual retained license path;
    # an alternative source layout must not silently remove this proof.
    probe_paths = tuple(copying.lstrip('/') if p == 'usr/share/doc/ceph/COPYING' else p
                        for p in packaging.METADATA_PROBE_PATHS)
    utility_paths = {shutil.which(name) for name in ('sh','mkdir','cp','cat','rm','test','sleep','hostname','awk')}
    utility_paths.discard(None)
    entrypoint_aliases = required_entrypoint_aliases(required)
    extras = analyze.extra_paths() | utility_paths | entrypoint_aliases
    source_notice = packaging.source_notice if kind == 'rpm' else distribution_source_notice
    role_paths = {}
    supplied = supplied_record()
    if supplied is not None:
        role_paths = supplied_paths(supplied, roles)
        notices['supplied.json'] = (json.dumps(supplied, indent=2) + '\n').encode()
        source_notice = functools.partial(supplied_source_notice, source_notice)
    new_paths = frozenset().union(*role_paths.values())
    settings = dict(role_paths=role_paths, source_notice=source_notice, inventory=inventory, closure=closure, base=base, root_packages=root_packages, roles=roles,
                    required_executables=required, excluded_executables=excluded,
                    include_path=lambda role, p: contract.permits_path(role, p, ceph_bins, executables[role])
                    and not backend.in_package_database(kind, p),
                    package_database=functools.partial(backend.write_package_database, kind)
                    if kind in ('rpm', 'deb') else None,
                    role_metadata=role_metadata, copying=copying, metadata_probe_paths=probe_paths, notices=notices)
    if kind == 'rpm':
        extras = frozenset(extras)
        materialize = functools.partial(assemble.assemble_rpm, extra_paths=extras | new_paths)
        return packaging.Build(extra_paths=extras, materialize=materialize, **settings)
    # Preserve distribution licenses and the corresponding-source notice from
    # the fully installed source, including Alpine's documented ELF adjustment.
    extras = frozenset(extras | {copying})
    notices.update({p.name: p.read_bytes() for p in Path('/usr/share/ceph-testcontainers').glob('modifications.json')})
    materialize = functools.partial(assemble_installed, inventory=inventory, closure=closure,
                                    extras=extras | new_paths, copying=copying)
    return packaging.Build(extra_paths=extras, materialize=materialize, require_metadata_probes=False,
                           source_columns=('corresponding-source', 'origin'), **settings)


if __name__ == '__main__':
    packaging.main(configure(os.environ.get('PACKAGE_BACKEND', 'rpm')))
