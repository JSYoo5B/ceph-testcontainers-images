# ceph-testcontainers-images

This repository defines the requirements for Ceph images used by Ceph testcontainers modules, and provides a checker that verifies whether a given image meets them. It also extracts lighter role images from the official image.

## Purpose

Ceph testcontainers modules use the pruned role runtime by default and select
the published role images by tag (see [Published images](#published-images)).
The upstream official image remains an unmodified compatibility reference.

The [release catalogue](image/releases.json) defines which releases can be built.
[Releases](docs/RELEASES.md) documents the pinned inputs, unavailable cohorts
and known release defects.

The official images on quay.io work for every feature, so role images are not
required. They exist because the official image is over 2 GB, and a test that
uses only part of Ceph pulls all of it into every container. Two needs can
call for a different image:

- Size: the official image ships components that tests never use, and every container pulls all of them.
- Custom builds: tests may need to run against a patched or internally built Ceph instead of the official release.

Extension images are different: a fault-injection feature that needs one
(see [Extension images](#extension-images)) cannot run without it.

With size in mind, the requirements are split by dependency: `essential`, `client`, `cephfs`, `rbd-aux` and `rgw`, so each container pulls only what it runs. An aggregate image of those five baseline roles (`all`) is also allowed, and it can still be much lighter than the official image as long as it meets the requirements. A passing `all` check establishes the five baseline roles only, not MGR modules beyond essential's baseline. The optional `mgr-modules` role replaces only the MGR process image when a test needs MGR modules beyond essential's baseline, such as the dashboard.

The requirements keep the components that tests depend on and leave out those that only operations need, such as the dashboard. How a custom image is built is up to its owner; this repository defines the requirements and checks images against them. For the size need alone, role images can be extracted directly from the official image.

Cluster setup always belongs to the testcontainers module, which supplies configuration, keyrings, bootstrap commands and entrypoints at run time. Images carry no setup logic, which is why the official image works unmodified.

## Layout

```text
docs/IMAGE_REQUIREMENTS.md   Runtime requirements by role
docs/TEST_SCENARIOS.md       Checker usage and test pass criteria
docs/ROLE_IMAGES.md          Role images extracted from the official image
docs/RELEASES.md             Catalogued releases, their inputs and publication
docs/EXTENSIONS.md           Opt-in extension images and their contracts
docs/RUNTIME_CONTROLS.md     Image contents, package scanning and runtime controls
image/check.py               Checker for any local image
image/check-runtime.sh       Quick check probe, run inside each image
image/extension_check.py     Checker for opt-in extension images
image/capture_experiment*.py Unwired capture file-size-limit experiment supervisor
image/extensions/            Extension images and their probes
image/publish.py             Publish CI-tested images and promote release tags
image/distribute.py          Copy promoted indexes to the role and helper repositories
image/releases.json          Catalogued releases and their pinned inputs
image/releases.py            Catalogue loader and release commands
image/ci.py                  Build and check one native release cohort
image/functional/            Functional scenarios used by the full check
image/roles/                 Role image extraction from the official image
image/debian/, image/ubuntu/  Role images from distribution packages
```

Unit tests live in `tests/` next to each tool. Reports and logs go to the ignored `artifacts/` directory.

## Role images

The [role requirements](docs/ROLES.md) define essential, client, cephfs,
rbd-aux, rgw and all. Essential contains MON/MGR/OSD and their daemon-local
modules/plugins. Client supplies ordinary CLI and Python bindings; optional
processes and RGW administration stay with their feature role. The optional
mgr-modules role carries the MGR with essential's baseline modules and every
MGR module of the official release; MON and OSD stay on essential.

Build with `make role-images VARIANT=official` (or debian, ubuntu, alpine).
`image/check.py` and `image/publish.py` use this contract directly.

## Checking an image

Requires Python 3.9 or later and a Docker engine with API 1.49 or later. The checker never builds or pulls images; prepare them locally first. What each role must provide is in [the role capability table](docs/ROLES.md#role-images).

| Level | Verifies |
| --- | --- |
| Quick (default) | Required executables, libraries and classes exist and load |
| Full (`--full`) | The quick check, then every functional scenario on real clusters, including multi-cluster replication |

```sh
python3 image/check.py --image all=my-company/ceph:dev
python3 image/check.py --image all=my-company/ceph:dev --full

python3 image/check.py \
  --image essential=my-company/ceph-essential:dev \
  --image client=my-company/ceph-client:dev \
  --image cephfs=my-company/ceph-cephfs:dev \
  --image rbd-aux=my-company/ceph-rbd-aux:dev \
  --image rgw=my-company/ceph-rgw:dev \
  --full
```

`make official-check` runs the quick and full check against the official image, which must always pass.

## Role images from the official image

```sh
make role-images        # extract, smoke test and quick check
make role-images-full   # extract, smoke test and full check
```

The output is `ceph-testcontainers:official-<release>-<role>` for the five roles, `all` and `mgr-modules`. See [Role Images](docs/ROLE_IMAGES.md).

## Images from distribution packages

[image/debian](image/debian/Dockerfile) (bookworm-slim) and [image/ubuntu](image/ubuntu/Dockerfile) provide source runtimes for the same five roles and aggregate by installing only the needed packages from Ceph's own Debian and Ubuntu repositories at download.ceph.com. They are built with `make debian-images` and `make ubuntu-images`, which take `CEPH_RELEASE` (default `20.2.4`), and tagged `<distribution>-<release>-<role>`. The arm64 Ubuntu images set `TCMALLOC_STACKTRACE_METHOD=generic_fp`, because Ceph's Noble daemons crash with SIGILL in the default tcmalloc stack unwinder on some ARM64 hosts; on amd64 the same setting makes them crash, so it is not set there. Like the extracted images, each one records its packages, licenses and source pointers under `/usr/share/ceph-testcontainers/`.

### Experimental Alpine stable Squid

`image/alpine/` builds the five roles from Alpine **3.24.2** and its stable
`v3.24/main` and `v3.24/community` repositories. The base digest and Ceph APK
version **19.2.4-r1** are pinned in its Dockerfile. No edge or testing repository
is used. This is a separate **19.2.4** experiment: it is not part of
the release catalogue or the publication workflow. `CEPH_RELEASE` selects a
catalogued release for the other variants.

```sh
make alpine-images PLATFORM=linux/amd64
python3 image/check.py --platform linux/amd64 --full \
  --image essential=ceph-testcontainers:alpine-19.2.4-essential \
  --image client=ceph-testcontainers:alpine-19.2.4-client \
  --image cephfs=ceph-testcontainers:alpine-19.2.4-cephfs \
  --image rbd-aux=ceph-testcontainers:alpine-19.2.4-rbd-aux \
  --image rgw=ceph-testcontainers:alpine-19.2.4-rgw \
  --image all=ceph-testcontainers:alpine-19.2.4-all
```

Use `PLATFORM=linux/arm64` to build on a native ARM64 Docker host. Build success
alone does not establish runtime compatibility; run the checker on that host.
The target supports the same opt-in `BUILD_CACHE_REF` and `BUILD_CACHE_WRITE`
settings as the distribution builds above.

The installed source runtime sets
`CEPH_ARGS=--mgr-subinterpreter-modules=*` to restore Squid's per-module Python
interpreters. Alpine's backported shared-interpreter default can otherwise
dispatch a CephFS mirroring command to the wrong MGR module.
The cephfs and all images retain an 8 MiB worker stack for `cephfs-mirror` through its ELF
`PT_GNU_STACK` header: its directory replay allocates more stack than musl's
default. Only the stack-size field changes; executable code and stack permission
flags are preserved. `modifications.json` records the original and modified
hashes and sizes alongside the source manifest.
The source runtime needs the parent `ceph19` package for the immutable object
cache and parent-cache plugin. The assembler then selects each role's package
closure and executable set. Installed package versions,
SPDX license expressions, source origins and aports commits are recorded under
`/usr/share/ceph-testcontainers/`, with Ceph's upstream `COPYING` notice under
`/usr/share/licenses/ceph/`.

## Extension images

Some module features need tools that the official image does not ship, such as `tc` for kernel packet delay. They are opt-in: the caller selects an extension image for that feature, and baseline features never need one. [Extension Images](docs/EXTENSIONS.md) defines each extension's contract and how to check an image against it.

```sh
make extension-images   # build the netem helper
make extension-check    # check it, including a delay inside an official-image container
```

Five helpers are published for `linux/amd64` and `linux/arm64`:

| Tag | Helper | Publication gate |
| --- | --- | --- |
| `ghcr.io/jsyoo5b/ceph-testcontainers-images:extension-netem-v1` | Kernel packet delay, loss, rate and packet faults with `tc` | Functional check |
| `ghcr.io/jsyoo5b/ceph-testcontainers-images:extension-capture-v1` | Packet capture with `tcpdump` | Functional check |
| `ghcr.io/jsyoo5b/ceph-testcontainers-images:extension-blockio-v1` | Device-mapper and loop-device user-space tools | Quick check |
| `ghcr.io/jsyoo5b/ceph-testcontainers-images:extension-clock-v1` | The libfaketime `default` interposer and its build manifest, copied into Ceph daemon containers for wall-clock offsets | Quick check, with the interposer loaded in each published release's official and essential images |
| `ghcr.io/jsyoo5b/ceph-testcontainers-images:extension-insmoder-v1` | Insertion and residency observation of operator-supplied kernel modules; no module payload | Quick check |

Each helper is checked and published apart from the others and from the release images below, and none blocks another. Helpers are published only from the default branch, by the repository owner ([CI and publication access](docs/CI_ACCESS.md)). The insmoder helper loads modules that the operator builds and supplies, and only a restart of the engine's VM removes them on a kernel without module unloading; see [the insmoder helper](docs/EXTENSIONS.md#insmoder-helper-contract-1). The clock helper is a file source with no executable: a module copies its interposer out and preloads it into a daemon; see [the clock helper](docs/EXTENSIONS.md#clock-helper-contract-1). The clock-probe helper (a compiler and two pinned libfaketime builds) is kept as the reproducible environment of the clock-fault research and is not published, because no module feature selects it; see [the clock-probe helper](docs/EXTENSIONS.md#clock-probe-helper-contract-1-retained-research-helper).

## Published images

Run `python3 image/releases.py list` for buildable releases and
`python3 image/releases.py published` for the releases that
[the catalogue](image/releases.json) marks published, with the roles each
variant has published. `python3 image/releases.py role <release> <variant> <role>`
prints the tag of one published role. A release outside the published set can
still have a tag in the registry. To check one tag, inspect its manifest, for
example
`docker buildx imagetools inspect ghcr.io/jsyoo5b/ceph-testcontainers-images:official-20.2.4-essential`.
Published tags use
`ghcr.io/jsyoo5b/ceph-testcontainers-images:<variant>-<release>-<role>`
for `linux/amd64` and `linux/arm64`, except the cohorts that
[the catalogue](docs/RELEASES.md#unavailable-cohorts) marks unavailable.
Roles are `essential`, `client`, `cephfs`, `rbd-aux`, `rgw` and the aggregate
`all`; the `official` variant also publishes `mgr-modules`. Select only the
roles required by the feature, as documented in
[Dependency roles](docs/ROLES.md).

Each promoted role index is also distributed, unchanged, to a repository of
its own role on GHCR and Docker Hub:
`ghcr.io/jsyoo5b/ceph-testcontainers-<role>:<variant>-<release>` and
`docker.io/jsyoo5b/ceph-testcontainers-<role>:<variant>-<release>`. Each
helper likewise appears as `ceph-testcontainers-<helper>:v<contract>` on both
registries. The canonical repository remains the publication source; see
[Distribution](docs/RELEASES.md#distribution). The
[redistribute workflow](.github/workflows/redistribute.yml) distributes one
release's passed promotion from an earlier run again, without rebuilding
([Redistribution](docs/RELEASES.md#redistribution)).

The [checker workflow](.github/workflows/test.yml) runs the host unit and
extension checks. It does not build a Ceph release matrix on every PR or push.
The repository owner can request additional image checks with a PR comment:

```text
/ci run image-quick
/ci run image-full on 19.2.5
/ci run image-full on all
```

Quick selects official/amd64 of the default release. Full selects every
available variant/architecture cohort of the requested releases and also runs
the functional scenarios, whose outcome is recorded in the uploaded
`functional-summary.json` (and a warning annotation) rather than failing the
job. Only the
repository owner may run a command, or retry its run, on an open
same-repository PR. The head SHA is frozen before checkout; native jobs have a
read-only token and cannot publish. Results appear as a commit status with the
run link. Who may run each workflow, and how a contributor's pull request is
checked, is in [CI and publication access](docs/CI_ACCESS.md).

The manual [images workflow](.github/workflows/images.yml), which only the
repository owner runs and which publishes only from the default branch, takes `release`,
exactly one catalogued patch version (`all`, lists and an empty value are
refused before any build), and builds every available cohort of it. The image requirement (quick) check of every role on
the cohort's platform gates publication. The functional scenarios
(split/aggregate topologies and RGW multisite without a client image) also run
for every cohort, but only as auxiliary evidence: their outcome is recorded in
`functional-summary.json`, in the staged candidate and in the promotion
receipt, and a failing or incomplete functional result does not block staging
or promotion. A published version later found broken is rebuilt and replaced.
A release is promoted only when all of its available native cohorts pass the
requirement check. Publication and registry health remain separate from downstream
consumer validation.

The extension checks select the published role images by tag, and the weekly
[published image health workflow](.github/workflows/published-health.yml)
checks that every published role tag and every helper tag still resolves and
lists its expected platforms, and that every distributed tag is public and
names the same index as its canonical tag. A compatible republication under the same tag
needs no change in this repository for either to cover it.

### Selecting images by tag

Published tags are the supported way to select an image from this repository.
This repository does not recommend selecting its images by digest, and it
does not publish or maintain a list of digests for that purpose.

The reason is maintenance. When use reveals something an image misses (a
command, library, module or plugin that a consumer needs and the role or
helper lacks, or a packaging defect), the fix is a rebuild that is published
again under the same tag. A consumer that selects the tag receives the fix with
no change on its side; a consumer that pinned a digest keeps the image without
it. A consumer may still pin a digest on its own responsibility, for example to
replay a past run, but such a pin is outside this replacement model and does
not receive the fix.

What a republication under an existing tag may change:

- It may rebuild the same pinned inputs with updated distribution packages,
  correct packaging and add capabilities. Each republication passes the same
  requirement check as the first publication.
- It never removes a command, daemon, library, module, plugin or other
  requirement that [the role contract](docs/ROLES.md), the
  [common requirements](docs/IMAGE_REQUIREMENTS.md#common-requirements) or
  [an extension contract](docs/EXTENSIONS.md) lists for that tag. A capability
  that has to leave a role or a helper is published under a new tag, and the
  old tag keeps what it had. For a helper, the new tag is the next contract
  version.

The pinned build inputs in [the catalogue](image/releases.json) and the
Dockerfiles (the official source image, its native children and the
distribution base images) make a build reproducible. They are not a way for
consumers to select an image. Digests that one publishing run computes (the
candidate it checks at promotion, the index it checks against the tested
platforms and the platform images its recheck pulls) are evidence of that run
and stay in its artifacts; no later run reads them.

| Variant | Source |
| --- | --- |
| `official` | Runtime extracted from the pinned official image |
| `debian` | Debian bookworm-slim with pinned Ceph packages |
| `ubuntu` | Ubuntu noble or jammy, per release, with pinned Ceph packages |

The Alpine 19.2.4 experiment remains separate from the release catalogue and
its publication matrix. See [Alpine](#experimental-alpine-stable-squid).

## Development

[CONTRIBUTING.md](CONTRIBUTING.md) lists the issue forms and what a pull request reports; [CI and publication access](docs/CI_ACCESS.md) says who may run each workflow.

`make check` runs the host unit tests of the checkers, the publisher, the functional harness and the role extraction. The release jobs depend only on `make base-check`; the extension jobs run `make extension-test`, so that neither blocks the other. [The manual images workflow](.github/workflows/images.yml) checks official-derived, Debian and Ubuntu dependency roles on native AMD64 and ARM64. The requirement check gates publication; the functional scenarios, which cover split roles and `all` independently, are recorded as auxiliary evidence.

### Changing a role or helper contract

A change to [the role contract](docs/ROLES.md), the
[common requirements](docs/IMAGE_REQUIREMENTS.md#common-requirements) or a
helper's [extension contract](docs/EXTENSIONS.md) may add a requirement to an
existing tag. A change that removes a listed requirement needs a new tag: a new
role name for a role, the next contract version for a helper. A review refuses
a removal under the same tag (see [Selecting images by tag](#selecting-images-by-tag)).

## License

The code and documents in this repository are licensed under the [MIT License](LICENSE).

The checkers and the functional scenarios run Ceph only inside containers and include no Ceph code. The extension helpers contain no Ceph component; their packages keep their licenses as described in [Extension Images](docs/EXTENSIONS.md). Role images built with this repository are different: they contain Ceph and distribution packages, each under its own license (Ceph is mostly LGPL-2.1 or LGPL-3, see its [COPYING](https://github.com/ceph/ceph/blob/v20.2.4/COPYING)). Images built by `image/roles/`, `image/debian/` and `image/ubuntu/` keep their license files and carry `/usr/share/ceph-testcontainers/SOURCES.txt` with `source-packages.txt`, which name the source package of every installed package and where it is published. Whoever distributes such images must meet those licenses, including making the corresponding source available where required.
