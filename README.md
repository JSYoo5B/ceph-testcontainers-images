# ceph-testcontainers-images

Callers supply the image to the Go module. The role images are optional,
smaller replacements for the official Ceph image.
This repository defines their runtime requirements, builds the images and
provides a checker for custom Ceph builds.

- **Use a published image.** [Choose a tag](#selecting-images-by-tag) for your release and role. `ghcr.io/jsyoo5b/ceph-testcontainers-images` is [deprecated and will be deleted](#deprecated-combined-package).
- **Check a custom image.** Build or pull it locally first, then [run the checker](#checking-an-image).
- **Build a smaller image.** [Extract roles from the official image](#role-images-from-the-official-image) or [start from distribution packages](#images-from-distribution-packages).
- **Maintain a publication.** [Review contract changes](#changing-a-role-or-helper-contract) before the repository owner [publishes a release](docs/RELEASES.md#building-checking-and-publishing).

## Purpose

Choose the images your test needs:

- The [baseline roles](docs/ROLES.md#role-images) let you pull only the components you use.
  One `all` image can also supply all five roles.
- The [upstream official image](docs/IMAGE_REQUIREMENTS.md#purpose) on quay.io supports every baseline feature unmodified.
  Use it as a compatibility reference or when download size is unimportant.
- For additional MGR modules such as the dashboard, select [`mgr-modules`](docs/ROLES.md#the-mgr-modules-role) for the MGR process.
  Passing the `all` check establishes only the baseline.
- Add [an extension helper](#extension-images) when a feature needs tools outside Ceph, such as `tc` for packet delay.

Custom builds can use patched or internal versions of Ceph.
The checker tests the resulting image against the same requirements regardless of how it was built.

Cluster setup always belongs to the testcontainers module, which supplies configuration, keyrings, bootstrap commands and entrypoints at run time. Images carry no setup logic, which is why the official image works unmodified.

## Layout

| Directory | Contents |
| --- | --- |
| [bin/](bin/README.md) | The commands, one purpose each |
| [catalog/](catalog/README.md) | The Ceph releases and their pinned inputs |
| [distros/](distros/README.md) | Source images: a base OS version with Ceph installed |
| [roles/](roles/README.md) | The role contract and the extraction of role images from a source image |
| [extensions/](extensions/README.md) | Extension helper images |
| [check/](check/README.md) | Checks and functional tests of local images |
| [ci/](ci/README.md) | CI selection and publication |
| [docs/](docs/README.md) | Requirements, contracts and maintenance |

Unit tests live in the `tests/` directory of each area. Reports and logs go to the ignored `artifacts/` directory.

## Role images

The [role requirements](docs/ROLES.md) define essential, client, cephfs,
rbd-aux, rgw and all. Essential contains MON/MGR/OSD and their daemon-local
modules/plugins. Client supplies ordinary CLI and Python bindings; optional
processes and RGW administration stay with their feature role. The optional
mgr-modules role carries the MGR with essential's baseline modules and every
MGR module of the official release; MON and OSD stay on essential.

`bin/extract-roles` builds them, and `bin/check-role` checks an image against
the same [contract](roles/contract.py).

## Checking an image

Use Python 3.9 or later, the Docker CLI and an engine with API 1.49 or later.
Prepare the image locally first. The checker never builds or pulls it.
See the [role capability table](docs/ROLES.md#role-images) for what each role must provide.

For [role image publication](docs/RELEASES.md#building-checking-and-publishing), the quick check is required on each target platform.
Functional scenarios provide additional evidence and do not block publication.

| Level | Verifies |
| --- | --- |
| [Requirement check](docs/TEST_SCENARIOS.md#quick-checks) (`bin/check-role`) | Required executables, libraries and classes exist and load |
| [Functional scenario](docs/TEST_SCENARIOS.md#functional-scenarios) (`bin/test-roles`) | The requirement check, then one scenario on real clusters, including multi-cluster replication |

```sh
bin/check-role all my-company/ceph:dev
bin/check-role essential my-company/ceph-essential:dev

bin/test-roles rbd my-company/ceph:dev
bin/test-roles rbd essential=my-company/ceph-essential:dev client=my-company/ceph-client:dev
```

## Role images from the official image

```sh
bin/extract-roles quay.io/ceph/ceph:v20.2.4
```

The output is `ceph-testcontainers:official-<release>-<role>` for the five roles, `all` and `mgr-modules`. The extraction ends with a smoke test of each image; `bin/check-role` checks its requirements. See [Role Images](docs/ROLE_IMAGES.md).

## Images from distribution packages

A distribution [source image](distros/README.md) is a base OS version with one Ceph release installed, from which the same five roles and the aggregate are extracted. Debian and Ubuntu take Ceph from its own repositories at download.ceph.com, Alpine from its stable community repository. Each base has one short Dockerfile whose only input is the Ceph version. `bin/list-releases` shows the bases of each release.

```sh
bin/build-source ubuntu-24.04 20.2.6
bin/extract-roles ceph-source:ubuntu24.04-20.2.6
```

The role images are named `ceph-testcontainers:<base>-<release>-<role>`, here `ubuntu24.04-20.2.6-essential`; `--output-name` changes that. The arm64 Ubuntu images set `TCMALLOC_STACKTRACE_METHOD=generic_fp`, because Ceph's Noble daemons crash with SIGILL in the default tcmalloc stack unwinder on some ARM64 hosts; on amd64 the same setting makes them crash, so it is not set there. Like the extracted images, each one records its packages, licenses and source pointers under `/usr/share/ceph-testcontainers/`.

### Alpine

`alpine-3.23` has Ceph 19.2.3, and `alpine-3.24` has 18.2.7 and 19.2.4. These are the versions that Alpine's stable branches ship, each on the newest branch that has it. Other Reef and Squid patches, Tentacle and Umbrella are in no stable branch. The edge and testing repositories are not used, because they replace versions in place.

- Alpine 3.24's Squid loads every MGR module into one Python interpreter by default, and a CephFS mirroring command can then reach the wrong module. Its images set `CEPH_ARGS=--mgr-subinterpreter-modules=*`, which restores Squid's interpreter for each module.
- The directory replay of `cephfs-mirror` needs more stack than musl gives a thread. The build sets an 8 MiB stack in the ELF `PT_GNU_STACK` header of that executable and changes nothing else in it. `modifications.json` records the original and modified hashes and sizes.
- `alpine-3.23` has no `rbd-aux` and no `all` role. The lease of the immutable object cache needs `renameat2` in libc, which Alpine 3.23's musl 1.2.5 does not have.
- Role images carry no package database. Their package versions, SPDX license expressions, source origins and aports commits are recorded under `/usr/share/ceph-testcontainers/`.

## Extension images

Some module features need tools that the official image does not ship, such as `tc` for kernel packet delay. They are opt-in: the caller selects an extension image for that feature, and baseline features never need one. [Extension Images](docs/EXTENSIONS.md) defines each extension's contract and how to check an image against it.

```sh
bin/build-extension netem
bin/check-extension netem ceph-testcontainers:extension-netem
bin/test-extension netem delay ceph-testcontainers:extension-netem   # a delay inside a container of the official image
```

Five helpers are published for `linux/amd64` and `linux/arm64`, here with their GHCR names. `docker.io/jsyoo5b` has the same repositories and tags:

| Tag | Helper | Publication gate |
| --- | --- | --- |
| `ghcr.io/jsyoo5b/ceph-testcontainers-netem:v1` | Kernel packet delay, loss, rate and packet faults with `tc` | Functional check |
| `ghcr.io/jsyoo5b/ceph-testcontainers-capture:v1` | Packet capture with `tcpdump` | Functional check |
| `ghcr.io/jsyoo5b/ceph-testcontainers-blockio:v1` | Device-mapper and loop-device user-space tools | Quick check |
| `ghcr.io/jsyoo5b/ceph-testcontainers-clock:v1` | The libfaketime `default` interposer and its build manifest, copied into Ceph daemon containers for wall-clock offsets | Quick check, with the interposer loaded in the official and essential images of [clock-compatible releases](docs/EXTENSIONS.md#clock-helper-contract-1) |
| `ghcr.io/jsyoo5b/ceph-testcontainers-insmoder:v1` | Insertion and residency observation of operator-supplied kernel modules; no module payload | Quick check |

Each helper has its own publication chain. Netem and clock depend on published essential tags as well as official images. Capture uses official targets. Blockio and insmoder need no target. Helpers are published only from the default branch, by the repository owner ([CI and publication access](docs/CI_ACCESS.md)). The insmoder helper loads modules that the operator builds and supplies, and only a restart of the engine's VM removes them on a kernel without module unloading; see [the insmoder helper](docs/EXTENSIONS.md#insmoder-helper-contract-1). The clock helper is a file source with no executable: a module copies its interposer out and preloads it into a daemon; see [the clock helper](docs/EXTENSIONS.md#clock-helper-contract-1).

## Published images

### Selecting images by tag

`bin/list-releases` marks the published releases. Each role has its own
repository, and a tag names the variant and the release:
`ceph-testcontainers-essential:official-20.2.4` is the reduced `essential`
role extracted from the official image.

| Variant | Source |
| --- | --- |
| `official` | Runtime extracted from the pinned official image |
| `debian12` | Debian 12 (bookworm) with Ceph's own packages |
| `ubuntu22.04`, `ubuntu24.04` | Ubuntu 22.04 (jammy) or 24.04 (noble) with Ceph's own packages |
| `alpine3.23`, `alpine3.24` | Alpine with its community repository's Ceph packages |
| `debian`, `ubuntu` | The tags of the published Debian 12 and Ubuntu images, which do not name the OS version. They stay available and receive no new builds. |

See the [catalogue](catalog/README.md) for what can be built and what is
published, and [Releases](docs/RELEASES.md) for unavailable cohorts and known
defects.
A release outside the published set can still have a tag in the registry.
To check one tag, inspect its manifest with
`docker buildx imagetools inspect ghcr.io/jsyoo5b/ceph-testcontainers-essential:official-20.2.4`.

Published images are
`ghcr.io/jsyoo5b/ceph-testcontainers-<role>:<variant>-<release>` and
`docker.io/jsyoo5b/ceph-testcontainers-<role>:<variant>-<release>`, with the
same index digest on both registries. They list `linux/amd64` and
`linux/arm64`, except the cohorts that are [unavailable](docs/RELEASES.md#unavailable-cohorts).
Roles are `essential`, `client`, `cephfs`, `rbd-aux`, `rgw` and the aggregate
`all`; the `official` variant also publishes `mgr-modules`, and
`alpine3.23` has no `rbd-aux` and no `all`. Select only the
roles required by the feature, as documented in
[Dependency roles](docs/ROLES.md).

### Deprecated combined package

`ghcr.io/jsyoo5b/ceph-testcontainers-images` is deprecated and will be deleted.
It is frozen: it receives no new release, and its existing tags receive no
update or correction. Use the replacement, which exists under `ghcr.io/jsyoo5b`
and `docker.io/jsyoo5b`:

| Tag of the combined package | Replacement |
| --- | --- |
| `<variant>-<release>-<role>` | `ceph-testcontainers-<role>:<variant>-<release>` |
| `extension-<helper>-v<contract>` | `ceph-testcontainers-<helper>:v<contract>` |
| Either of these with `-linux-<architecture>` | The same replacement with `--platform linux/<architecture>` |
| `<variant>-<release>-control`, `<variant>-<release>-osd` | `ceph-testcontainers-essential:<variant>-<release>` |
| `<variant>-<release>-mds` | `ceph-testcontainers-cephfs:<variant>-<release>` |
| `ci-*` and `buildcache-*` | None. They were never meant for use. |

### Tag updates

Select published images by tag. This repository does not maintain a list of digests for consumers.
When a role or helper lacks a required component or has a packaging defect,
the maintainer publishes a corrected build under the same tag. A consumer that selects the tag receives the fix with
no change on its side; a consumer that pinned a digest keeps the image without
it. A consumer may still pin a digest on its own responsibility, for example to
replay a past run, but such a pin is outside this replacement model and does
not receive the fix.

What a republication under an existing tag may change:

- It may rebuild the same Ceph release with updated distribution packages,
  correct packaging and add capabilities. Each republication passes the same
  requirement check as the first publication.
- It never removes a command, daemon, library, module, plugin or other
  requirement that [the role contract](docs/ROLES.md), the
  [common requirements](docs/IMAGE_REQUIREMENTS.md#common-requirements) or
  [an extension contract](docs/EXTENSIONS.md) lists for that tag. A capability
  that has to leave a role or a helper is published under a new tag, and the
  old tag keeps what it had. For a helper, the new tag is the next contract
  version.

[The catalogue](catalog/releases.json) pins the official source images and
their native children, and the Dockerfiles pin the distribution base images. They are not a way for
consumers to select an image. Digests that one publishing run computes (the
platform images it checked and the indexes it published) are evidence of that run
and stay in its artifacts; no later run reads them.

## Publication workflows

Checks run in small steps, each its own job: host unit tests, helper builds,
helper functional tests, role builds and role scenarios. A pull request runs
the unit tests and builds that its changed paths need and no functional test.
The repository owner requests any other step with a comment, for example:

```text
/ci run netem packet-faults on 18.2.0
/ci run scenario rbd-snapshot-mirror debian-12 on 18.2.8 amd64
/ci list
```

[CI and publication access](docs/CI_ACCESS.md) lists the steps, what starts
them, every command and who may run each workflow.

Two manual workflows publish, and only the repository owner runs them, from
the default branch:

- [Publish roles](.github/workflows/publish-roles.yml) takes exactly one
  release. The image requirement check of every role on each platform gates
  the official image and each distribution base, which is published on its own
  ([Building, checking and publishing](docs/RELEASES.md#building-checking-and-publishing)).
- [Publish helper](.github/workflows/publish-helper.yml) takes exactly one
  helper. Its requirement check and its complete functional test gate it
  ([Published helpers](docs/EXTENSIONS.md#published-helpers)).

A published version later found broken is rebuilt and replaced. Publication and
registry health remain separate from downstream consumer validation. An upload
that failed on one registry is repeated from the same images, without
rebuilding ([Repeating a failed upload](docs/RELEASES.md#repeating-a-failed-upload)).

The extension checks select the published role images by tag, and the weekly
[published image health workflow](.github/workflows/published-health.yml)
checks that every published role tag and every helper tag is public on GHCR and
Docker Hub, lists its expected platforms and names the same index on both. A compatible republication under the same tag
needs no change in this repository for either to cover it.

## Development

[CONTRIBUTING.md](CONTRIBUTING.md) lists the issue forms and what a pull request reports; [CI and publication access](docs/CI_ACCESS.md) says who may run each workflow.

`python3 -m unittest discover` runs every host unit test ([Tests](CONTRIBUTING.md#tests)). None needs Docker.

### Changing a role or helper contract

A change to [the role contract](docs/ROLES.md), the
[common requirements](docs/IMAGE_REQUIREMENTS.md#common-requirements) or a
helper's [extension contract](docs/EXTENSIONS.md) may add a requirement to an
existing tag. A change that removes a listed requirement needs a new tag: a new
role name for a role, the next contract version for a helper. A review refuses
a removal under the same tag (see [Selecting images by tag](#selecting-images-by-tag)).

## License

The code and documents in this repository are licensed under the [MIT License](LICENSE).

The checkers and the functional scenarios run Ceph only inside containers and include no Ceph code. The extension helpers contain no Ceph component; their packages keep their licenses as described in [Extension Images](docs/EXTENSIONS.md). Role images built with this repository are different: they contain Ceph and distribution packages, each under its own license (Ceph is mostly LGPL-2.1 or LGPL-3, see its [COPYING](https://github.com/ceph/ceph/blob/v20.2.4/COPYING)). The role images and the source images of `distros/` keep their license files and carry `/usr/share/ceph-testcontainers/SOURCES.txt` with `source-packages.txt`, which name the source package of every installed package and where it is published. Whoever distributes such images must meet those licenses, including making the corresponding source available where required.
