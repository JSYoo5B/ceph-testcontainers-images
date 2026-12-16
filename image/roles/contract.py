"""Role capabilities. Package names are backend implementation details."""
import os
from pathlib import Path
# The baseline roles. Their union is the aggregate all image.
ROLES = ("essential", "client", "cephfs", "rbd-aux", "rgw")
# Optional roles, built only from the package backends listed here and never
# part of all. mgr-modules replaces only the MGR process image: the baseline
# MGR of essential plus every MGR module the source ships, with dependencies.
OPTIONAL_ROLES = {"mgr-modules": ("rpm",)}
CORE_CLI = {"ceph", "ceph-conf"}
EXECUTABLES = {
    "essential": CORE_CLI | {"ceph-mon", "ceph-mgr", "ceph-osd", "ceph-bluestore-tool", "ceph-objectstore-tool", "ceph-kvstore-tool", "ceph-monstore-tool", "ceph-authtool", "monmaptool", "crushtool"},
    "client": CORE_CLI | {"rados", "rbd", "cryptsetup", "crushtool", "osdmaptool"},
    "cephfs": CORE_CLI | {"ceph-mds", "cephfs-mirror", "cephfs-journal-tool", "cephfs-data-scan", "cephfs-table-tool"},
    "rbd-aux": CORE_CLI | {"rados", "rbd", "rbd-mirror", "ceph-immutable-object-cache"},
    "rgw": CORE_CLI | {"radosgw", "radosgw-admin"},
    "mgr-modules": CORE_CLI | {"ceph-mgr"},
}
# Diagnostic CLI shipped by supported RPM/deb ceph-common. Alpine's client
# package closure omits it; another role's tools do not expand client.
# The cephadm MGR module reads the cephadm executable it would deploy
# (its cephadm_path option), so the bundle keeps it when the source ships it.
OPTIONAL_EXECUTABLES = {"client": {"ceph-dencoder"}, "mgr-modules": {"cephadm"}}
# Non-Ceph utilities a role must keep as its own required paths, beyond the
# shell basics every role keeps. The Go library's RBD immutable object cache
# lease runs these in the rbd-aux client container; check-runtime.sh lists the
# same set (cache_utilities) and checks the forms the lease uses.
UTILITIES = {
    "essential": {"grep", "tr", "ls", "mv", "stat", "readlink"},
    "rgw": {"mv", "readlink"},
    "rbd-aux": {"flock", "realpath", "stat", "sha256sum", "readlink", "ln", "mv", "dirname",
                         "cut", "head", "tail", "touch", "rmdir", "ls", "tr", "find", "grep"}}
# Files that only one Ceph executable reads stay with that executable. The
# ceph-common payload of ceph-post-file includes the SSH identity (a private
# key) and known hosts it uses to upload to an external service; no role
# keeps that command, so no role keeps them either.
EXECUTABLE_DATA = {"ceph-post-file": frozenset({
    "/usr/share/ceph/id_rsa_drop.ceph.com", "/usr/share/ceph/id_rsa_drop.ceph.com.pub",
    "/usr/share/ceph/known_hosts_drop.ceph.com"})}


def roles(backend):
    """The packaging roles of one build: the baseline roles, then the optional
    roles this backend builds. A build omits an optional role whose source
    supplies no package roots for it (runtime.configure)."""
    return ROLES + tuple(role for role, backends in OPTIONAL_ROLES.items() if backend in backends)


def executables(role, available, backend=None):
    names = EXECUTABLES[role] | (OPTIONAL_EXECUTABLES.get(role, set()) & set(available))
    return names


def implementation_names(role, available):
    """Umbrella's Debian ceph-osd entrypoint selects this packaged implementation.

    Keep the public contract at ceph-osd. Its classic implementation is payload
    of the essential role only, not an additional command for every role.
    """
    return {'ceph-osd-classic'} if 'ceph-osd' in EXECUTABLES[role] and 'ceph-osd-classic' in available else set()
SCENARIOS = {
    "cluster-lifecycle": ("essential", "client"),
    "rbd": ("essential", "client"),
    "rbd-encryption": ("essential", "client"),
    "rados-object-class": ("essential", "client"),
    "rados-striper": ("essential", "client"),
    "rbd-backup": ("essential", "client"),
    "cephfs": ("essential", "client", "cephfs"),
    "rbd-snapshot-mirror": ("essential", "client", "rbd-aux"),
    "cephfs-snapshot-mirror": ("essential", "client", "cephfs"),
    "rgw-s3": ("essential", "rgw"),
    "rgw-multisite": ("essential", "rgw"),
}

def required(scenarios):
    return set().union(*(set(SCENARIOS[name]) for name in scenarios))

def permits_path(role, path, ceph_bins, selected=None):
    """RPM build-id/debug symlinks must not reintroduce excluded executables."""
    selected = executables(role, ceph_bins) if selected is None else selected
    for candidate in (path, os.path.realpath(path)):
        if any(candidate in files for name, files in EXECUTABLE_DATA.items() if name not in selected):
            return False
        candidate = Path(candidate)
        if str(candidate.parent) in ('/usr/bin','/usr/sbin','/bin','/sbin'):
            if candidate.name in ceph_bins - (selected | implementation_names(role, ceph_bins)):
                return False
    return True
