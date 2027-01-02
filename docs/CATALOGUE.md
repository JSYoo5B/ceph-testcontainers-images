<!-- Generated from catalog/releases.json and catalog/bases.json by "python3 -m catalog.document". Do not edit. -->
# Catalogue

Role images of 36 Ceph releases are published, from 17.2.0 to 21.2.2. The tables
below show the variants and architectures of each release; the sections after
them list the roles, the helpers and the known defects. 20.2.4 is the default
release of the commands in this repository.

An image is `ghcr.io/jsyoo5b/ceph-testcontainers-<role>:<variant>-<release>`,
for example `ghcr.io/jsyoo5b/ceph-testcontainers-essential:official-20.2.4`.
`docker.io/jsyoo5b` has the same repositories and tags.

## Releases

`official` is extracted from the official image. The `debian` and `ubuntu` tags do not
name the OS version that they are built on, so their columns do.

### Quincy

| Release | `official` |
| --- | --- |
| 17.2.0 | amd64, arm64 |
| 17.2.1 | amd64, arm64 |
| 17.2.2 | amd64, arm64 |
| 17.2.3 | amd64, arm64 |
| 17.2.4 | amd64, arm64 |
| 17.2.5 | amd64, arm64 |
| 17.2.6 | amd64, arm64 |
| 17.2.7 | amd64, arm64 |
| 17.2.8 | amd64, arm64 |

### Reef

| Release | `official` | `debian12` | `ubuntu22.04` | `alpine3.24` | `debian` | `ubuntu` |
| --- | --- | --- | --- | --- | --- | --- |
| 18.2.0 | amd64, arm64 | none | none | none | none | ubuntu-22.04: amd64, arm64 |
| 18.2.1 | amd64, arm64 | none | none | none | debian-12: amd64 | ubuntu-22.04: amd64, arm64 |
| 18.2.2 | amd64, arm64 | none | none | none | debian-12: amd64 | ubuntu-22.04: amd64, arm64 |
| 18.2.4 | amd64, arm64 | none | none | none | debian-12: amd64 | ubuntu-22.04: amd64, arm64 |
| 18.2.5 | amd64, arm64 | none | none | none | debian-12: amd64 | ubuntu-22.04: amd64, arm64 |
| 18.2.6 | amd64, arm64 | none | none | none | debian-12: amd64 | ubuntu-22.04: amd64, arm64 |
| 18.2.7 | amd64, arm64 | amd64 | amd64, arm64 | amd64, arm64 | debian-12: amd64 | ubuntu-22.04: amd64, arm64 |
| 18.2.8 | amd64, arm64 | none | none | none | debian-12: amd64 | ubuntu-22.04: amd64, arm64 |

### Squid

| Release | `official` | `debian12` | `ubuntu22.04` | `alpine3.23` | `alpine3.24` | `debian` | `ubuntu` |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 19.2.0 | amd64, arm64 | none | none | none | none | debian-12: amd64 | ubuntu-22.04: amd64, arm64 |
| 19.2.1 | amd64, arm64 | none | none | none | none | debian-12: amd64 | ubuntu-22.04: amd64, arm64 |
| 19.2.2 | amd64, arm64 | none | none | none | none | debian-12: amd64 | ubuntu-22.04: amd64, arm64 |
| 19.2.3 | amd64, arm64 | amd64 | amd64, arm64 | amd64, arm64 | none | debian-12: amd64 | ubuntu-22.04: amd64, arm64 |
| 19.2.4 | amd64, arm64 | amd64, arm64 | amd64, arm64 | none | amd64, arm64 | debian-12: amd64, arm64 | ubuntu-22.04: amd64, arm64 |
| 19.2.5 | amd64, arm64 | none | none | none | none | debian-12: amd64, arm64 | ubuntu-22.04: amd64, arm64 |
| 19.2.6 | amd64, arm64 | none | none | none | none | debian-12: amd64, arm64 | ubuntu-22.04: amd64 |
| 19.2.7 | amd64, arm64 | none | none | none | none | debian-12: amd64, arm64 | ubuntu-22.04: amd64, arm64 |
| 19.2.8 | amd64, arm64 | none | none | none | none | debian-12: amd64, arm64 | ubuntu-22.04: amd64, arm64 |

### Tentacle

| Release | `official` | `debian` | `ubuntu` |
| --- | --- | --- | --- |
| 20.2.0 | amd64, arm64 | debian-12: amd64, arm64 | ubuntu-22.04: amd64, arm64 |
| 20.2.1 | amd64, arm64 | debian-12: amd64, arm64 | ubuntu-24.04: amd64, arm64 |
| 20.2.2 | amd64, arm64 | debian-12: amd64, arm64 | ubuntu-24.04: amd64, arm64 |
| 20.2.3 | amd64, arm64 | debian-12: amd64, arm64 | ubuntu-22.04: amd64, arm64 |
| 20.2.4 | amd64, arm64 | debian-12: amd64, arm64 | ubuntu-24.04: amd64, arm64 |
| 20.2.5 | amd64, arm64 | debian-12: amd64, arm64 | ubuntu-24.04: amd64, arm64 |
| 20.2.6 | amd64, arm64 | debian-12: amd64, arm64 | ubuntu-24.04: amd64, arm64 |

### Umbrella

| Release | `official` | `debian` | `ubuntu` |
| --- | --- | --- | --- |
| 21.2.0 | amd64, arm64 | debian-12: amd64, arm64 | ubuntu-24.04: amd64, arm64 |
| 21.2.1 | amd64, arm64 | debian-12: amd64, arm64 | ubuntu-24.04: amd64, arm64 |
| 21.2.2 | amd64, arm64 | debian-12: amd64, arm64 | ubuntu-24.04: amd64, arm64 |

### Missing architectures and bases

| Base | Releases | Architectures | Reason |
| --- | --- | --- | --- |
| debian-12 | 18.2.0 | amd64, arm64 | Ceph's repository has no Debian packages of it. |
| debian-12 | 18.2.1, 18.2.2, 18.2.4, 18.2.5, 18.2.6, 18.2.7, 18.2.8, 19.2.0, 19.2.1, 19.2.2, 19.2.3 | arm64 | Ceph's repository has no arm64 packages of the daemons and clients. |
| ubuntu-22.04 | 19.2.6 | arm64 | The `libradosstriper1` package in Ceph's repository does not match its signed index, so APT refuses it. |

## Roles

| Variant | Releases | Roles |
| --- | --- | --- |
| `official` | every release | `essential`, `client`, `cephfs`, `rbd-aux`, `rgw`, `all`, `mgr-modules` |
| `debian12` | every release that has `debian12` images | `essential`, `client`, `cephfs`, `rbd-aux`, `rgw`, `all` |
| `ubuntu22.04` | every release that has `ubuntu22.04` images | `essential`, `client`, `cephfs`, `rbd-aux`, `rgw`, `all` |
| `alpine3.23` | every release that has `alpine3.23` images | `essential`, `client`, `cephfs`, `rgw` |
| `alpine3.24` | every release that has `alpine3.24` images | `essential`, `client`, `cephfs`, `rbd-aux`, `rgw`, `all` |
| `debian` | every release that has `debian` images | `essential`, `client`, `cephfs`, `rbd-aux`, `rgw`, `all` |
| `ubuntu` | every release that has `ubuntu` images | `essential`, `client`, `cephfs`, `rbd-aux`, `rgw`, `all` |

## Known defects and limits

| Releases | Defect or limit |
| --- | --- |
| 18.2.0, 18.2.1, 18.2.2, 18.2.4, 18.2.5, 18.2.6, 18.2.7 | The `rbd-snapshot-mirror` functional scenario fails. The cause is not known. |
| 19.2.6 | RGW multisite cannot start: the release's own RGW rejects the `realm pull` request that `radosgw-admin` signs, because `x-amz-content-sha256` is not among the signed headers. |
| all | The `influx` MGR module cannot run in the official image or in `mgr-modules`: the official image lacks the Python package `influxdb`. |
| 21.2.0, 21.2.1, 21.2.2 | The official amd64 image, and the `official` roles extracted from it, need an x86-64-v3 CPU. |

## Helpers

The releases on which the functional tests of a helper passed. The `blockio`, `insmoder`
and `fs` helpers do not depend on the Ceph release.

| Helper | Tested | Not tested | Cannot work |
| --- | --- | --- | --- |
| netem | 18.2.0, 18.2.1, 18.2.2, 18.2.4, 18.2.5, 18.2.6, 18.2.7, 18.2.8, 19.2.5, 19.2.7, 19.2.8, 20.2.4, 20.2.5, 20.2.6, 21.2.0, 21.2.1, 21.2.2 | 17.2.0, 17.2.1, 17.2.2, 17.2.3, 17.2.4, 17.2.5, 17.2.6, 17.2.7, 17.2.8, 19.2.0, 19.2.1, 19.2.2, 19.2.3, 19.2.4, 19.2.6, 20.2.0, 20.2.1, 20.2.2, 20.2.3 | none |
| capture | 18.2.0, 18.2.1, 18.2.2, 18.2.4, 18.2.5, 18.2.6, 18.2.7, 18.2.8, 19.2.5, 19.2.7, 19.2.8, 20.2.4, 20.2.5, 20.2.6, 21.2.0, 21.2.1, 21.2.2 | 17.2.0, 17.2.1, 17.2.2, 17.2.3, 17.2.4, 17.2.5, 17.2.6, 17.2.7, 17.2.8, 19.2.0, 19.2.1, 19.2.2, 19.2.3, 19.2.4, 19.2.6, 20.2.0, 20.2.1, 20.2.2, 20.2.3 | none |
| clock | 18.2.4, 18.2.5, 18.2.6, 18.2.7, 18.2.8, 19.2.5, 19.2.7, 19.2.8, 20.2.4, 20.2.5, 20.2.6, 21.2.0, 21.2.1, 21.2.2 | 17.2.0, 17.2.1, 17.2.2, 17.2.3, 17.2.4, 17.2.5, 17.2.6, 17.2.7, 17.2.8, 19.2.0, 19.2.1, 19.2.2, 19.2.3, 19.2.4, 19.2.6, 20.2.0, 20.2.1, 20.2.2, 20.2.3 | 18.2.0, 18.2.1, 18.2.2: The official and essential images lack GLIBC_2.34, which the interposer requires. |

## Not published

Use `bin/extract-roles` on the official image or on a source built with `bin/build-source` for a distribution base.

None.
