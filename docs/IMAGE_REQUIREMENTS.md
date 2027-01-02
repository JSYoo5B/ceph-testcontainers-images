# Requirements

An image can take a role when it has every program, library, module and plugin
that this document lists for the role. The list is exactly what
[ceph-testcontainers-go](https://github.com/JSYoo5B/ceph-testcontainers-go)
uses. The official Ceph image meets it for every role, and
[`bin/check-role`](CHECKING.md) checks any other image. How an image is built,
and on which distribution, does not matter.

An extension image has a separate contract; see [Building extensions](EXTENSIONS.md).

## Roles

| Role | Required capability |
| --- | --- |
| essential | MON, MGR, OSD and offline store tools `ceph-bluestore-tool`, `ceph-objectstore-tool`, `ceph-kvstore-tool` and `ceph-monstore-tool`; ceph CLI, keyring/monmap bootstrap, CRUSH map compilation with `crushtool`, Python command supervision, release always-on MGR modules and volumes/rbd_support/mirroring/snap_schedule with dependencies; BlueStore, rbd/rgw/cephfs/hello/lock classes, compressor and erasure-code plugins |
| client | ceph/rados/rbd and offline CRUSH/OSD map diagnostics (`crushtool`, `osdmaptool`); Python rados/rbd/cephfs, ceph_argparse/ceph_daemon; libradosstriper, librbd LUKS1/LUKS2, libcryptsetup and cryptsetup executable; Python command supervision and [kernel client userspace](#kernel-client-userspace) |
| cephfs | MDS, cephfs-mirror and recovery tools `cephfs-journal-tool`, `cephfs-data-scan` and `cephfs-table-tool`, their libraries, local ceph CLI and Python process supervision for cephfs-mirror admin-socket reads |
| rbd-aux | rbd-mirror and cache-capable client runtime: rados/rbd CLI/bindings, ceph-immutable-object-cache and the librbd parent_cache plugin, local ceph CLI and Python process supervision for cache operations |
| rgw | RGW Beast/TLS, radosgw-admin, mv and readlink; ceph/Python runtime for independently invoked per-zone setup containers, and Python process supervision for gateway-local administration |
| all | Union of the five responsibilities |
| mgr-modules | Optional replacement MGR process image: the baseline MGR of essential plus additional MGR modules; see [below](#the-mgr-modules-role) |

- MON, MGR and OSD run in separate containers of the `essential` image. MGR
  modules, OSD classes and plugins belong to the image of their daemon.
- Ordinary RBD needs `essential` and `client`, not `rbd-aux`. The immutable
  object cache, its plugin and the librbd client that uses them run in one
  container, so `rbd-aux` has all three.
- An image may contain more than its role needs. An optional program never
  brings in the packages of another role: `client` keeps `ceph-dencoder` where
  its own packages include it.
- No role falls back to another image. A missing role is an error.
- The offline tools need an image of the same Ceph release as the store, and the
  daemon that owns the store must be stopped. `cephfs-data-scan` and
  `cephfs-table-tool` need a running RADOS instead.

## Common requirements

These apply to every role.

- Platform: Linux `arm64` or `amd64`. Containers run as root. See [Runtime permissions](#runtime-permissions).
- Entry: the module overrides entrypoint and command. Images must not depend on cephadm, systemd or an image-specific entrypoint, and daemons run in the foreground.
- Shell and utilities: `/bin/sh` and the core utilities `mkdir`, `cp`, `cat`, `rm`, `test`, `sleep`, `hostname` and `awk` are executables on `PATH`, as in the official image. `hostname -i` prints the container address, and `sleep infinity` keeps an idle container running.
- Filesystem: the standard Ceph paths `/etc/ceph`, `/var/lib/ceph`, `/var/run/ceph` (a symlink to `/run/ceph` is fine) and `/var/log/ceph` are writable, `/tmp` is sticky (normally `1777`), and new directories can be created for files the module copies in.
- Runtime closure: every role executable loads, including its ELF loader, shared libraries, Python ABI and imports, and every module or plugin the daemon loads at runtime. Package names may differ between distributions.
- Identity: the image contains no cluster. FSID, CephX keys, daemon IDs, addresses and ports are injected at run time, and daemons start from empty data directories.
- Networking: daemons accept addresses supplied at run time on both bridge and Linux host networks. No address, port or endpoint is fixed in the image.
- Storage: OSDs initialize with `--mkfs` on a sparse BlueStore file. Ordinary daemon and userspace scenarios need no block devices, LVM, privileged mode or kernel mounts.
- Versions: Ceph executables report `ceph version <release> (<commit>)` for `--version`. All Ceph executables in one image report the same release and commit, and images combined in one cluster report the same release.

## Role requirements

`essential`, `client`, `rgw`, `rbd-aux`, `cephfs` and `all` provide `python3` on
`PATH`. The library runs its commands under a Python supervisor, so Python must
be able to start a child in its own process group, observe its exit with
`waitid(..., WNOWAIT)` and signal the group. On `essential`, Python also imports
`urllib.request` and `ssl` for the HTTP and TLS probes.

### Kernel client userspace

The library can start a privileged helper from `client` or `all` that maps an
RBD image or mounts CephFS through the kernel. Both images therefore provide:

- `rbd device map`. The helper removes the mapping through the kernel's RBD bus.
- The libc symbols `setns`, `sethostname`, `mount` and `umount2`, reachable with
  `ctypes.CDLL(None, use_errno=True)`.

The engine provides the kernel drivers. To format a new ext4 volume, the caller
supplies another image with `mkfs.ext4`.

## Where each component is used

This table names the library feature that needs each component. `common` applies
to every role.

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
| `curl` | Optional metadata comparison in the zone's setup image (default `rgw`) | Supervised GET requests to the RGW multisite metadata master's admin log endpoint. `curl` is optional: `bin/check-role` does not require it, and the library has a fallback without it. |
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

## The mgr-modules role

`mgr-modules` replaces only the image of the MGR process, for tests that need a
module which `essential` does not have, such as the dashboard. MON and OSD stay
on `essential`. The role is not part of `all`.

### Baseline role

Any image used as `mgr-modules` must provide, like the MGR of `essential`:

- `ceph-mgr` with its ELF and Python runtime, and the local CLI `ceph` and
  `ceph-conf`. Its release and commit must match the cluster's other role
  images; the checker refuses a role set with different releases.
- The launch path the module injects: `/bin/sh`, `mkdir` and `cp` for the
  MGR script, writable `/etc/ceph`, `/var/lib/ceph`, `/var/run/ceph`,
  `/var/log/ceph` and `/tmp`, supplied networking and a caller-controlled
  entrypoint. Readiness runs `test -S` on the admin socket. The other common
  requirements of [this document](#common-requirements) apply too.
  Admin socket commands to the MGR run from the control container through
  the shared run directory, not inside the MGR image.
- The baseline modules: the release's always-on modules (balancer, crash,
  devicehealth, orchestrator, pg_autoscaler, progress, rbd_support, status,
  telemetry and volumes, as `ceph mgr module ls` reports them) and volumes, rbd_support,
  mirroring and snap_schedule, each with `mgr_module.py` and the transitive
  Python and module dependencies. These keep cluster health and the RBD,
  CephFS and RGW fixtures working when the MGR runs from this image.

### Published image

The published `mgr-modules` image has every MGR module that the official image
of the release ships, with everything that the modules import. For 20.2.4 these
are 34 modules, among them `dashboard`, `cephadm`, `diskprediction_local`,
`k8sevents` and `rook`. `image-manifest.json` and the
`io.ceph-testcontainers.mgr-modules` label list them. A module that cannot run in
the official image cannot run here either; the
`io.ceph-testcontainers.mgr-modules-source-cannot-run` label names it with the
reason, and the check does not require it.

### Your own image

An image of your own needs the baseline and the modules that your tests use, not
the whole published list. `bin/check-role mgr-modules <image> --mgr-module <name>`
requires a module in addition to the baseline; any module name is accepted.

An installed module is not enabled. The caller enables and configures it. Some
modules also need an outside system that no image provides: `cephadm`, `rook` and
`k8sevents` need managed hosts or a Kubernetes cluster, parts of the dashboard and
`nfs` need an orchestrator, and `alerts`, `influx`, `telegraf` and `prometheus`
need a receiver.

## Runtime permissions

Permissions follow the operation, not the image. The privileges of a kernel
client are never the default of an ordinary client from the same image.

| Operation | Image | User | Privileges | Filesystem |
| --- | --- | --- | --- | --- |
| Ceph daemons, bootstrap, userspace clients and command containers | Role images | root | Engine defaults; no device access | Writable root filesystem |
| Go kernel helper for RBD mapping, filesystem mounting and recovery | client or all | root | Privileged, host PID namespace, engine `/dev` and owner state bound into the helper | Writable root filesystem |
| Formatting a fresh ext4, XFS or Btrfs volume | fs helper, or another formatter that the caller selects | Formatter image’s default user | Read/write access to the owned device, no network or privileged mode | Writes the filesystem to the device |
| Application under test that consumes a prepared device or mount | The caller's image | The caller's | Only the handed-off device or mount; no Ceph tools, credentials or mount privilege | The caller's |
| netem | netem helper | root | `NET_ADMIN` alone in the target's network namespace | Writable |
| capture | capture helper | `tcpdump` | `NET_RAW` alone, no `no-new-privileges` | `/tmp` writable |
| blockio | blockio helper | root | Privileged, the engine's `/dev`, no network | Writable |
| insmoder | insmoder helper | root | Privileged, host PID namespace, no network | Read-only with a `/tmp` tmpfs |
| clock | clock helper | never runs | none: the caller copies its files out | not started |

For ordinary daemon and userspace containers:

- Running as another user than root is not supported.
- With a read-only root filesystem, the caller supplies writable mounts for
  `/etc/ceph`, `/var/lib/ceph`, `/var/run/ceph` (or `/run/ceph`),
  `/var/log/ceph`, `/tmp` and every directory that receives a copied file.
- `no-new-privileges` and the default seccomp profile of the engine work.
- No daemon or userspace client gets a capability beyond the engine's defaults.

## What a tag guarantees

A published tag is built again when it lacks a component or has a packaging
defect. The new image has the same tag, so whoever selects the tag gets the fix.
Whoever pins a digest does not.

- A new build of a tag may add components and update distribution packages. The
  Ceph version stays the one in the tag.
- It passes the same check as the first build.
- It never removes a requirement that this document lists for the role, or that
  [an extension contract](EXTENSIONS.md) lists for the helper. A change that
  removes one gets a new tag: a new role name, or the next contract version of the
  helper. The old tags keep what they had.

## Library preflight checks

The library can check an image before it starts an operation. This table maps the
keys of those checks to the requirements above. The library compares it with its
own list, so a change of its checks changes this table too.

<!-- BEGIN library-preflight -->
| Contract | Check key | Requirement | Documentation |
| --- | --- | --- | --- |
| `blockio` | `blockio.image-tools` | Keeper image tools and executable startup | [blockio image contract](EXTENSIONS.md#blockio-image-contract) |
| `netem` | `image.netem-tools` | Network fault helper tools, versions and JSON queries | [netem image contract](EXTENSIONS.md#netem-image-contract) |
| `zone-boundary` | `image.zone-tools` | Zone router/route-agent sleep, sh, cat, wc and ip tools | [zone boundary helper](IMAGE_REQUIREMENTS.md#zone-boundary-helper) |
| `capture` | `image.capture` | Capture helper tools, non-root user, version and filter compilation | [capture image contract](EXTENSIONS.md#packet-capture-image-contract) |
| `clock` | `image.clock-interposer` | Default-build manifest, matching file hash and ELF admission | [clock image contract](EXTENSIONS.md#clock-image-contract) |
| `native-command` | `image.python3` | Python supervisor's Linux process primitives | [role requirements](IMAGE_REQUIREMENTS.md#role-requirements) |
| `bootstrap` | `image.bootstrap-tools` | First MON's executable lookups | [component uses](IMAGE_REQUIREMENTS.md#where-each-component-is-used) |
| `rgw-metadata` | `image.curl` | Multisite metadata transport's curl lookup | [component uses](IMAGE_REQUIREMENTS.md#where-each-component-is-used) |
| `immutable-object-cache` | `image.python3` | Python supervisor's Linux process primitives for cache commands | [role requirements](IMAGE_REQUIREMENTS.md#role-requirements) |
| `immutable-object-cache` | `image.cache.renameat2` | Python ctypes and libc renameat2 binding | [component uses](IMAGE_REQUIREMENTS.md#where-each-component-is-used) |
| `immutable-object-cache` | `image.cache.flock` | Cache lease flock executable | [component uses](IMAGE_REQUIREMENTS.md#where-each-component-is-used) |
| `immutable-object-cache` | `image.cache.binary` | Immutable object cache executable | [component uses](IMAGE_REQUIREMENTS.md#where-each-component-is-used) |
| `immutable-object-cache` | `image.cache.plugin` | librbd parent_cache plugin | [component uses](IMAGE_REQUIREMENTS.md#where-each-component-is-used) |
| `dashboard` | `image.dashboard` | Native MGR's Dashboard module availability and CanRun | [optional MGR role](IMAGE_REQUIREMENTS.md#the-mgr-modules-role) |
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

The image that a caller gives to `ceph.ZoneConfig.WithHelperImage` provides
`sleep`, `sh`, `cat`, `wc` and `ip` for the routers and route agents of a zone.
The published `netem` helper has all of them. A smaller image without `tc` and
`python3` also works.
