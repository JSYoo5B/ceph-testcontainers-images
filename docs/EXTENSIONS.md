# Building extensions

An extension image, also called a helper, holds a tool for one kind of fault or
observation that a Ceph container cannot make itself. `bin/build-extension`
builds it from its directory in [extensions](../extensions),
`bin/check-extension` checks its contract, and `bin/test-extension` runs a
functional test where there is one:

```sh
bin/build-extension netem
bin/check-extension netem ceph-testcontainers:extension-netem
bin/test-extension netem delay ceph-testcontainers:extension-netem --release 20.2.6
```

| Helper | What it is for | How it runs |
| --- | --- | --- |
| `netem` | Delay, loss, rate limits and packet faults on the network of a container | In the target's network namespace with `NET_ADMIN` |
| `capture` | Recording the packets of a container with `tcpdump` | In the target's network namespace, as a non-root user with `NET_RAW` |
| `blockio` | Block device faults with device-mapper and loop devices | Privileged, on storage that the caller owns |
| `fs` | Formatting an ext4, XFS or Btrfs volume, or failing at a chosen point of it | Unprivileged, with access to the one target |
| `clock` | Shifting the wall clock of one Ceph daemon | Never. The caller copies a library out of it. |
| `insmoder` | Inserting kernel modules that you built | Privileged, on the engine's kernel |

The library uses a helper only when a test selects a feature that needs it, and
checks the image and the engine before it changes anything. The sections below
are the contracts. An image of your own can replace a published helper when it
meets the contract; its packages, file layout and labels do not matter, unless
the contract names them. The version of a contract is the tag of the published
helper, for example `ceph-testcontainers-netem:v1`.

`netem`, `capture`, `blockio`, `insmoder` and `fs` are built on a pinned Debian 12
base with Debian's packages, and `clock` holds only its files.
`/usr/share/ceph-testcontainers/SOURCES.txt` in each image names the sources.
Published helpers also have the labels `io.ceph-testcontainers.extension` and
`io.ceph-testcontainers.extension.contract`.

## Functional tests

`bin/check-extension` needs no Ceph image. A functional test pulls the official
image of the release and, except for `capture`, the published `essential` image,
and uses containers of them as targets. The [catalogue](CATALOGUE.md#helpers)
lists the releases on which the tests passed.

| Command | A pass shows |
| --- | --- |
| `bin/test-extension netem delay <image>` | A delay slows requests to the target, can be changed, outlives the helper, and is gone after its removal or a restart of the target |
| `bin/test-extension netem selectors <image>` | Each [selector profile](#selector-profiles) delays and drops exactly the selected packets. Other peers, ports and address families are not affected. |
| `bin/test-extension netem rate <image>` | The [bandwidth profile](#bandwidth-profile) limits the selected transfers together to the rate |
| `bin/test-extension netem packet-faults <image>` | The [packet-fault profile](#packet-fault-profile) reorders, duplicates and corrupts selected packets, and TCP still delivers the data |
| `bin/test-extension capture traffic <image>` | A capture has exactly the packets of its filter, over IPv4 and IPv6. It ends correctly on a stop, a packet limit, a kill, and a loss or restart of the target. |
| `bin/test-extension clock load <image>` | The library loads in the official and `essential` images, shifts the wall clock of a process and leaves its monotonic clock alone |

`blockio` and `insmoder` have no functional test here. What they do depends on
the engine's kernel, and their checks neither use a device nor insert a module.
Test them on your own engine.

`fs` needs no functional test. `bin/check-extension` itself formats files inside
the helper in every mode and reads the result back.

The tests ran on Docker Engine on Linux. Before you rely on a helper on another
engine, such as Docker Desktop, rootless Docker or Podman, run its functional
test there.

## netem helper (contract 1)

The helper runs in the network namespace of a target container (Docker network
mode `container:<target>`) and delays or drops the packets that leave the target.
Only the helper has `NET_ADMIN`; the target keeps its image and permissions.

### netem image contract

| Requirement | Detail |
| --- | --- |
| Platform | Linux `arm64` or `amd64`. The container runs as root. |
| Entry | The module overrides entrypoint and command; `sleep infinity` keeps an idle helper running. |
| Executables on `PATH` | `sh`, `sleep`, `tc`, `ip`, `python3` |
| Versions | `tc -V` and `ip -V` report an iproute2 version. |
| JSON queries | `tc -j -s qdisc show`, `tc -j -s filter show dev <interface>`, `ip -j link show`, `ip -j address show` and `ip -j route show` print valid JSON. |
| netem | `tc` parses `qdisc add ... netem delay <time> <jitter>`. Without `NET_ADMIN`, the kernel refuses the request with `Operation not permitted`; `tc` must not fail earlier because it lacks netem. |
| Selectors | `tc` parses `qdisc add ... prio bands 3 priomap ...` and `filter add ... u32` with `match ip` and `match ip6` keys for `dst`, `protocol`, `dport` and `sport`, and a `match u8 <value> <mask> at <offset>` key. Without `NET_ADMIN`, the kernel refuses each with `Operation not permitted`. |
| Rate (bandwidth profile only) | `tc` parses `qdisc add ... netem rate <rate>bit limit <packets>`, alone and after `delay <time>`. Without `NET_ADMIN`, the kernel refuses it with `Operation not permitted`; a `tc` that cannot parse the rate fails earlier with `What is "rate"?`. |
| Packet faults (packet-fault profile only) | `tc` parses `qdisc add ... netem delay <time> <jitter> <correlation> reorder <percent> <correlation> duplicate <percent> <correlation> corrupt <percent> <correlation>`, and `delay 0us 0us 0% duplicate <percent> <correlation>`. Without `NET_ADMIN`, the kernel refuses each with `Operation not permitted`; a `tc` that cannot parse a fault fails earlier, as with `What is "corrupt"?`. |
| Command supervision | `python3` imports `base64`, `ctypes`, `json`, `os`, `select`, `signal`, `subprocess`, `sys` and `time`, and `prctl(PR_SET_CHILD_SUBREAPER)` succeeds through `ctypes`. Modules run every `tc` command under a Python supervisor that they can cancel. |
| Filesystem | `/tmp` is writable. |
| Runtime closure | Each executable loads with its libraries and data. |

### What the engine must provide

- `NET_ADMIN` for the helper. Without it, every change fails with `Operation not permitted`.
- The kernel's netem qdisc (`sch_netem`) and, for the selector profiles, its prio
  qdisc (`sch_prio`) and u32 classifier (`cls_u32`), built in or loadable. For the
  optional profiles, netem must keep the rate, the limit and the faults that it is
  given and report them through `tc -j`.
- A target that runs on a private bridge network in its own namespace. A delay on
  a host-network target would slow the host, so modules refuse it.

### Behavior to plan for

- Removing the helper does not remove the qdisc. Remove the qdisc first.
- A restarted target gets a new namespace without the qdisc. A helper that still
  runs stays in the old one.
- The faults apply only to packets that leave the target. For the other direction
  of a path, use a helper at the peer. A TCP request to a delayed target takes the
  delay twice, for the SYN-ACK and for the answer.

### Selector profiles

A selector profile affects only the packets to selected peers, address families
and TCP ports. Contract 1 includes all of these:

| Profile | Selects |
| --- | --- |
| `ipv4-tcp-u32` | The target's IPv4 egress to peer B, TCP, destination port 7000 |
| `ipv6-tcp-u32` | The same over IPv6, for TCP directly after the IPv6 base header |
| `multi-peer-u32` | Three leaves in one hierarchy: peer B over IPv4 on port 7000, peer C over IPv4 on port 7001, and peer B over IPv6 on port 7000 |
| `tcp-sport-u32` | The target's TCP egress to peer B from source port 7000, over IPv4 and over IPv6: what a server on port 7000 in the target sends back to peer B when peer B connects to it |
| `tcp-setup-u32` | The target's TCP segments with SYN set to peer B, destination port 7000, over IPv4 and over IPv6: the target's connection attempts on that path, while its established connections pass |

All profiles use one hierarchy. Each address family has its own preference, IPv4
first, and each leaf names its u32 table:

```text
root prio 7e00:, 3 bands, every priority mapped to band 1 (7e00:1)
child netem 7e10:, parent 7e00:3
IPv4 leaves: preference 10, table 800:, handles 800::1, 800::2, ... -> 7e00:3
IPv6 leaves: the next preference and table (11 and 801: after IPv4 leaves, else 10 and 800:) -> 7e00:3
```

- A leaf matches `dport`, or `sport` for `tcp-sport-u32`. A `tcp-setup-u32` leaf
  also matches the SYN bit: `match u8 0x02 0x02 at 33`, or `at 53` over IPv6.
- Add the root and the child before the leaves, and remove them in reverse. Until
  a leaf exists, no packet is affected.
- The profiles do not select IPv6 packets with extension headers or fragments,
  IPv4 packets with options, or IPv4-mapped addresses.

### Bandwidth profile

This optional profile adds netem's own rate and queue limit to the child of a
selector hierarchy.

- The rate is in bits per second (`rate 16000000bit`) and a multiple of 8. `tc -j`
  prints it in bytes per second, under `options.rate.rate`.
- There is no burst. Ethernet headers count, so an application gets a little less
  than the rate: about 95% for a bulk TCP transfer.
- Packets that wait share one queue of `limit` packets. A packet that finds it full
  is dropped. The default is 1000; state it explicitly.
- A rate combines with a delay and a loss in the same qdisc (`netem delay 50ms rate
  16000000bit limit 1000`). netem keeps the earlier rate when a change names none,
  so state it in every change and remove the qdisc to end it.
- All selected packets of one target share the rate. Contract 1 has no separate
  rate for each peer.

### Packet-fault profile

This optional profile reorders, duplicates or corrupts a percentage of the
packets that a selector hierarchy selects.

- Each fault has a percentage and a correlation (`reorder 25% 50%`), and `tc -j`
  prints both as fractions.
- A reorder sends some packets ahead of those that wait for the delay, so it needs
  a delay. The reorder gap is 1.
- `tc` ignores the correlation of a duplicate without a delay before it. Always
  write one, for example `delay 0us 0us 0% duplicate 3% 10%`.
- A corrupt flips one bit. The receiver drops the packet when its checksum fails,
  and TCP sends it again. Ceph does not see a changed message.
- Duplicate and corrupt combine with each other, a delay, a loss and a rate, in the
  order delay, loss, faults, rate, limit.

These combinations are not part of the profile:

| Composition | Reason |
| --- | --- |
| Reorder without a delay | netem reorders by sending some packets ahead of the delayed ones. tc refuses it (`reordering not possible without specifying some delay`); the parser stage records that outcome. |
| Reorder with jitter | A jitter reorders packets by itself, and the two cannot be told apart. |
| Reorder with a rate | netem sends the reordered packets past the rate limit. |

Also not in contract 1: loss of a part of the packets, other loss models, `slot`,
other shapers such as `tbf` or `htb`, delay on the receiving side, and `ss` or `nft`.

## packet-capture helper (contract 1)

The helper runs `tcpdump` in the network namespace of a target container and
writes a capture file. It does not decode or judge the traffic of Ceph.

### packet-capture image contract

| Requirement | Detail |
| --- | --- |
| Platform | Linux `arm64` or `amd64`. |
| User | The image's own user is not root. The module runs the helper as that user and never as root, so `tcpdump` neither drops privileges nor changes the ownership of its output. |
| Capability | `tcpdump` holds `cap_net_raw` as a permitted and effective file capability. The module grants `NET_RAW` alone (`--cap-drop=ALL --cap-add=NET_RAW`) and does not set `no-new-privileges`, which would discard the file capability. |
| Entry | The module overrides entrypoint and command; `sleep infinity` keeps an idle helper running. |
| Executables on `PATH` | `sh`, `sleep`, `tcpdump`, `python3` |
| Version | `tcpdump --version` reports a tcpdump and a libpcap version. |
| Filter | `tcpdump -y EN10MB -d <filter>` compiles a filter without a device; an invalid filter fails with `can't parse filter expression`. The module compiles every filter this way before it starts a capture. |
| Capture | `tcpdump -p -i <interface> -s <snaplen> -c <packets> --immediate-mode -U -w <file> <filter>` writes classic pcap. Rotation (`-C`, `-G`, `-W`) and pcapng are not part of contract 1. |
| Readiness | tcpdump prints `tcpdump: listening on <interface>, link-type <type> ..., snapshot length <snaplen> bytes` on standard error once its device and filter are active. The module waits for that line and for the output file before it starts the workload. A running container or an existing file alone is not readiness. |
| Graceful stop | `SIGTERM` or `SIGINT` ends the capture with exit status 0, the file flushed and closed, and its statistics on standard error: `<n> packets captured`, `<n> packets received by filter`, `<n> packets dropped by kernel`. A statistic that tcpdump does not print, such as packets dropped by the interface, is unknown, not zero. |
| Bounds | A capture ends at `-c <packets>` or at the module's stop. The file can hold at most 24 + `<packets>` × (16 + `<snaplen>`) bytes; the module derives its byte bound from that, not from a rotation threshold. |
| Without `NET_RAW` | Because its file capability is effective, the kernel refuses to start `tcpdump` at all when `NET_RAW` is missing from the bounding set (Docker reports `exec ...: operation not permitted`). A capture is never attempted with fewer privileges. |
| Command supervision | `python3` imports `base64`, `ctypes`, `json`, `os`, `select`, `signal`, `subprocess`, `sys` and `time`, and `prctl(PR_SET_CHILD_SUBREAPER)` succeeds through `ctypes`. |
| Filesystem | `/tmp` is writable by the image's user; captures and the supervisor's markers live below it. |
| Runtime closure | Each executable loads with its libraries and data. |

### Limits of a capture

- After a kill, or the loss of the target, the file is partial. It has a valid
  header and whole records, except perhaps for the last one.
- The helper does not follow a restarted target. Start a new one.
- A target needs its own namespace on a private network. The helper never captures
  on the host.
- A capture file can hold payloads and addresses. CI does not upload one, and
  whoever keeps one has to protect it.

## blockio helper (contract 1)

The helper has the user-space tools for faults on block devices. The caller
creates and removes the storage, loop devices and device-mapper tables.

### blockio image contract

| Requirement | Detail |
| --- | --- |
| Platform and user | Linux `amd64` or `arm64`; the module runs the helper as root. |
| Entry | The module overrides entrypoint and command; `sleep infinity` keeps the helper idle. |
| Executables on `PATH` | `sh`, `sleep`, `mv` (to publish step results), `python3`, `dmsetup`, `losetup`, `blockdev`. |
| Device-mapper CLI | `dmsetup --help` loads and advertises `create`, `remove`, `suspend`, `resume`, `load`, `clear`, `targets`, `table`, `info`, `--verifyudev`, `--noudevsync` and `--uuid`. |
| Loop CLI | `losetup --help` advertises `--find`, `--show`, `--detach`, `--associated`, `--list`, `--json` and `--output`; `losetup --version` reports util-linux. |
| Block CLI | `blockdev --help` advertises `--getsize64`; `blockdev --version` reports util-linux. |
| Command supervision | `python3` imports `base64`, `ctypes`, `errno`, `json`, `os`, `select`, `signal`, `struct`, `subprocess`, `sys`, `tempfile` and `time`; `prctl(PR_SET_CHILD_SUBREAPER)` succeeds through `ctypes`. |
| Filesystem and closure | `/tmp` is writable; each executable loads with its shared-library dependencies. |

The engine must allow a privileged root container with access to its `/dev`, and
its kernel must already have the device-mapper targets `linear`, `error` and
`delay`. The helper loads no module. The caller refuses a missing target and a
device that is not its own.

## fs helper (contract 1)

The helper formats one target with ext4, XFS or Btrfs, or fails at a chosen point
of the format. The caller owns the target, decides that it may be overwritten and
removes it. The helper needs no Ceph credentials, network or capability.

### fs image contract

| Requirement | Detail |
| --- | --- |
| Platform and user | Linux `amd64` or `arm64`; the image's user is root. |
| Entry | No entrypoint. The default command `sleep infinity` keeps the helper idle for `docker exec`. |
| Executables on `PATH` | `sh`, `sleep`, GNU `dd`, `blkid`, `fs-format`; `mkfs.ext4`, `dumpe2fs`, `e2fsck`, `resize2fs`; `mkfs.xfs`, `xfs_info`, `xfs_repair`, `xfs_growfs`; `mkfs.btrfs`, `btrfs`. |
| Ordinary tools | All of them except `fs-format` are the unchanged tools of the distribution. No mode affects them. |
| Modes | `fs-format` behaves as described below for each of the three filesystems. |

### Formatting and injecting a failure

```text
fs-format [--mode MODE] TYPE TARGET [MKFS-OPTION...]
```

`TYPE` is `ext4`, `xfs` or `btrfs`. `TARGET` is the absolute path of an existing
block device or regular file. The remaining arguments go to `mkfs.<type>`.
`--mode` applies to this invocation only:

| Mode | Result |
| --- | --- |
| `normal` (default) | Formats the target and exits with the status of the format. |
| `fail-before` | Exits 70 before the first write to the target. |
| `fail-after` | Formats the target, then exits 70. If the format fails, exits with the status of that failure. |
| `stall` | Prints the line `fs-format: stalled before write` on standard output and waits. The target stays untouched. |

| Exit status | Meaning |
| --- | --- |
| 0 | The target is formatted. |
| 64 | The request is refused before any write: an unknown mode or type, a target that is missing or of another kind, or an XFS target that is not blank. |
| 70 | The injected failure. |
| 128 + N | Signal N ended the invocation. |
| Other | The status of the command that failed. |

This formats a disposable file in a volume, and shows that `fail-after` leaves a
filesystem:

```sh
docker volume create fs-demo
docker run --rm --network none --cap-drop ALL -v fs-demo:/work \
  ghcr.io/jsyoo5b/ceph-testcontainers-fs:v1 \
  sh -c 'truncate -s 512M /work/disk; fs-format --mode fail-after xfs /work/disk -q; echo "exit $?"; blkid -p /work/disk'
docker volume rm fs-demo
```

For a block device, replace the volume with `--device <device>:/dev/target` and
name `/dev/target`.

- **XFS:** `mkfs.xfs` needs a privilege to format a block device directly.
  `fs-format` formats a sparse file below `TMPDIR` (default `/tmp`) and copies it
  to the target with `dd conv=sparse`. The copy skips zeros, so the target must
  read as zeros; `fs-format` reads all of it first. `fail-before` and `stall` act
  after the sparse file is complete and before the copy.
- **XFS sector size:** the filesystem gets at least the logical sector size of the
  target device, because the kernel cannot mount it otherwise. A larger
  `-s size=<bytes>` of the caller is kept. A smaller one fails before the copy.
- **Cancellation:** `SIGTERM`, `SIGINT` or `SIGHUP` to `fs-format` stops the running
  command and removes the sparse file. Ending a `docker exec` client sends no
  signal. Signal the process, or remove the container.
- **Waiting for the stall:** the line goes to the output of that invocation, so
  redirect it to a file of your own when several run in one container.
- A cancelled or failed write leaves the target in an undefined state.
- The kernel that mounts the filesystem must support the features that the
  helper's mkfs enables by default. Pass mkfs options to turn them off.

## clock helper (contract 1)

The helper holds one library, libfaketime's `default` build, and its build
manifest. A module copies the library into a Ceph daemon container and preloads it
into that daemon only, so that `clock_gettime(CLOCK_REALTIME)` is shifted.

### clock image contract

| Requirement | Detail |
| --- | --- |
| Platform | Linux `amd64` or `arm64`. |
| Entry and executables | None. The image has no executable, entrypoint or command. A module creates a container of it with an entrypoint of its own, never starts it, and reads the two files below through the engine's archive API, as `docker cp` does. |
| Interposer | `/opt/ceph-testcontainers/clock/libfaketime.so.1`: a regular file that is a little-endian ELF64 shared object for the platform's machine (`x86_64` or `aarch64`). It does not export `syscall`. No other file of the image is named `libfaketime*`, and no other file is under `/opt/ceph-testcontainers/clock`. |
| glibc bound | Every symbol version that the interposer needs is a glibc version (`GLIBC_x.y` or `GLIBC_x.y.z`) no newer than `GLIBC_2.34`. That is the glibc of CentOS Stream 9, on which the official images of Squid and Tentacle are built. An image with an older glibc, or without glibc, cannot load the interposer. |
| Build manifest | `/opt/ceph-testcontainers/clock/build.json`: one JSON object with exactly `schema` 1; `source` with `repository`, `tag`, `commit` and `tree` (a 40-digit commit and tree); `toolchain` with `compiler` and `libc`; `architecture` (the platform's machine); and `interposer` with `path` (the interposer path above), `sha256` (the hash of that file), `build` `default`, `intercept_syscall` `false` and `compile_flags` (the empty string: the upstream default compile flags, without `-DINTERCEPT_SYSCALL`). |
| No executable | No regular file of the image has an execute bit, the interposer included. |
| Interposer load | In a container of a Ceph image, with `LD_PRELOAD` naming the interposer, `FAKETIME_DONT_FAKE_MONOTONIC=1`, `FAKETIME_TIMESTAMP_FILE` naming a file that the caller owns and `FAKETIME` unset: a `+0` file leaves the public `clock_gettime(CLOCK_REALTIME)` of that process within 5 seconds of an uninstrumented reader, a `+3600` file moves it by 3600 seconds within 5 seconds, and its `CLOCK_MONOTONIC` stays the uninstrumented clock. |

### Limits of the clock shift

- The official and `essential` images of 18.2.0, 18.2.1 and 18.2.2 have a glibc
  that is too old for the library.
- Only the public `clock_gettime` is shifted. The libc `syscall()`, the vDSO and
  raw system calls show the real time.
- libfaketime's other build, `intercept-syscall`, hangs every process that loads
  tcmalloc, as the Ceph daemons do. An image with it fails the check.
- The check and the test start no Ceph daemon. Whether a daemon reports
  `MON_CLOCK_SKEW` is for the caller's tests.

## insmoder helper (contract 1)

The helper inserts kernel modules that you supply, in the order that you give, and
reports which of them stay loaded. It contains no module and no compiler, and it
never downloads or builds one.

| Party | Owns |
| --- | --- |
| Operator | Source selection, configuration, toolchain and build of every module; custody of the `.ko` files; their compatibility with the target kernel, reassessed after every engine or Desktop update; the dependency order; the decision to restart the engine's VM. |
| Consumer (the setup tool that runs the helper) | The selected engine, the helper image reference, the transfer of the operator's files, the engine reservation, every helper container and staging resource it creates, the state volume, and the report it gives the operator. |
| Helper | The input and target checks below, insertion in the plan's order, the durable journal and the outcome of each module. |

The helper does not verify where a module comes from. A loaded module proves
neither that it works nor that its origin can be trusted.

### insmoder image contract

| Requirement | Detail |
| --- | --- |
| Platform and user | Linux `amd64` or `arm64`; runs as root. |
| Executables on `PATH` | `sh`, `python3`, `insmod` and `modinfo` (kmod), and `insmoder`, the entrypoint. |
| Commands | `insmoder check`, `load --confirm-engine-kernel`, `status`, `verify-restart` and `retire`; `insmoder --help` lists them. |
| Refusal without input | `insmoder check` without a plan exits 2 and prints a result with `"result": "refused"` and `"kind": "invalid_input"`, before any kernel query. |
| Contents | No file named `*.ko` or `*.ko.*`, and no `gcc`, `cc`, `make` or `ld` on `PATH`. |

### Running it

Run the helper with `--privileged --pid=host --network=none --read-only --tmpfs
/tmp` and two volumes of the selected engine:

| Mount | Commands | Content |
| --- | --- | --- |
| `/input`, read-only | `check`, `load` | The plan `modules.json` and exactly the files it names. |
| `/state`, writable | `load`, `status`, `verify-restart`, `retire` | `journal.json`, a lock file and retired journals. |

The engine can be remote, so a path of the client cannot be mounted. Create the
input volume, copy the files into it through a stopped container that mounts it
writable (`docker cp`), remove that container, and mount the volume read-only into
the helper.

The plan:

```json
{
  "contract": 1,
  "modules": [
    {"name": "krb5", "file": "krb5.ko", "sha256": "<64 hex>"},
    {"name": "krb5enc", "file": "krb5enc.ko", "sha256": "<64 hex>"},
    {"name": "libceph", "file": "libceph.ko", "sha256": "<64 hex>"},
    {"name": "rbd", "file": "rbd.ko", "sha256": "<64 hex>"}
  ],
  "provenance": {"note": "operator statement, recorded as given"}
}
```

- `modules` is the insertion order, 1 to 32 entries. List also the dependencies
  that a module does not declare, such as `krb5enc`, which the kernel RBD and CephFS
  clients load on demand.
- A name uses `[A-Za-z0-9_]`. A file is a plain `.ko` name in the top directory of
  the volume and at most 64 MiB.
- `provenance` is optional and is recorded as given.

`check` and `load` refuse the whole plan before any insertion when:

- the plan is missing, unreadable, of another contract or has unknown fields;
- the volume holds a file the plan does not name, or lacks one it names;
- a file is not a regular file, is too large or differs from its `sha256`;
- a file is not a relocatable 64-bit little-endian ELF object for the running
  machine;
- `modinfo` names another module, or its vermagic release is not the running
  kernel release;
- a dependency that `modinfo` lists is neither earlier in the plan nor
  resident.

`check` inserts nothing. It also reports whether the engine can load modules
(initial user namespace, `CAP_SYS_MODULE`, `kernel.modules_disabled=0`) and unload
them (`CONFIG_MODULE_UNLOAD`). The kernel still decides about each insertion, and
the helper never bypasses it.

### Results

The helper prints one JSON object and exits with:

| Exit | Result | Meaning |
| --- | --- | --- |
| 0 | `checked`, `complete`, `observed`, `restart_verified`, `retired` | The command did what it reports. |
| 2 | `refused` | Nothing was inserted by this attempt. `kind` is `invalid_input`, `incompatible_input`, `missing_dependency`, `denied` (prerequisites), `not_confirmed`, `busy` (another helper holds the state lock), `state_conflict` or `helper_error`. |
| 3 | `partial`, `failed`, `restart_not_verified` | An insertion failed: `partial` when this attempt inserted a module first, `failed` when it inserted none. |
| 4 | `uncertain` | An insertion was interrupted (timeout or error), the engine restarted during setup, or an operation failed once an insertion had begun (writing the journal, reading residency). The kernel may hold modules of this attempt; `journal_persisted` is false when the last journal write failed, and `report` is replaced by `report_error` when it could not be read. |

Each module of a `load` has one outcome:

| Outcome | Meaning |
| --- | --- |
| `inserted` | `insmod` succeeded and the module is resident. |
| `already_resident` | Resident before this setup inserted it. Only the name is known; the binary, its origin and its parameters are not established, and it is not counted as an addition. |
| `owned_resident` | Inserted by this setup earlier in the same boot from the same file; not inserted again. |
| `resident_after_interruption` | An interrupted insertion of this setup left it resident. Which binary the kernel holds is not established. |
| `denied` | `insmod` failed with a permission or key error; the module is absent. |
| `failed` | `insmod` failed otherwise (format, unknown symbol, ...); the module is absent. |
| `refused` | A different file was inserted under this name earlier in the boot (replacement requires a restart), or the engine restarted during setup (load result `uncertain`). |
| `uncertain` | The insertion was interrupted; the journal keeps its intent. |

A `load` stops at the first module that is not resident and does not undo the
earlier ones. The helper writes each intent to the journal before it inserts, so an
interrupted run leaves a record. The next `load` of the same plan inserts only what
is still missing, and keeps `uncertain` for what the interruption left open.

`status` reports the journal, every attempt with its provenance, the modules that
this setup `added`, those that are `resident_now`, what is `unresolved`, and
`restart_required`. It cannot tell from which file a resident module came.

### Removing modules

The helper cannot unload or replace a loaded module, and removing the helper does
not remove one. On a kernel without `CONFIG_MODULE_UNLOAD`, such as that of Docker
Desktop, every inserted module stays until the engine's VM restarts. The operator
restarts it, because that stops every other container of the VM.

After the restart, `verify-restart` succeeds when the kernel has booted again and
none of the added modules is resident. `retire` verifies the same, archives the
journal and allows a new `load`. A new Ceph release alone needs neither new modules
nor a restart.
