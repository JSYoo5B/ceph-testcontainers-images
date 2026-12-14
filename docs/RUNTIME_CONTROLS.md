# Runtime Contents and Controls

The images of this repository are integration-test fixtures. This document
records what their final filesystems contain beyond the runtime requirements,
how their packages can be scanned for known vulnerabilities, and which runtime
restrictions each operation supports. It is maintenance guidance for test
images, not a hardened-image certification: there is no hardened tag family,
no signing or attestation, and no vulnerability count that gates publication.
The upstream official image stays an unmodified compatibility reference.

## Image contents

### Role images

A role image holds the installed package closure of its role
([Roles](ROLES.md)), extracted with the ownership and modes of the source.
The extraction leaves out:

- Ceph executables that the role does not list, and files that only such an
  executable reads. ceph-common ships the SSH identity (a private key) and
  the known hosts that `ceph-post-file` uses to upload to an external
  service; no role keeps the command, so no role keeps its identity.
- Documentation, manual and info pages and Python bytecode, except license
  files.
- The source image's package database, which lists every package of the
  source. Each role image carries its own instead (see
  [Package databases](#package-databases)).

Every other file of a selected package stays, including files that a role
does not use. The following are part of the source packages and stay in the
role images on purpose:

| Content | Where | Why it stays |
| --- | --- | --- |
| Accounts in `/etc/passwd` and `/etc/group` | Every role | The source's accounts, including the `ceph` owner of the Ceph directories. Official roles keep the source's `/etc/shadow`, whose accounts have no usable password; Debian and Ubuntu roles carry no `/etc/shadow`. The official source's `cephadm` and Ubuntu's `ubuntu` account have a login shell and no password. No role adds an account. |
| Set-user-ID and set-group-ID executables (`su`, `passwd` and its relatives, `newgrp`, `gpasswd`, `chage`, `mount`, `umount`, `unix_chkpwd`, and `sudo` where the role's closure installs it) | Every role, as packaged | A role container runs as root ([common requirements](IMAGE_REQUIREMENTS.md#common-requirements)), so the bits raise nothing. The extraction keeps package modes as the source has them. A caller that runs a non-root process in a role image sets `no-new-privileges`, which the role images support (see [Runtime controls](#runtime-controls-by-operation)). |
| File capabilities | None | Layer archives do not carry extended attributes, and no role needs a capability on a file. |
| World-writable directories | `/tmp`, `/var/tmp`, and `/run/lock` on Debian and Ubuntu | All sticky (`1777`). The Ceph directories `/etc/ceph`, `/var/lib/ceph`, `/var/run/ceph` and `/var/log/ceph` are writable by root; the packaged Ceph directories keep their `ceph` owner. |
| Package-owned logs and caches (`/var/log/lastlog`, `wtmp`, `btmp`, `/var/cache/ldconfig/aux-cache`) | Official roles | Empty or account records of the source build; no credentials. |
| A sample private key in the Python test module `ceph/tests/test_service_spec.py` | Roles with Ceph's Python common package | Test data of the packaged module; it authenticates nothing. Other private-key markers are parser strings in libraries. |
| `ssh`, `sshd`, `ssh-keysign` (set-group-ID) and the empty `/var/lib/cephadm/.ssh` of the `cephadm` account | mgr-modules | The cephadm MGR module's packages, which the bundle reproduces from the official image. The image holds no SSH key and starts no SSH service. |
| `as` and `ld` (binutils) | Debian and Ubuntu essential, client, cephfs and all | Installed by the dependency closure of the Ceph packages. |

### Extension helpers

The Debian-based helpers (netem, capture, blockio, insmoder) are ordinary
Debian installations: the base's accounts, `apt` and `dpkg`, their complete
dpkg database, and the build's apt and dpkg logs and debconf caches, which
hold package records only. The build upgrades the pinned base's packages from
the distribution before it installs the helper's packages.

The capture helper runs as its non-root `tcpdump` user without
`no-new-privileges`, so its build clears every set-user-ID and set-group-ID
bit; `tcpdump`'s `cap_net_raw` file capability is its only raised privilege.
The other helpers run as root and keep the base's packaged modes. The clock
helper is a file source of four files with no executable command, account or
package database.

## Package databases

Each role image records exactly its own packages where its package manager
keeps them, and `image-manifest.json` names the path (`package_database`):

- RPM roles: the source's RPM database with every package outside the role's
  closure removed by record only (`rpm -e --justdb` without scripts or
  triggers) and rebuilt, at the source's database path (`/var/lib/rpm`).
- Debian and Ubuntu roles: `/var/lib/dpkg/status` with the stanzas of the
  role's installed packages.
- Experimental Alpine roles: no database.

The build refuses a database that differs from the role's package list.
`runtime-packages.txt` and `source-packages.txt` in
`/usr/share/ceph-testcontainers` list the same packages with their versions
and corresponding sources.

## Scanning for known vulnerabilities

A package scanner reads the package database above. Known limits:

- Trivy does not evaluate CentOS Stream packages, so it reports no OS package
  of the official variant. Grype matches them with the Red Hat data it applies
  to CentOS; a fixed version it names is a Red Hat package version, so whether
  the CentOS Stream package already carries that fix needs checking.
- Python distributions installed by RPM or deb packages are also reported by
  their Python package version. The distribution package can carry a backport
  that the Python version does not show, so such a match needs the
  distribution package's own advisory before it counts.
- Ceph's own executables are matched by package version; a scanner has no
  knowledge of which Ceph feature a fixture uses.

Fixes are applied where the image's source allows them:

- Official variant: every file is the pinned official image's. A fix arrives
  with a new catalogued Ceph release, never by changing the packages of an
  existing release, which stays a reproduction target.
- Debian and Ubuntu variants and the Debian-based helpers: the build upgrades
  the pinned base's packages from the distribution's repositories, and a
  rebuild under the same tag picks up later updates. Ceph packages stay at
  their pinned release version.

## Runtime controls by operation

Restrictions follow the operation, not the image. The same client role image
serves ordinary userspace commands and, when a caller selects it, a
privileged kernel-client preparation; the privileges of one never become the
default of the other.

| Operation | Image | User | Privileges | Filesystem |
| --- | --- | --- | --- | --- |
| Ceph daemons, bootstrap, userspace clients and command containers | Role images | root | Engine defaults; no device access | Writable root filesystem |
| Go kernel helper for RBD mapping, filesystem mounting and recovery | client or all | root | Privileged, host PID namespace, engine `/dev` and owner state bound into the helper | Writable root filesystem |
| Formatting a fresh ext4 volume (`mkfs.ext4`) | Caller-selected formatter | Formatter image’s default user | Read/write access to the owned device, no network or privileged mode | Writes the filesystem to the device |
| Application under test that consumes a prepared device or mount | The caller's image | The caller's | Only the handed-off device or mount; no Ceph tools, credentials or mount privilege | The caller's |
| netem | netem helper | root | `NET_ADMIN` alone in the target's network namespace | Writable |
| capture | capture helper | `tcpdump` | `NET_RAW` alone, no `no-new-privileges` | `/tmp` writable |
| blockio | blockio helper | root | Privileged, the engine's `/dev`, no network | Writable |
| insmoder | insmoder helper | root | Privileged, host PID namespace, no network | Read-only with a `/tmp` tmpfs |
| clock | clock helper | never runs | none: the caller copies its files out | not started |

For ordinary daemon and userspace containers:

- Non-root execution is not supported. Bootstrap writes configuration,
  keyrings and daemon data as root into paths owned by root or by the
  packaged `ceph` account; a `USER` setting alone cannot change that.
- A read-only root filesystem is not a default. A caller that uses one needs
  writable mounts for `/etc/ceph`, `/var/lib/ceph`, `/var/run/ceph` (or
  `/run/ceph`), `/var/log/ceph`, `/tmp` and every directory the module
  creates for copied files.
- `no-new-privileges` is compatible with the role images' contents: no role
  image has a file capability, and no fixture relies on a set-user-ID or
  set-group-ID file. The engine's default seccomp profile applies.
- Capabilities beyond the engine's defaults are never added for a daemon or
  a userspace client.

Kernel-client preparation and the extension helpers are explicit exceptions.
They exist to change kernel, device or network state, and confining them from
the engine host is not a goal. The kernel-client preparation container owns
the mapping or mount and its cleanup, and hands the result to a separate
container of the application under test. The daemons gain no privilege.
The [image requirements](IMAGE_REQUIREMENTS.md#kernel-client-userspace) cover userspace only.
The engine must already provide the appropriate kernel client (`rbd` or `ceph`) and filesystem support.
The helper mounts the filesystem after formatting. A snapshot clone uses the existing filesystem and needs no formatter.

Each extension helper's runtime and cleanup boundary is in
[Extension Images](EXTENSIONS.md).
