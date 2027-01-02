# Why these images exist

The official Ceph image is large, and it lacks tools that fault tests need. The
role images make it smaller, and the extensions add the tools. For anything
else, the official image is enough.

## The official image, smaller

The official image holds everything that an operator needs. A test pulls all of
it, also when it only starts a MON and an OSD. The role images leave out what
tests do not use, such as ceph-volume, NFS Ganesha, the iSCSI gateway, compilers
and manual pages, and split the rest by role. The dashboard, cephadm and disk
prediction modules of the MGR are only in `mgr-modules`.

Download size of Ceph 20.2.4, compressed:

| Image | amd64 | arm64 |
| --- | ---: | ---: |
| `quay.io/ceph/ceph:v20.2.4` | 518 MiB | 488 MiB |
| `essential` | 171 MiB | 162 MiB |
| `client` | 131 MiB | 123 MiB |
| `cephfs` | 141 MiB | 133 MiB |
| `rbd-aux` | 134 MiB | 127 MiB |
| `rgw` | 146 MiB | 137 MiB |
| `all` | 208 MiB | 195 MiB |
| `mgr-modules` | 278 MiB | 263 MiB |

The roles of one release share most of their layers, so a second role adds
little:

| Roles pulled together | amd64 | arm64 |
| --- | ---: | ---: |
| `essential`, `client` | 176 MiB | 166 MiB |
| `essential`, `client`, `cephfs` | 192 MiB | 181 MiB |
| `essential`, `rgw` | 192 MiB | 180 MiB |

A smaller image saves download time and disk space. It does not make a daemon
start faster or use less memory.

## When the official image is enough

Every feature that needs no extension works with the unmodified official image,
so use it when the download size does not matter, or when a result must hold for
exactly what the Ceph project ships. It is also the reference: when a test fails
on a role image and passes on the official image of the same release, the role
image has a defect.

## Other distributions

Ceph runs on other systems than that of the official image, with other library
and Python versions. The Debian, Ubuntu and Alpine roles let a test run on such
a base at once. They are not a replacement for the official roles.

## Why extensions need their own images

A test cannot install a missing tool at run time without network access and a
changed image. The features behind the extensions therefore need the images
published here, or an image of yours with the same contract:

| Extension | What the official image lacks |
| --- | --- |
| `netem` | `tc` and `ip` |
| `capture` | `tcpdump`, and a user that may capture without being root |
| `clock` | The libfaketime library that shifts a daemon's clock |
| `insmoder` | The `insmoder` program, which inserts kernel modules in order and records what stays loaded |
| `fs` | The `fs-format` program, which injects formatter failures, and a guarantee that the ext4, XFS and Btrfs tools are present |
| `blockio` | Nothing at present: it also has `dmsetup`, `losetup` and `blockdev`. The helper is much smaller, and does not depend on what a Ceph release happens to install. |

An extension is a separate small image, not an addition to the role images:

- The privilege stays with the helper. The Ceph container that it acts on needs
  no `NET_ADMIN` or other capability.
- The Ceph container keeps its own image, so the official image and your own
  builds can be targets too.
- One helper serves every Ceph release. Tools in the role images would need
  another tag for every role, variant and release.
