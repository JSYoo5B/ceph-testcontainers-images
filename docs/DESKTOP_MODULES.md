# Docker Desktop kernel-module images

These images provide modules and a one-shot loader for the fixed macOS arm64
pilot: Docker Desktop 4.101.0 (247714), Engine 29.10.1, Linux
`7.0.14-linuxkit`, **Apple Virtualization framework**. They are independent
of Ceph role images. They neither replace the engine kernel nor configure a
fixture. Other VMMs, architectures, Windows and automatic update coverage
are outside this contract.

Use the Go repository's `scripts/desktop/module_setup.py` for selected-engine
preflight, export, build and explicit loading. The consumer checks the
Desktop/Engine versions and records the operator-confirmed VMM selection.
This repository builds the files, validates their image requirements and
publishes only on explicit invocation.

## Build and artifact contract

```sh
python3 image/desktop/build.py build --inputs exported-vm-inputs \
  --repository my-modules
```

The exported directory comes from the explicit consumer setup. Its source
metadata must select Ubuntu tag `Ubuntu-7.0.0-33.33`, commit
`d6779423febce846dfd3503b42cbf2cfabf2f7fe`, with the VM's Docker patches,
runtime configuration, headers, running BTF and shipped grpcfuse module for
a partial symbol-version cross-check. GCC 15.2.0, binutils 2.45.1 and pahole
1.30 must match. The build reproduces the baseline before adding only the
six module configuration settings. Their known, newly visible child options
must stay disabled; unrelated configuration changes are refused. It builds the core for version tables
and builds the requested modules externally with provider symbol tables.
It never installs a kernel or relaxes loader checks.

One input-specific core build is reused for three dependency-closed final
images. Tags have the form
`desktop-modules-<input-revision>-arm64-<set>-v1`. The revision is derived
from all exported kernel input fingerprints; the release string alone is
insufficient. Compatible rebuilds use the same tag. There is no discovery
channel or tag that automatically follows Desktop updates.

| Set | Files and dependency order |
| --- | --- |
| `dm-delay` | dm_delay |
| `krbd` | krb5, krb5enc, libceph, rbd |
| `cephfs` | krb5, krb5enc, libceph, ceph |

The krb5enc crypto template is explicit because ELF dependencies alone do not
describe crypto autoloading. Each image contains only its set. A separate
`source-v1` tag contains `/source.tar.gz`, the patched Linux source and build
configuration; distribute it alongside the corresponding module images.
Runtime package versions, Linux COPYING and LICENSES are carried under
`/usr/share/ceph-testcontainers`. Build inputs use case-sensitive Linux storage
and require several GiB and a multi-minute build. BuildKit caches are keyed by
input revision; remove only an owned cache when it is no longer useful.

The immutable `/opt/ctg-modules/manifest.json` uses schema 1. It names the
pilot, full runtime input fingerprint, source/toolchain/configuration/ABI/BTF
evidence and each module's path, checksum, vermagic, imports and dependencies.
It distinguishes rebuilt base BTF from the running BTF; external `.BTF.base`
is required. The grpcfuse import comparison is partial ABI evidence. The
kernel's actual module admission is still required. A manifest's integrity
check does not authenticate an arbitrary image: select a trusted reference.

## Quick requirement check and publication

```sh
python3 image/desktop/build.py check --image "$module_image"
python3 image/desktop/build.py publish --image "$module_image"
```

The quick check runs without capabilities, a network or a kernel state
volume. It validates the manifest, exact payload set, checksums, ELF names,
vermagic, import records, dependency order, BTF/base sections and loader tools.
Every build runs it. Explicit publication checks the selected local image ID,
refuses a changed tag, pushes, pulls and checks the same published image again.
Push the corresponding `source-v1` image with Docker as well. No publication
occurs during ordinary builds or CI. The quick requirement check is the
deployment gate; it does not insert modules or qualify Desktop kernel I/O.

## Loader interface and cleanup

The entrypoint supports `quick-check`, `check`,
`load --confirm-engine-kernel`, `status`, `verify-restart` and
`retire --confirm-engine-kernel`. Use the explicit consumer tool, which
serializes setup with a canonical engine reservation and the shared state
volume. Raw invocations must preserve that reservation and exclusive VM use.
The payload is read directly from the image, not copied to a writable volume.
Loading uses a privileged, host-PID, networkless helper with a read-only root
and temporary `/tmp`. Only `/state` is durable and writable.

`check` reads kernel inputs and loading prerequisites without insertion.
`load` rechecks inputs and reconciles the entire shared journal and all
requested residents before any insertion. An unknown later provider or an
unresolved intent in another set therefore prevents all new loads. It
records the boot/module baseline and flushes each
per-module intent before calling insmod. It preserves errors, partial provider
residency and interrupted intent. A matching successful same-boot record can
justify a resident provider's provenance; an unrelated resident name cannot.
No module already resident without such evidence is claimed or silently reused.

`status` returns the durable `journal` (baseline, per-module outcomes and
complete attempt history), `recorded_boot`, `current_boot` and
`current_baseline` alongside its residency/restart summary. The current
observations do not replace denied or interrupted-load evidence. The consumer
retains its engine reservation until every helper's exit is confirmed; an
unreachable daemon or uncertain creation retains the reservation for explicit
recovery rather than treating a local CLI timeout as helper termination.

The consumer cleans owned mappings, mounts, devices and fixtures before
restarting its disposable VM. On this kernel unloading is disabled, so
deleting helpers or state does not restore the kernel. Restart verification
requires a changed boot and absence of introduced modules; retirement preserves
the old record before enabling a fresh explicit setup. Update or VMM changes
require reinspection and qualification. No automatic download, replay,
host-policy change or functional support claim occurs in fixture `Run`.
