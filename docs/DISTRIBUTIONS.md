# Building by distribution

A source image is a base OS with one Ceph release installed. `bin/build-source`
makes it from the Ceph packages of that distribution, and `bin/extract-roles`
copies the files of each role out of it into the role images. The official Ceph
image already is a source image, so it needs no build. The
[README](../README.md#commands) shows the commands in order.

## Source images

Each base has one Dockerfile in [distros](../distros), whose only input is the
Ceph version. It installs the current packages of the base, and the build fails
unless `ceph --version` reports the requested version.

| Base | Ceph packages from | Versions |
| --- | --- | --- |
| `debian-12` | download.ceph.com | Every release that has Debian 12 packages |
| `ubuntu-22.04` | download.ceph.com | Reef, Squid, and Tentacle 20.2.0 and 20.2.3 |
| `ubuntu-24.04` | download.ceph.com | The other Tentacle releases and Umbrella |
| `alpine-3.23`, `alpine-3.24` | Alpine's stable community repository | The one version of each Ceph series that the branch ships |

`bin/list-releases` prints the exact list. The [catalogue](CATALOGUE.md) gives
the reason for a missing architecture.

A few settings differ from the plain packages:

- Ubuntu on arm64 sets `TCMALLOC_STACKTRACE_METHOD=generic_fp`, because the
  default stack unwinder of tcmalloc crashes the daemons on some arm64 hosts. On
  amd64 the same setting causes a crash, so it is not set there.
- `alpine-3.24` with Squid sets `CEPH_ARGS=--mgr-subinterpreter-modules=*`, which
  gives each MGR module its own Python interpreter, as upstream Squid does.
- Alpine gives `cephfs-mirror` an 8 MiB thread stack in its ELF header, because
  the default of musl is too small for it.
  `/usr/share/ceph-testcontainers/modifications.json` records the change.

### Alpine versions

Alpine 3.23 has Ceph 19.2.3, and Alpine 3.24 has 18.2.7 and 19.2.4. Other
versions are missing because no stable Alpine branch ships them. The edge and
testing repositories are not used, because they replace a version in place and a
build could not be repeated.

`alpine-3.23` has no `rbd-aux` and no `all` role: the immutable object cache
needs `renameat2` in libc, and musl 1.2.5 does not have it.

## Extracting the roles

```sh
bin/extract-roles quay.io/ceph/ceph:v20.2.6
```

This makes `ceph-testcontainers:official-20.2.6-<role>` for the five roles,
`all` and `mgr-modules`; `--role` makes only one. `--output-name` changes the name before `-<role>`. The
source can also be any other image with Ceph installed from rpm, deb or apk
packages: the extraction reads the package format, the base and the Ceph version
from the image. [Your own Ceph](OWN_CEPH.md) becomes a source image too.

The extraction runs offline inside the source image:

1. It selects the packages of each role and everything that they depend on.
2. It leaves out the Ceph programs of other roles, manual pages and other
   documentation, and Python bytecode. License files stay.
3. It writes the files as layers that the roles share, builds the images and
   starts the programs of each one as a smoke test.

`mgr-modules` is extracted from an official image only. The other bases install
just the MGR modules that `essential` needs.

## Why `source` is not `all`

A source image holds everything that its packages install, together with the
package manager. `all` holds what the five roles need. It is smaller, its
content is defined by [the requirements](IMAGE_REQUIREMENTS.md), and it is made
of the same layers as the separate roles. For Ceph 20.2.6 on amd64, unpacked:

| Source | Source image | `all` | `essential` |
| --- | ---: | ---: | ---: |
| `quay.io/ceph/ceph:v20.2.6` | 2119 MB | 807 MB | 664 MB |
| `ubuntu-24.04` | 1083 MB | 800 MB | 644 MB |

A source image is only an input. It stays on your machine and is never
published.

## What a role image contains

- The files of its packages with their original owners and modes, including some
  that a role does not use: accounts, set-user-ID programs such as `su` and
  `mount`, and package logs and caches. The accounts have no usable password.
- No file capabilities and no SSH keys. `mgr-modules` has the SSH packages that
  the cephadm module needs, and starts no SSH service.
- `/usr/share/ceph-testcontainers/`: `image-manifest.json`,
  `runtime-packages.txt` with the installed packages and `source-packages.txt`.
- Its own package database, with exactly its own packages, so that a
  vulnerability scanner can read it: the RPM database at the path of the source,
  or `/var/lib/dpkg/status`. Alpine roles have none.

## Licenses and sources

Each image keeps the license files of its packages.
`/usr/share/ceph-testcontainers/SOURCES.txt` and `source-packages.txt` name the
source package of every installed package and where it is published. Ceph is
mostly under LGPL-2.1 or LGPL-3. Some sources lack Ceph's `COPYING` file; the
extraction then adds the text of exactly that Ceph version and records it in
`license-supplement.json`.

Whoever distributes an image must meet these licenses, which can include making
the source available.
