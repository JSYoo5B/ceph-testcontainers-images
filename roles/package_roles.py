#!/usr/bin/env python3
"""Materialize an installed package runtime once, then package role overlays.

Run inside the Linux source image with the package backend alongside this file.
No per-overlay package copying or symlink target traversal occurs: all
overlay content comes from the single fully materialized runtime filesystem.
"""

import json
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
from typing import NamedTuple

import analyze
import assemble
import contract

COPYING = "/usr/share/doc/ceph/COPYING"
SOURCE_NOTICE = """Ceph testcontainers role image: licenses and corresponding source

This image holds unmodified files extracted from the official Ceph image
  {source_image}
They belong to the RPM packages listed in source-packages.txt in this
directory. Each package keeps its own license; license files are kept in the
image, for example under /usr/share/licenses and /usr/share/doc/ceph/COPYING.

Corresponding source for every package is its source RPM, named in
source-packages.txt:
- Ceph {release} (source RPM ceph-{release}): https://download.ceph.com/rpm-{release}/
  (the source RPM directory for the source image's Enterprise Linux release)
  and https://github.com/ceph/ceph/tree/{commit}
- Packages from CentOS: https://mirror.stream.centos.org/ (source trees)
- Packages from Rocky Linux: https://dl.rockylinux.org/pub/rocky/ (source trees)
- Packages from the Fedora Project (EPEL): https://dl.fedoraproject.org/pub/epel/ (source trees)
- Other vendors: the source RPM published with the binary package
The official image above also contains the complete binary packages.

Extracted with https://github.com/JSYoo5B/ceph-testcontainers-images (roles).
"""
MANIFEST_DIRECTORY = Path("usr/share/ceph-testcontainers")
METADATA_PROBE_PATHS = (
    "etc/ceph", "var/lib/ceph", "run/ceph", "var/log/ceph", "tmp",
    "bin", "lib64", "usr/share/doc/ceph/COPYING",
)


def source_listing(inventory, packages, columns=("source-rpm", "vendor")):
    """Binary package, version and the corresponding source of each package;
    for RPM the source RPM and its vendor."""
    rows = ["%s\t%s\t%s\t%s" % (name, inventory[name]["version"], inventory[name]["source_rpm"],
                                 inventory[name]["vendor"]) for name in sorted(packages)]
    return "# package\tversion\t" + "\t".join(columns) + "\n" + "\n".join(rows) + "\n"


def source_notice(source_image, ceph_version):
    """Plain-text notice: what the image contains, its licenses and where its source is."""
    match = re.match(r"ceph version (\S+) \(([0-9a-f]+)\)", ceph_version)
    release, commit = (match.group(1), match.group(2)) if match else ("unknown", "unknown")
    return SOURCE_NOTICE.format(source_image=source_image, release=release, commit=commit)


# Early Reef images ship Python 3.6 without dataclasses.
class Build(NamedTuple):
    """What one role build uses, stated by the package backend and the role
    contract: the installed inventory and its dependency closure, the base
    and per-role root packages, each role's required and excluded
    executables and path policy, the extra source paths of planning, how the
    runtime is materialized, and the license and source notices."""
    inventory: dict
    closure: object
    base: tuple
    root_packages: dict
    roles: tuple
    required_executables: dict
    excluded_executables: dict
    include_path: object
    extra_paths: frozenset
    # materialize(materializer, packages) copies the runtime of the root
    # packages into the materializer's root.
    materialize: object
    # Role-specific inventory recorded in a role's image manifest.
    role_metadata: dict
    notices: dict
    # The roles whose union is the aggregate all image; optional roles are not.
    aggregate_roles: tuple = contract.ROLES
    copying: str = COPYING
    metadata_probe_paths: tuple = METADATA_PROBE_PATHS
    # Whether every metadata probe path must exist; otherwise only those
    # that the materialized source has are probed.
    require_metadata_probes: bool = True
    source_columns: tuple = ("source-rpm", "vendor")
    source_notice: object = source_notice
    # The paths outside every package that a role receives as well.
    role_paths: dict = {}
    # package_database(packages, root) writes the role's own package database
    # under root and returns its path; None writes none.
    package_database: object = None


def canonical_destination(source_path, materializer):
    """Match assembler parent alias resolution while retaining the final link."""
    return materializer.destination(source_path).relative_to(materializer.root).as_posix()


def plan_source_paths(paths, licenses, materializer):
    """Plan paths only; never copy a file or recurse through a staged symlink."""
    seen = set()
    result = set()

    def visit(path):
        path = os.path.normpath(path)
        if path in seen or analyze.omitted(path, licenses) or not os.path.lexists(path):
            return
        seen.add(path)
        info = os.lstat(path)
        if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)):
            return
        if path == "/":
            return
        visit(os.path.dirname(path))
        result.add(canonical_destination(path, materializer))
        if stat.S_ISLNK(info.st_mode):
            link = os.readlink(path)
            visit(link if os.path.isabs(link) else os.path.join(os.path.dirname(path), link))

    for path in sorted(paths):
        visit(path)
    return result


def tree_paths(root):
    paths = set()
    for directory, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            paths.add((Path(directory) / name).relative_to(root).as_posix())
    return paths


def add_parent_memberships(path_members):
    for path, members in list(path_members.items()):
        parent = Path(path).parent
        while parent != Path("."):
            path_members.setdefault(parent.as_posix(), set()).update(members)
            parent = parent.parent


def group_name(members, roles):
    if set(members) == set(roles):
        return "common"
    if len(members) == 1:
        return next(iter(members))
    return "shared-" + "-".join(sorted(members))


def partition_materialized(materialized, path_members, roles):
    """Put every hardlinked inode in one membership group, including all paths."""
    inode_paths = {}
    for path in sorted(path_members):
        source = materialized / path
        if not os.path.lexists(source):
            raise RuntimeError("Planned path absent from materialized runtime: /" + path)
        info = os.lstat(source)
        if stat.S_ISREG(info.st_mode):
            inode_paths.setdefault((info.st_dev, info.st_ino), []).append(path)
    for paths in inode_paths.values():
        members = set().union(*(path_members[path] for path in paths))
        for path in paths:
            path_members[path] = set(members)
    add_parent_memberships(path_members)

    groups = {}
    for path, members in sorted(path_members.items()):
        if not members or not members.issubset(roles):
            raise RuntimeError("Invalid role membership for /" + path)
        name = group_name(members, roles)
        group = groups.setdefault(name, {"members": sorted(members), "paths": [], "inodes": {}})
        group["paths"].append(path)
        info = os.lstat(materialized / path)
        if stat.S_ISREG(info.st_mode):
            group["inodes"][(info.st_dev, info.st_ino)] = info.st_size
    ordered = sorted(groups, key=lambda name: (
        0 if name == "common" else (1 if len(groups[name]["members"]) > 1 else 2),
        -len(groups[name]["members"]), name,
    ))
    return groups, ordered


def copy_metadata(source, target, follow_symlinks=True):
    info = os.stat(source) if follow_symlinks else os.lstat(source)
    # Apply ownership before modes/xattrs: chown can clear set-id/capabilities.
    os.chown(target, info.st_uid, info.st_gid, follow_symlinks=follow_symlinks)
    shutil.copystat(source, target, follow_symlinks=follow_symlinks)


def write_overlay(materialized, paths, target):
    """Copy assigned nodes directly; parent scaffolding never adds target files."""
    target.mkdir(parents=True)
    directories = set()
    hardlinks = {}

    def ensure_directory(relative):
        if relative == Path("."):
            return
        if relative.as_posix() in directories:
            return
        source = materialized / relative
        if not stat.S_ISDIR(os.lstat(source).st_mode):
            raise RuntimeError("Overlay parent is not a canonical directory: /" + relative.as_posix())
        ensure_directory(relative.parent)
        (target / relative).mkdir(exist_ok=True)
        directories.add(relative.as_posix())

    for path in sorted(paths):
        relative = Path(path)
        source = materialized / relative
        destination = target / relative
        info = os.lstat(source)
        ensure_directory(relative.parent)
        if stat.S_ISDIR(info.st_mode):
            ensure_directory(relative)
        elif stat.S_ISLNK(info.st_mode):
            os.symlink(os.readlink(source), destination)
            copy_metadata(source, destination, follow_symlinks=False)
        elif stat.S_ISREG(info.st_mode):
            inode = (info.st_dev, info.st_ino)
            if inode in hardlinks:
                os.link(hardlinks[inode], destination)
            else:
                shutil.copyfile(source, destination)
                copy_metadata(source, destination)
                hardlinks[inode] = destination
        else:
            raise RuntimeError("Unsupported materialized node: /" + path)
    # Restore directory metadata after child creation changes mtimes.
    for path in sorted(directories, key=lambda entry: (-len(Path(entry).parts), entry)):
        copy_metadata(materialized / path, target / path)
    copy_metadata(materialized, target)


def write_archive(directory, archive):
    """Preserve numeric ownership/modes/links; tarfile does not serialize xattrs."""
    with tarfile.open(archive, "w", format=tarfile.PAX_FORMAT, dereference=False) as output:
        for path in sorted(tree_paths(directory)):
            source = directory / path
            info = output.gettarinfo(str(source), arcname=path)
            info.uid = os.lstat(source).st_uid
            info.gid = os.lstat(source).st_gid
            info.uname = ""
            info.gname = ""
            info.mtime = 0
            info.pax_headers = {}
            if info.isreg():
                with source.open("rb") as contents:
                    output.addfile(info, contents)
            else:
                output.addfile(info)


def group_summary(materialized, group, name, overlay):
    directories = 0
    symlinks = 0
    regular_paths = 0
    for path in group["paths"]:
        info = os.lstat(materialized / path)
        directories += int(stat.S_ISDIR(info.st_mode))
        symlinks += int(stat.S_ISLNK(info.st_mode))
        regular_paths += int(stat.S_ISREG(info.st_mode))
    return {
        "members": group["members"],
        "archive": "groups/" + name + ".tar",
        "path_count": len(group["paths"]),
        "overlay_path_count_including_parent_scaffolding": len(tree_paths(overlay)),
        "regular_file_bytes": sum(group["inodes"].values()),
        "unique_regular_file_inode_count": len(group["inodes"]),
        "regular_file_path_count": regular_paths,
        "directory_count": directories,
        "symlink_count": symlinks,
    }


def validate_executables(materializer, path_members, required_executables):
    for role, executables in required_executables.items():
        for path in executables:
            if not os.path.exists(path) or not os.access(path, os.X_OK):
                raise RuntimeError("Role %s requires missing/non-executable source path %s; source layout changed" % (role, path))
            relative = canonical_destination(path, materializer)
            if role not in path_members.get(relative, set()):
                raise RuntimeError("Role %s does not include required executable %s" % (role, path))
            if not os.access(materializer.root / relative, os.X_OK):
                raise RuntimeError("Materialized executable lost its executable permission: " + path)


def metadata_probes(materialized, probe_paths=METADATA_PROBE_PATHS):
    result = {}
    for path in probe_paths:
        source = materialized / path
        info = os.lstat(source)
        entry = {"uid": info.st_uid, "gid": info.st_gid, "mode": "%04o" % stat.S_IMODE(info.st_mode)}
        if stat.S_ISLNK(info.st_mode):
            entry.update({"type": "symlink", "link_target": os.readlink(source)})
        elif stat.S_ISDIR(info.st_mode):
            entry["type"] = "directory"
        elif stat.S_ISREG(info.st_mode):
            entry["type"] = "regular"
        else:
            raise RuntimeError("Unexpected metadata probe type: /" + path)
        result["/" + path] = entry
    return result


def role_metadata_probes(probes, path_members, materializer, role):
    if role == "all":
        return dict(probes)
    return {path: metadata for path, metadata in probes.items()
            if role in path_members.get(canonical_destination(path, materializer), set())}


def role_files(role, inventory, selected, extras, include_path):
    """Files a role may contain: its package closure and extras, minus what
    the role's path policy excludes."""
    files = set(extras).union(*(inventory[p]["files"] for p in selected))
    return {p for p in files if include_path(role, p)}


def main(build):
    output = Path(os.environ.get("OUTPUT_ROOT", "/role-output"))
    if not output.is_absolute():
        raise RuntimeError("OUTPUT_ROOT must be an absolute path")
    if output.exists() and any(output.iterdir()):
        raise RuntimeError("OUTPUT_ROOT must be empty before packaging")
    source_image = os.environ.get("SOURCE_IMAGE", "")
    if not re.search(r"(?:^sha256:|@sha256:)[0-9a-f]{64}$", source_image):
        raise RuntimeError("SOURCE_IMAGE must be an immutable sha256 image ID or repository digest")
    output.mkdir(parents=True, exist_ok=True)
    inventory, roles = build.inventory, build.roles
    roots = {role: tuple(dict.fromkeys(build.root_packages[role] + build.base)) for role in roles}
    selected = {role: build.closure(roots[role]) for role in roles}
    aggregate = [role for role in roles if role in build.aggregate_roles]
    all_roots = tuple(dict.fromkeys(package for role in aggregate for package in roots[role]))
    all_selected = set().union(*(selected[role] for role in aggregate))
    if set().union(*selected.values()).difference(inventory):
        raise RuntimeError("Role dependency closure references uninstalled packages")

    materializer = assemble.Materializer(output / ".materialized")
    materialized = materializer.root
    build.materialize(materializer, tuple(dict.fromkeys(package for role in roles for package in roots[role])))
    # The aggregate manifest is replaced by individual role manifests.
    shutil.rmtree(materialized / MANIFEST_DIRECTORY)

    path_members = {}
    for role in roles:
        licenses = set().union(*(inventory[p]["licenses"] for p in selected[role]))
        licenses.add(build.copying)
        files = role_files(role, inventory, selected[role], build.extra_paths, build.include_path)
        files.update(licenses, build.role_paths.get(role, ()))
        for path in plan_source_paths(files, licenses, materializer):
            path_members.setdefault(path, set()).add(role)
        # These generated directories are required in every runtime image.
        for source_path in assemble.WRITABLE_DIRS:
            path = canonical_destination(source_path, materializer)
            path_members.setdefault(path, set()).add(role)
    if not os.path.isfile(build.copying):
        raise RuntimeError("Required Ceph license file missing: " + build.copying)
    add_parent_memberships(path_members)
    # Only executables deliberately excluded by every role may remain
    # unassigned in the materialized source. Remove them before partitioning.
    for p in tree_paths(materialized) - set(path_members):
        source = '/' + p
        if all(not build.include_path(role, source) for role in roles):
            (materialized / p).unlink()
    actual_paths = tree_paths(materialized)
    missing = actual_paths - set(path_members)
    unexpected = set(path_members) - actual_paths
    if missing or unexpected:
        raise RuntimeError("Role plan differs from materialized runtime; unassigned=%s absent=%s" % (
            sorted(missing)[:20], sorted(unexpected)[:20],
        ))

    groups, ordered = partition_materialized(materialized, path_members, roles)
    validate_executables(materializer, path_members, build.required_executables)
    group_metadata = {}
    for name in ordered:
        overlay = output / "groups" / name
        write_overlay(materialized, groups[name]["paths"], overlay)
        write_archive(overlay, output / "groups" / (name + ".tar"))
        group_metadata[name] = group_summary(materialized, groups[name], name, overlay)

    ceph_version = subprocess.run(
        ["ceph", "--version"], check=True, universal_newlines=True, stdout=subprocess.PIPE,
    ).stdout.strip()
    architecture = platform.machine()
    oci_architecture = {"aarch64": "arm64", "x86_64": "amd64"}.get(architecture, architecture)
    probes = metadata_probes(materialized, build.metadata_probe_paths if build.require_metadata_probes else [
        path for path in build.metadata_probe_paths if os.path.lexists(materialized / path)])
    role_metadata = {}
    roots["all"] = all_roots
    selected["all"] = all_selected
    for role in roles + ("all",):
        role_groups = [name for name in ordered if (set(aggregate) if role == "all" else {role}) & set(groups[name]["members"])]
        versions = sorted(name + "-" + inventory[name]["version"] for name in selected[role])
        executables = list(build.required_executables[role]) if role != "all" else sorted(
            set().union(*(build.required_executables[name] for name in aggregate)))
        metadata = {
            "role": role,
            "contract": "roles",
            "source_image": source_image,
            "ceph_version": ceph_version,
            "architecture": architecture,
            "oci_architecture": oci_architecture,
            "groups": role_groups,
            "manifest_archive": "manifests/" + role + ".tar",
            "root_packages": list(roots[role]),
            "package_versions": versions,
            "required_executables": executables,
            "excluded_executables": build.excluded_executables.get(role, []),
            "metadata_probes": role_metadata_probes(probes, path_members, materializer, role),
            "logical_regular_file_bytes": sum(group_metadata[name]["regular_file_bytes"] for name in role_groups),
        }
        metadata.update(build.role_metadata.get(role, {}))
        role_metadata[role] = metadata
        manifest_root = output / "manifests" / role
        manifest_directory = manifest_root / MANIFEST_DIRECTORY
        manifest_directory.mkdir(parents=True)
        if build.package_database is not None:
            # Package scanners read the role's own packages, not the source's.
            metadata["package_database"] = build.package_database(selected[role], manifest_root)
        (manifest_directory / "runtime-packages.txt").write_text(
            "# source-image: " + source_image + "\n" + "\n".join(versions) + "\n",
        )
        (manifest_directory / "image-manifest.json").write_text(json.dumps(metadata, indent=2, sort_keys=True) + "\n")
        (manifest_directory / "source-packages.txt").write_text(
            source_listing(inventory, selected[role], build.source_columns))
        (manifest_directory / "SOURCES.txt").write_text(build.source_notice(source_image, ceph_version))
        for name, data in build.notices.items():
            (manifest_directory / name).write_bytes(data)
        write_archive(manifest_root, output / "manifests" / (role + ".tar"))

    plan = {
        "source_image": source_image,
        "ceph_version": ceph_version,
        "architecture": architecture,
        "oci_architecture": oci_architecture,
        "measurement": "logical regular-file bytes of disjoint materialized source inodes; excludes tar/container layer metadata and generated manifests",
        "archive_policy": "numeric uid/gid and modes; canonical relative paths; symlink/hardlink preservation; sorted entries and mtime=0",
        "archive_metadata_limits": "extended attributes (including capabilities and ACLs) are not serialized by Python tarfile",
        "ordered_groups": ordered,
        "groups": group_metadata,
        "roles": role_metadata,
        "logical_regular_file_bytes": sum(group["regular_file_bytes"] for group in group_metadata.values()),
        "metadata_probes": probes,
    }
    (output / "plan.json").write_text(json.dumps(plan, indent=2, sort_keys=True) + "\n")
    shutil.rmtree(materialized)
    print("Packaged %d disjoint groups for %s (%d logical regular-file bytes)" % (
        len(groups), ", ".join(roles + ("all",)), plan["logical_regular_file_bytes"],
    ))


def self_test():
    """Exercise partitions and Linux-compatible tar metadata without Docker/RPM."""
    with tempfile.TemporaryDirectory(prefix="ceph-role-fixture-") as temporary:
        root = Path(temporary)
        materialized = root / "runtime"
        (materialized / "usr/lib64").mkdir(parents=True)
        (materialized / "usr/bin").mkdir()
        (materialized / "etc/ceph").mkdir(parents=True)
        (materialized / "etc/ceph").chmod(0o2750)
        (materialized / "tmp").mkdir(mode=0o1777)
        (materialized / "tmp").chmod(0o1777)
        shared = materialized / "usr/lib64/shared.so"
        shared.write_bytes(b"shared-runtime")
        shared.chmod(0o755)
        if os.geteuid() == 0:
            # Linux Docker packaging also exercises non-root numeric owners.
            os.chown(shared, 167, 167)
        first = materialized / "usr/bin/client-helper"
        first.write_bytes(b"shared-client-essential-inode")
        first.chmod(0o755)
        second = materialized / "usr/bin/essential-helper"
        os.link(first, second)
        os.symlink("usr/lib64", materialized / "lib64")
        os.symlink("/usr/bin", materialized / "bin")
        private = materialized / "usr/bin/client"
        private.write_bytes(b"client-only")
        private.chmod(0o6751)
        expected_directory_mode = stat.S_IMODE(os.stat(materialized / "etc/ceph").st_mode)
        expected_file_mode = stat.S_IMODE(os.stat(private).st_mode)
        set_id_supported = expected_directory_mode == 0o2750 and expected_file_mode == 0o6751
        if sys.platform.startswith("linux") and os.geteuid() == 0:
            assert set_id_supported, "Linux fixture source filesystem stripped set-id bits"
        memberships = {path: set(contract.ROLES) for path in tree_paths(materialized)}
        memberships["usr/bin/client-helper"] = {"client"}
        memberships["usr/bin/essential-helper"] = {"essential"}
        memberships["usr/bin/client"] = {"client"}
        groups, ordered = partition_materialized(materialized, memberships, contract.ROLES)
        assert ordered == ["common", "shared-client-essential", "client"], ordered
        assert groups["shared-client-essential"]["members"] == ["client", "essential"]
        assert len(groups["shared-client-essential"]["inodes"]) == 1
        for name in ordered:
            overlay = root / name
            write_overlay(materialized, groups[name]["paths"], overlay)
            archive = root / (name + ".tar")
            write_archive(overlay, archive)
            repeated = root / (name + "-repeat.tar")
            write_archive(overlay, repeated)
            assert archive.read_bytes() == repeated.read_bytes()
            with tarfile.open(archive) as packaged:
                for entry in packaged.getmembers():
                    source = overlay / entry.name
                    info = os.lstat(source)
                    assert not entry.name.startswith("/") and ".." not in Path(entry.name).parts
                    assert entry.uid == info.st_uid and entry.gid == info.st_gid
                    assert entry.mode == stat.S_IMODE(info.st_mode)
                    assert entry.mtime == 0 and entry.uname == "" and entry.gname == ""
                if name == "common":
                    assert packaged.getmember("tmp").mode == 0o1777
                    assert packaged.getmember("etc/ceph").mode == expected_directory_mode
                    assert packaged.getmember("bin").issym()
                    assert packaged.getmember("bin").linkname == "/usr/bin"
                if name == "shared-client-essential":
                    assert packaged.getmember("usr/bin/essential-helper").islnk()
                    assert packaged.getmember("usr/bin/essential-helper").linkname == "usr/bin/client-helper"
                if name == "client":
                    assert packaged.getmember("usr/bin/client").mode == expected_file_mode
        assert not (root / "client/usr/lib64/shared.so").exists()
        assert os.stat(root / "shared-client-essential/usr/bin/client-helper").st_ino == os.stat(root / "shared-client-essential/usr/bin/essential-helper").st_ino
    print("Role packaging fixture passed: disjoint files, hardlinks, symlinks, sticky modes, ownership and deterministic tar" + (
        "; set-id modes preserved" if set_id_supported else "; host stripped set-id source modes before copying"
    ))


if __name__ == "__main__":
    # runtime.py configures a build for its package backend and packages it.
    if sys.argv[1:] != ["--self-test"]:
        raise SystemExit("Usage: package_roles.py --self-test")
    self_test()
