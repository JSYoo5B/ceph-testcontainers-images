# Checker

`bin/check-role` checks a role image and `bin/check-extension` checks an
extension image. They work on any local image, whoever built it. A pass means
that everything the library uses is in the image and loads. It does not mean
that Ceph works without defects in it; the functional tests, `bin/test-roles`
and `bin/test-extension`, show more of that on real containers.

| Question | Command |
| --- | --- |
| Can this image serve the role or the extension? | `bin/check-role`, `bin/check-extension` |
| Does this feature work with this image? | `bin/test-roles`, `bin/test-extension` |

The check decides whether an image is acceptable. The functional tests of a role
are extra evidence.

## Running a check

Build or pull the image first; the checks never do. The image keeps its name,
and nothing else on the engine changes.

```sh
docker pull quay.io/ceph/ceph:v20.2.6
bin/check-role all quay.io/ceph/ceph:v20.2.6
```

The check prints one line for each requirement and then the verdict. A failure
names what is missing and the role that needs it:

```text
PASS  path:rbd
FAIL  path:cryptsetup: command cryptsetup is missing, needed by client
...
FAILED: all my-company/ceph:dev: Requirements not met: all
```

`all` checks the five roles in one image. For an MGR image with modules that your
tests need, name each module:

```sh
bin/check-role mgr-modules ceph-testcontainers:official-20.2.6-mgr-modules --mgr-module dashboard --mgr-module telemetry
```

An extension image is checked the same way:

```sh
bin/check-extension netem ceph-testcontainers:extension-netem
```

`--platform` selects one platform of a local multi-platform image, and
`--output-dir` an empty directory for the report instead of a new one below
`artifacts/`.

## What a role check verifies

The check starts one container without network or volumes for the role and
removes it afterwards. It finds plugins, classes and modules through the image's
own configuration, not at fixed paths.

| Lines | Meaning of a pass |
| --- | --- |
| `path:*`, `shell` | The programs are on `PATH` and executable |
| `version:*` | The Ceph program starts, and all of them report the same release and commit |
| `writable:*`, `new-directory`, `tmp-*` | The library can create, copy, read and remove its files there |
| `hostname-ip`, `sleep-infinity` | The address lookup of the MON works, and an idle container stays alive |
| `python-*`, `control-*` | The Python bindings import, and Python can supervise a command |
| `keyring`, `keyring-read`, `monmap`, `map-tools-roundtrip`, `stretch-*`, `checkpoint-copy` | The tool made a keyring, a monmap or a CRUSH map and read it back, or copied a checkpoint |
| `mgr-module:*`, `mgr-module-load:*`, `mgr-module-run:*`, `mgr-module-assets:*` | The module is there, everything it imports is there, its own `can_run()` agrees, and it has its extra files |
| `object-class:*`, `class-load:*`, `plugins:*` | The OSD class is there and its symbols resolve; plugins of the group are there |
| `library-present:*`, `library-load:*`, `config:*` | The library is there and loads; the Ceph option exists |

The other lines cover single tools of one role, such as the encryption libraries
of `client`, the lease tools of the immutable object cache in `rbd-aux`, and the
help of `rbd device map`. [Requirements](IMAGE_REQUIREMENTS.md) says what each
tool is for.

A check does not open a store, start a daemon or contact a cluster. A module that
passes `mgr-module-run` can load in a MGR, but was not used in one.

An import that a module guards with an alternative needs only one branch that
loads, and one that only records a missing optional package needs none. Imports
for another Python version, for type checking and in test code are not required.

## What a functional test adds

`bin/test-roles` first checks its images and then runs one scenario on a real
cluster in a private network. Name an image for each role that the scenario
needs, or one image without a role, which is `all`:

```sh
bin/test-roles rbd essential=ceph-testcontainers:official-20.2.6-essential client=ceph-testcontainers:official-20.2.6-client
bin/test-roles rbd ceph-testcontainers:official-20.2.6-all
```

| Scenario | Roles | A pass shows |
| --- | --- | --- |
| `cluster-lifecycle` | `essential`, `client` | A cluster starts. An object survives an OSD restart and the addition and removal of an OSD, and the cluster ends with `HEALTH_OK`. |
| `rbd` | `essential`, `client` | A clone keeps the content of its snapshot while the parent changes, is flattened and is removed. |
| `rbd-encryption` | `essential`, `client` | LUKS1 and LUKS2 images can be written and read by a new client. After `cryptsetup` changes the passphrase, only the new one opens the image, with the same data. |
| `rbd-backup` | `essential`, `client` | A full and an incremental `export-diff` restore identical images in another cluster. |
| `rados-object-class` | `essential`, `client` | A call of the built-in `hello` class runs in the OSD and returns its result. |
| `rados-striper` | `essential`, `client` | A striped object is split, read back and removed completely, and an exclusive lock refuses a second owner. |
| `cephfs` | `essential`, `client`, `cephfs` | A file written in one session is read in another, renamed and removed. A subvolume of the MGR can be used. |
| `rgw-s3` | `essential`, `rgw` | Signed S3 requests work on a bucket and an object. Wrong and missing credentials are refused. |
| `rbd-snapshot-mirror` | `essential`, `client`, `rbd-aux` | Two rounds of changes reach the second cluster. |
| `cephfs-snapshot-mirror` | `essential`, `client`, `cephfs` | A directory snapshot reaches the second cluster. |
| `rgw-multisite` | `essential`, `rgw` | An object written in one zone can be read in the second zone. |

With a `mgr-modules` image beside the separate roles, every MGR runs from it:

```sh
bin/test-roles cephfs essential=ceph-testcontainers:official-20.2.6-essential client=ceph-testcontainers:official-20.2.6-client cephfs=ceph-testcontainers:official-20.2.6-cephfs mgr-modules=ceph-testcontainers:official-20.2.6-mgr-modules
```

The scenarios use userspace clients only and no privileged container. They do
not cover daemon failover, reverse replication, TLS, Swift, STS or the use of the
immutable object cache. All images of one run must have the same platform and
Ceph release, and the platform must be the engine's own.

The functional tests of an extension are listed in
[Building extensions](EXTENSIONS.md#functional-tests).

## Reading the result

The exit status is 0 for a pass, 1 for a failed check and 2 for invalid input.
The `Report:` line names a JSON file with every check, the image IDs, the
platform, the Ceph version and the cleanup. The logs are beside it. A result
holds only for that image, platform and scenario.

| Kind of failure | Meaning |
| --- | --- |
| `missing_file` | A program, library, module or class is not in the image |
| `loading_failure`, `load_failure` | It is there, but it or something that it needs does not load |
| `unsupported_feature`, `image_unsupported` | A program lacks a required option |
| `quick_failure` | Another requirement failed, such as a writable path |
| `permission_denied`, `kernel_unsupported` | The engine, not the image, lacks a permission or a kernel feature |
| `functional_failure`, `runtime_failure`, `capture_failure` | The operation or its result was wrong |
| `cleanup_failure` | A container or network of the test remained |
| `timeout`, `checker_failure` | The check did not finish. This says nothing about the image. |
| `not_run` | A test did not run, because the check before it failed |

Every container and network of a test is removed at the end, also after a
failure.
