# Image Requirements

## Purpose

The Go module requires callers to supply an image. Role images are optional,
smaller replacements for the official Ceph image. The official image is the
compatibility reference for every
release in [the release catalogue](RELEASES.md). All baseline features
must work with that image unmodified.

Opt-in extension features, which a caller selects explicitly, may use an additional extension image with tools that the official image does not ship. They never change these requirements; see [Extension Images](EXTENSIONS.md).

Other images are used when the official image is too large for the tests at hand, or when tests must run against a custom Ceph build. This document defines what such an image must provide. Any image that meets these requirements can replace the official image, and [image/check.py](../image/check.py) verifies a given image against them.

The requirements include every component that tests depend on and exclude components that only operations need. The official image also ships, for example:

- the MGR dashboard and its frontend
- disk prediction and the machine learning libraries it pulls in
- cephadm, ceph-volume and LVM tooling
- NFS Ganesha and iSCSI gateways
- compilers and development headers

None of these is required. Images may still contain them, or any other additional executable. A test that needs an additional MGR module, such as the dashboard, selects the optional mgr-modules role for its MGRs.

The testcontainers module supplies all cluster setup at run time: configuration, keyrings, bootstrap commands and entrypoints. Images carry no setup logic. Any build method, distribution, package manager, file layout or label scheme is acceptable; building the image is up to its owner. For a ready-made option, [role images](ROLE_IMAGES.md) can be extracted from the official image.

## Roles

The [role capability table](ROLES.md#role-images) defines what the checker
expects for each role. An explicit `all` image must satisfy the five baseline
roles: essential, client, cephfs, rbd-aux and rgw. MON, MGR and OSD still run
in separate containers. To check additional MGR modules, supply an optional
[mgr-modules image](ROLES.md#the-mgr-modules-role) for the MGR process.
MON and OSD continue to use essential.

## Common requirements

These apply to every role. The official image meets all of them.

- Platform: Linux `arm64` or `amd64`. Containers run as root. [Runtime Contents and Controls](RUNTIME_CONTROLS.md) lists the restrictions that each operation supports.
- Entry: the module overrides entrypoint and command. Images must not depend on cephadm, systemd or an image-specific entrypoint, and daemons run in the foreground.
- Shell and utilities: `/bin/sh` and the core utilities `mkdir`, `cp`, `cat`, `rm`, `test`, `sleep`, `hostname` and `awk` are executables on `PATH`, as in the official image. `hostname -i` prints the container address, and `sleep infinity` keeps an idle container running.
- Filesystem: the standard Ceph paths `/etc/ceph`, `/var/lib/ceph`, `/var/run/ceph` (a symlink to `/run/ceph` is fine) and `/var/log/ceph` are writable, `/tmp` is sticky (normally `1777`), and new directories can be created for files the module copies in.
- Runtime closure: every role executable loads, including its ELF loader, shared libraries, Python ABI and imports, and every module or plugin the daemon loads at runtime. Package names may differ between distributions.
- Identity: the image contains no cluster. FSID, CephX keys, daemon IDs, addresses and ports are injected at run time, and daemons start from empty data directories.
- Networking: daemons accept addresses supplied at run time on both bridge and Linux host networks. No address, port or endpoint is fixed in the image.
- Storage: OSDs initialize with `--mkfs` on a sparse BlueStore file. Ordinary daemon and userspace scenarios need no block devices, LVM, privileged mode or kernel mounts.
- Versions: Ceph executables report `ceph version <release> (<commit>)` for `--version`.
  `ceph-monstore-tool` needs a store-path and command before that global
  option: the quick check uses a nonexistent path with `get monmap --version`,
  which exits before opening a store. Quincy and Reef also validate the
  arguments to `ceph-objectstore-tool` first. The checker supplies a nonexistent
  data path and `--op list --version` and requires the version line. All Ceph executables in one image report the same release and commit, and images combined in one cluster report the same release.

## Role requirements

The [role capability table](ROLES.md) specifies executables, libraries and
bindings. MGR modules and OSD classes/plugins remain inside essential; mgr-modules
carries the MGR daemon and its modules when a test replaces the MGR image.
Client includes ordinary CLI/bindings, encryption/striper clients and offline
map tools. The cache daemon, parent-cache plugin and consuming librbd stay
together in rbd-aux. RGW administration belongs to rgw; CephFS daemons and
mirror runtime belong to cephfs. No optional role falls back to essential.

The `essential`, `client`, `rgw`, `rbd-aux` and `cephfs` roles (and aggregate `all`) provide
`python3` on `PATH` with the Linux process primitives used to supervise
control commands, kernel owner commands, gateway administration, cache commands and cephfs-mirror admin-socket reads.
Control HTTP and TLS probes also import `urllib.request` and `ssl` on essential.
The quick checker starts a child in its own process group, observes its exit
with `waitid(..., WNOWAIT)` and checks group access before reaping it.
Retaining the child through this sequence lets the supervisor stop its own
process group without signaling a recycled PID.

### Kernel client userspace

The Go fixtures can run a privileged helper using `client` or `all`.
Both images must supply the userspace entry points even when the test uses only ordinary clients.

- The helper maps an image with `rbd device map`. Cleanup and recovery remove the mapping through the kernel RBD bus (`remove_single_major` or `remove`).
- Python `ctypes.CDLL(None, use_errno=True)` must resolve `setns` for namespace entry, `sethostname` for the CephFS client, and `mount` and `umount2` for mounting and release.

The [quick check](TEST_SCENARIOS.md#quick-checks) reads command help and looks up these symbols without calling them.
The engine supplies the kernel drivers. For a fresh ext4 volume the caller supplies a separate formatter image with `mkfs.ext4`.
See [runtime controls](RUNTIME_CONTROLS.md#runtime-controls-by-operation) for each container's access.

## Where each component is used

The table lists what a testcontainers module does with each component. Rows marked `common` apply to every role. Each component is part of the official image. A role image keeps every component of its role even when a test does not exercise the feature, so that it can replace the official image in every topology.

| Component | Role | Used for |
| --- | --- | --- |
| `sh`, `mkdir`, `cp`, `cat`, `rm`, `awk` | common | Bootstrap scripts that write configuration, keyrings and daemon data |
| `hostname -i` | common | MON bootstrap and MON join read the container address for the monmap |
| `test` | common | File and readiness checks executed directly in a running container |
| `sleep infinity` | common | Entrypoint of client, CLI and tools containers that stay idle while commands are executed in them |
| `grep`, `tr`, `ls -A`, `mv`, `stat -L -c`, `readlink` | `essential` | MON cipher detection and configuration, OSD device checks and control socket identity |
| `ceph-conf` | common | Configuration lookup, including `plugin_dir` for the parent cache on rbd-aux and all |
| `ceph-mon`, `monmaptool` | `essential` | Creating the initial monmap, starting MONs and adding or replacing MONs |
| `mktemp -d` | `essential` | Creating a working directory for stretch mode startup |
| `crushtool -d`, `crushtool -c` | `essential` | Decoding and compiling the stretch mode CRUSH map |
| `cp -a --sparse=always --reflink=never` | `essential` | Copying the OSD checkpoint |
| `mv -fT` | `cephfs`, `rgw` | Replacing the service admin keyring during refresh |
| `mv -f` | `mgr-modules` | Rotating the manager key |
| `ceph-authtool` | `essential` | Generating and reading the admin, daemon and client keyrings |
| `ceph-mgr` | `essential` | Active and standby MGRs, health and placement group readiness |
| `ceph` with `ceph_argparse`, `ceph_daemon`, Python `rados` | `client` | Every cluster command the module issues; the `ceph` CLI imports these modules |
| `rados` and libradosstriper | `client` | RADOS object I/O, striped put/get/rm, pool inspection and CephFS data pool checks |
| `rbd` | `client` | RBD images, snapshots, clones, namespaces, backup export and import, and RBD mirroring configuration |
| Python `rados`/`rbd`, librbd encryption, `cryptsetup` | `client` | Userspace encrypted RBD creation/read and external LUKS passphrase changes on regular-file raw exports; RADOS compound class calls and locking |
| Python `cephfs` | `client` | Userspace CephFS I/O helpers, such as directory pinning and clone identity checks |
| `python3` | `essential/client` | RGW HTTP and TLS readiness probes, S3, RBD and CephFS client helpers |
| `curl` | Optional metadata comparison in the zone's setup image (default `rgw`) | Supervised GET requests to the RGW multisite metadata master's admin log endpoint. This path requires curl; the role's baseline quick check does not qualify it, and the library retains its existing combined-status fallback when the tool is absent. A caller-selected setup image can supply it. |
| `ceph-immutable-object-cache`, librbd `parent_cache` plugin | `rbd-aux` | The RBD immutable object cache: the daemon runs in a client container and caches parent-image objects of clones for librbd clients there that enable `rbd_parent_cache_enabled` |
| util-linux `flock`, Python `ctypes` reaching libc `renameat2`, and `realpath`, `stat`, `sha256sum`, `readlink`, `ln`, `mv`, `dirname`, `cut`, `head`, `tail`, `touch`, `rmdir`, `ls`, `tr`, `find`, `grep` | `rbd-aux` | The Go library's immutable object cache lease, a shell state machine in that client container: `flock -E 75 -w 1 -x` on a read-only directory descriptor serializes its mutations, `RENAME_NOREPLACE` hands off names and directories, and it uses the GNU forms `realpath -m`, `stat -c %d:%i:%w:%f`, `find -printf`, `ln -T`/`ln -sT` (refusing an existing directory as well as a file), `mv -nT` and fractional `sleep`. The library itself probes `RENAME_NOREPLACE` on the cache filesystem at start |
| MGR always-on modules | `essential` | Required for `HEALTH_OK`; a missing module or dependency raises a health error |
| MGR `volumes` | `essential` | CephFS filesystems, subvolumes, snapshots, clones, data pools and quiesce |
| MGR `rbd_support` with Python `rbd` | `essential` | RBD background tasks and mirror snapshot schedules |
| MGR `mirroring` | `essential` | CephFS snapshot mirroring peers and directory configuration |
| `ceph-mgr` with the baseline and requested modules | `mgr-modules` | Active and standby MGRs started from a replacement MGR image, for tests that need modules essential does not promise; modules are enabled by the caller, never by the image |
| `rbd-mirror` | `rbd-aux` | RBD journal and snapshot mirroring daemon, started in its own container when RBD mirroring between clusters is requested |
| `cephfs-mirror` | `cephfs` | CephFS snapshot mirroring daemon, started in its own container when CephFS mirroring between clusters is requested |
| `radosgw-admin` | `rgw` | RGW multisite realm, zonegroup, zone, period and sync policy management, executed from a client container |
| `ceph-osd` with object classes and plugins | `essential` | OSDs; RBD, RGW and CephFS operations call the object classes inside the OSD, and pools load the compressor and erasure-code plugins |
| `ceph-bluestore-tool` | `essential` | Offline BlueStore operations, run from an essential container against a stopped OSD's store, such as `bluefs-bdev-expand` after the block file was grown |
| `ceph-objectstore-tool` | `essential` | PG listing/export/import, object deletion and restoration on a stopped OSD's store |
| `ceph-kvstore-tool` | `essential` | Reads and changes to a stopped MON's RocksDB, including config-key recovery |
| `ceph-monstore-tool` | `essential` | MON-store map inspection and reconstruction from recovered maps in disposable fixtures |
| OSD `hello` and `lock` object classes | `essential` | Built-in class requests and striper locking, with each class’s runtime dependencies |
| `radosgw` | `rgw` | RGW gateways for S3, Swift and STS |
| `radosgw-admin` | `rgw` | RGW users, keys, buckets and placement created from the gateway container |
| `mv -f`, `readlink` | `rgw` | Replacing TLS files and confirming that the gateway owns the listening socket on host networks and TLS listeners |
| `ceph-mds` | `cephfs` | Active, standby and standby-replay MDS daemons |
| `cephfs-journal-tool` | `cephfs` | Offline MDS journal inspection, export and header backup, run from a cephfs container against a stopped or failed filesystem |
| `cephfs-data-scan`, `cephfs-table-tool` | `cephfs` | Metadata reconstruction from data-pool objects and MDS table inspection/reset, with live RADOS and caller-prepared filesystem/MDS state |

Daemons that are not requested are not started. An image with `rbd-mirror` does not start a mirror daemon in a single cluster, and an `all` image used for OSDs does not start MGR or RGW processes.

## Library preflight checks

The Go library owns the operation requirement list in
`ceph/preflight/images.go` and shares its probes with the operations. This table
maps those stable check keys to the image requirements documented here. Its
membership is compared by the library's
`.github/scripts/check_image_requirements.py --images-root <images-checkout>`.
Adding or removing a library check requires updating this table and the linked
requirement. The table is a consumer contract index, not another image checker
or a claim that preflight checks every requirement of a role.

The Dashboard preflight reads actual native MGR metadata from a temporary
MON/MGR fixture. The quick check's Python module dependency/load probe uses
substitutes for MGR's embedded bindings; it does not establish native `CanRun`.
Likewise, the clock operation's manifest/ELF admission is distinct from the
publication check's complete filesystem and target-load qualification.

Select each offline tool contract on the image that will run the tool.
Before coordinated MON reopen, also select `monitor-validation` on the
retained MON daemon image. These checks probe the Python supervisor and
look up executables without running a store tool or opening a store.

<!-- BEGIN library-preflight -->
| Contract | Check key | Requirement | Documentation |
| --- | --- | --- | --- |
| `blockio` | `blockio.image-tools` | Keeper image tools and executable startup | [blockio image contract](EXTENSIONS.md#image-contract-2) |
| `netem` | `image.netem-tools` | Network fault helper tools, versions and JSON queries | [netem image contract](EXTENSIONS.md#image-contract) |
| `zone-boundary` | `image.zone-tools` | Zone router/route-agent sleep, sh, cat, wc and ip tools | [zone boundary helper](IMAGE_REQUIREMENTS.md#zone-boundary-helper) |
| `capture` | `image.capture` | Capture helper tools, non-root user, version and filter compilation | [capture image contract](EXTENSIONS.md#image-contract-1) |
| `clock` | `image.clock-interposer` | Default-build manifest, matching file hash and ELF admission | [clock image contract](EXTENSIONS.md#image-contract-3) |
| `native-command` | `image.python3` | Python supervisor's Linux process primitives | [role requirements](IMAGE_REQUIREMENTS.md#role-requirements) |
| `bootstrap` | `image.bootstrap-tools` | First MON's executable lookups | [component uses](IMAGE_REQUIREMENTS.md#where-each-component-is-used) |
| `rgw-metadata` | `image.curl` | Multisite metadata transport's curl lookup | [component uses](IMAGE_REQUIREMENTS.md#where-each-component-is-used) |
| `immutable-object-cache` | `image.python3` | Python supervisor's Linux process primitives for cache commands | [role requirements](IMAGE_REQUIREMENTS.md#role-requirements) |
| `immutable-object-cache` | `image.cache.renameat2` | Python ctypes and libc renameat2 binding | [component uses](IMAGE_REQUIREMENTS.md#where-each-component-is-used) |
| `immutable-object-cache` | `image.cache.flock` | Cache lease flock executable | [component uses](IMAGE_REQUIREMENTS.md#where-each-component-is-used) |
| `immutable-object-cache` | `image.cache.binary` | Immutable object cache executable | [component uses](IMAGE_REQUIREMENTS.md#where-each-component-is-used) |
| `immutable-object-cache` | `image.cache.plugin` | librbd parent_cache plugin | [component uses](IMAGE_REQUIREMENTS.md#where-each-component-is-used) |
| `dashboard` | `image.dashboard` | Native MGR's Dashboard module availability and CanRun | [optional MGR role](ROLES.md#the-mgr-modules-role) |
| `ceph-objectstore-tool` | `image.python3` | Python supervisor's Linux process primitives | [role requirements](IMAGE_REQUIREMENTS.md#role-requirements) |
| `ceph-objectstore-tool` | `image.ceph-objectstore-tool` | `ceph-objectstore-tool` executable lookup | [component uses](IMAGE_REQUIREMENTS.md#where-each-component-is-used) |
| `ceph-bluestore-tool` | `image.python3` | Python supervisor's Linux process primitives | [role requirements](IMAGE_REQUIREMENTS.md#role-requirements) |
| `ceph-bluestore-tool` | `image.ceph-bluestore-tool` | `ceph-bluestore-tool` executable lookup | [component uses](IMAGE_REQUIREMENTS.md#where-each-component-is-used) |
| `ceph-kvstore-tool` | `image.python3` | Python supervisor's Linux process primitives | [role requirements](IMAGE_REQUIREMENTS.md#role-requirements) |
| `ceph-kvstore-tool` | `image.ceph-kvstore-tool` | `ceph-kvstore-tool` executable lookup | [component uses](IMAGE_REQUIREMENTS.md#where-each-component-is-used) |
| `ceph-monstore-tool` | `image.python3` | Python supervisor's Linux process primitives | [role requirements](IMAGE_REQUIREMENTS.md#role-requirements) |
| `ceph-monstore-tool` | `image.ceph-monstore-tool` | `ceph-monstore-tool` executable lookup | [component uses](IMAGE_REQUIREMENTS.md#where-each-component-is-used) |
| `monitor-validation` | `image.python3` | Python supervisor's Linux process primitives | [role requirements](IMAGE_REQUIREMENTS.md#role-requirements) |
| `monitor-validation` | `image.ceph-kvstore-tool` | `ceph-kvstore-tool` executable lookup | [component uses](IMAGE_REQUIREMENTS.md#where-each-component-is-used) |
| `monitor-validation` | `image.ceph-monstore-tool` | `ceph-monstore-tool` executable lookup | [component uses](IMAGE_REQUIREMENTS.md#where-each-component-is-used) |
| `monitor-validation` | `image.sh` | `sh` executable lookup | [common requirements](IMAGE_REQUIREMENTS.md#common-requirements) |
| `monitor-validation` | `image.cat` | `cat` executable lookup | [common requirements](IMAGE_REQUIREMENTS.md#common-requirements) |
<!-- END library-preflight -->

### Zone boundary helper

The caller-selected helper of `ceph.ZoneConfig.WithHelperImage` provides
`sleep`, `sh`, `cat`, `wc` and `ip` for its routers and route agents. The zone
image preflight shares the operation's tool probe and refusal classification;
in particular, it checks `cat` and `wc` before zone setup uses them. Root,
router sysctls and route-agent `NET_ADMIN` remain engine configuration checks.

This consumer contract is separate from the five-tool netem image contract
(`sh`, `sleep`, `tc`, `ip`, `python3`). A minimal zone helper can satisfy it
without `tc` or `python3`; selecting the published netem helper is one way to
supply the zone tools. It is a library operation requirement, not an additional
role baseline or extension publication gate.

## Validation

[image/check.py](../image/check.py) verifies these requirements for any local
image. Quick checks verify required executable, library and class presence
and loading. Functional checks exercise real cluster operations. Missing
requirements fail validation; file presence or a successful `--version`
does not establish functional compatibility.

Netem and capture require functional checks in addition to their quick checks.
Clock, blockio and insmoder require quick checks. Netem and clock use each
published release's official and essential images, so an unavailable essential
tag can block those helpers. Capture uses official images. Blockio and
insmoder need no target.

The quick check alone gates role image publication. The requirements are the
commands, daemons and libraries that ceph-testcontainers-go uses, so an image
that lacks one cannot serve its role at all and is not published. Whether a
provided command or daemon works without defects is a separate question: the
official image can carry a release's own bugs. The functional scenarios answer
part of it and run in the publication workflow as auxiliary evidence: their
outcome is recorded with each published cohort and does not block publication
(see [Releases](RELEASES.md#building-checking-and-publishing)).

See [Test Scenarios](TEST_SCENARIOS.md) for checker commands, scenario steps,
pass criteria, validation scope and result interpretation.
