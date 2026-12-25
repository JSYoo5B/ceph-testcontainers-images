# Releases

[The catalogue](../catalog/README.md) lists the releases, the bases each one can
be built on, and the roles that are published.
Being catalogued, being marked published and having a pullable registry tag
are separate facts: `bin/list-releases` shows the first two, and only the
registry manifest the third. A publication writes each role image to the
repository of its role, under the same tag on both registries:

```text
ghcr.io/jsyoo5b/ceph-testcontainers-<role>:<variant>-<release>
docker.io/jsyoo5b/ceph-testcontainers-<role>:<variant>-<release>
```

Variants are `official` and the distribution bases, written in a tag without
the dash: `debian12`, `ubuntu22.04`, `ubuntu24.04`, `alpine3.23` and
`alpine3.24`. The `debian` and `ubuntu` tags do not name the OS version; they
stay available and checked, and receive no new builds. Roles are `essential`,
`client`, `cephfs`, `rbd-aux`, `rgw` and `all`, and the `official` variant
also publishes the optional `mgr-modules` role
([Roles](ROLES.md#the-mgr-modules-role)). A published release that turns
out to be broken is rebuilt and its tags are replaced by a later publication.
The result of each publication records the index each tag named before.
Consumers select these images by tag; see
[Selecting images by tag](../README.md#selecting-images-by-tag) for what a
republication under an existing tag may and may not change.

## Catalogue

The catalogue holds 27 releases:

- Reef: 18.2.0, 18.2.1, 18.2.2, 18.2.4, 18.2.5, 18.2.6, 18.2.7 and
  18.2.8. An early build circulated as 18.2.3. The official release was
  retagged as 18.2.4, so there is no stable 18.2.3 input or tag.
- Squid: 19.2.0 through 19.2.8.
- Tentacle: 20.2.0 through 20.2.6. 20.2.4 is the default.
- Umbrella: 21.2.0 through 21.2.2.

[releases.json](../catalog/releases.json) pins the official `quay.io/ceph/ceph`
index of every release by digest, with the digest of each native child
(`amd64`, `arm64`). For a published release it also lists, under `published`,
the roles each variant has published. It records no digest of a published
image.

[bases.json](../catalog/bases.json) lists the Ceph versions of each
distribution base and the architectures that have packages for them. It is the
only file to change when a base receives another Ceph version.

`bin/list-releases` prints every catalogued release, default first, with the
bases it can be built on, and marks the published ones.

## Distribution bases

Each base OS version has [one Dockerfile](../distros/README.md) that takes the
Ceph version as its only input. It installs the current packages of the base's
repositories, and the build fails unless `ceph --version` reports the requested
version.

- Debian and Ubuntu: a download.ceph.com repository holds exactly one Ceph
  version, `debian-<version>`, in one suite for each OS version. APT verifies
  it with Ceph's release key, which the Dockerfile pins by checksum.
- Alpine: a stable branch holds one version of each Ceph major release. When
  the branch moves to another patch version, the build of the listed one
  fails, and `bases.json` has to follow.

Debian 12 covers every release that has packages for it. Ubuntu 22.04 covers
Reef, Squid and Tentacle 20.2.0 and 20.2.3, which have no Ubuntu 24.04
repository. Ubuntu 24.04 covers the other Tentacle releases and Umbrella.

Some MGR modules import Python packages that their own packages do not
declare: `volumes` of Reef and Squid needs `python3-distutils`, and
`mgr_util.py` of Reef 18.2.0 through 18.2.2 needs `python3-bcrypt`. The
Debian 12 and Ubuntu 22.04 sources install both for every release, and
extraction keeps them in essential and `all`.

Umbrella moved manager modules out of `ceph-mgr-modules-core`. Of the four
modules that essential requires, `volumes` and `rbd_support` stay in
modules-core, `mirroring` is in `ceph-mgr-mirroring` and `snap_schedule` is in
`ceph-mgr-snap-schedule`, in the official RPM image and in the Bookworm and
Noble repositories alike. The Debian and Ubuntu sources install the split
packages that the repository has, and every installed split module package is
selected into essential alongside the core manager modules, for the official
input too. Umbrella also separates common OSD files from the classic
implementation: extraction keeps the installed `ceph-osd` alternatives link
chain and its `ceph-osd-classic` target in essential, so the public entrypoint
is unchanged.

Some official images omit Ceph's `COPYING` although their RPM metadata names
it. Ubuntu 18.2.0 also lacks both that file and the ceph-common copyright
file. For these inputs listed in
[roles/ceph-licenses.json](../roles/ceph-licenses.json), role
extraction restores only the vendored upstream text pinned to the exact
observed Ceph build commit and SHA256. Existing license files are preserved,
every affected role records the addition in `license-supplement.json`, no Ceph
executable is changed and the assembly stays offline. The 17.2.8 record is for local extraction only. It adds no release to the catalogue.
On both architectures, official Reef 18.2.0, 18.2.1, 18.2.2 and 18.2.4 use the
same supplement. Reef 18.2.5 through 18.2.7 use a revised text.
The official amd64 and arm64 images for 18.2.8, 19.2.8, 20.2.6 and 21.2.2 already
contain `/usr/share/doc/ceph/COPYING` and need no supplement.

The official images for 18.2.0 through 18.2.2 use Python 3.6. The assembler
and requirement checks run in that interpreter. Each stable Reef tag's
`MgrMonitor.cc` lists the same ten always-on modules. The checker records
the exact patch versions and adds the fixture modules as usual.

On official arm64 images for 18.2.4 through 18.2.8, `ceph-osd` segfaulted
even on `--version` on the native runners. These roles select the frame
pointer unwinder with `TCMALLOC_STACKTRACE_METHOD=generic_fp`. The OSD
version, object class and plugin checks still run in full.

## Unavailable cohorts

`bin/list-releases` shows what each release can be built on. A publication includes
only available platforms. A variant that a release does not have has no role
indexes, tags or published roles for that release. The following
are missing or unusable upstream:

- Debian 18.2.0 on both architectures: the repository offers only Ubuntu
  suites. Bookworm, Bullseye, Buster and Trixie return 404.
- Debian 18.2.1, 18.2.2 and 18.2.4 through 18.2.8 on `arm64`: the signed
  Bookworm index provides only the architecture-independent MGR modules
  from the required package set. All 13 architecture-specific inputs are
  missing. Bullseye, Buster and Trixie return 404.
- Debian 19.2.0 to 19.2.3 on `arm64`: the matching-release Ceph packages are
  absent, and the alternative Debian suites return 404.
- Alpine 3.23 has 19.2.3 without the `rbd-aux` and `all` roles: its musl 1.2.5
  has no `renameat2`, which the lease of the immutable object cache calls
  through libc. The other four roles are available.
- Ubuntu 19.2.6 on `arm64`: the signed Jammy metadata requires a 437982-byte
  `libradosstriper1` archive with SHA256 `f9503cf1…`, but canonical and
  cache-bypassed downloads both return 437970 bytes with SHA256 `78d35ff9…`.
  The `Release` signature and the metadata hashes verify; the package bytes do
  not, and Noble has no repository for this release. No integrity check is disabled to use
  the mismatching archive.

## Reef publication

The following runs published all eight stable patches from `1fd77f7` on
2026-12-24. Official and Ubuntu cover Linux amd64 and arm64 throughout.
Debian coverage follows the [input gaps](#unavailable-cohorts). Each available
variant publishes essential, client, cephfs, rbd-aux, rgw and all. Official
also publishes mgr-modules. All 39 available cohorts passed the quick check.

| Patch | Final run attempt | Debian | Role indexes | Tags on both registries | Auxiliary full checks |
| --- | --- | --- | ---: | ---: | --- |
| 18.2.0 | [51571464897](https://github.com/JSYoo5B/ceph-testcontainers-images/actions/runs/51571464897/attempts/2) | none | 13 | 26 | 4 failed |
| 18.2.1 | [51571464867](https://github.com/JSYoo5B/ceph-testcontainers-images/actions/runs/51571464867/attempts/1) | amd64 | 19 | 38 | 5 failed |
| 18.2.2 | [51571465048](https://github.com/JSYoo5B/ceph-testcontainers-images/actions/runs/51571465048/attempts/2) | amd64 | 19 | 38 | 5 failed |
| 18.2.4 | [51571464883](https://github.com/JSYoo5B/ceph-testcontainers-images/actions/runs/51571464883/attempts/2) | amd64 | 19 | 38 | 5 failed |
| 18.2.5 | [51571464984](https://github.com/JSYoo5B/ceph-testcontainers-images/actions/runs/51571464984/attempts/2) | amd64 | 19 | 38 | 5 failed |
| 18.2.6 | [51571464789](https://github.com/JSYoo5B/ceph-testcontainers-images/actions/runs/51571464789/attempts/1) | amd64 | 19 | 38 | 5 failed |
| 18.2.7 | [51571464799](https://github.com/JSYoo5B/ceph-testcontainers-images/actions/runs/51571464799/attempts/1) | amd64 | 19 | 38 | 5 failed |
| 18.2.8 | [51571464747](https://github.com/JSYoo5B/ceph-testcontainers-images/actions/runs/51571464747/attempts/2) | amd64 | 19 | 38 | 5 passed |

Anonymous reads of all 146 indexes and their 250 platform images matched the
digests that the runs recorded, on both GHCR and Docker Hub. These counts
describe the initial publication. Tags can change on republication.

In the records of these runs for the 34 cohorts before 18.2.8, only
`rbd-snapshot-mirror` failed, in both the `mixed` and `all` topologies.
The records do not establish the cause. All five 18.2.8 cohorts passed.
The separate `rgw-only` checks passed across all eight patches. These
functional results are supplementary and do not affect publication.

## Host requirements

Umbrella's official `amd64` image is built on Rocky Linux 10, whose executables
require an x86-64-v3 CPU. The catalogue records this as the cohort's
`cpu_baseline`. Before building such a cohort, [ci/cohort.py](../ci/cohort.py)
reads the CPU levels from the glibc loader. A host without the level is
reported as `environment_ineligible` (exit status 3, recorded in
`preflight.json`), which is distinct from a build or check failure.

## Known release defects

The 19.2.6 release has a known RGW multisite defect: its `radosgw-admin` signs
`realm pull` requests that the same release's RGW rejects
(`x-amz-content-sha256` outside `SignedHeaders`), so RGW multisite cannot
start. The `rgw-multisite` functional scenario is therefore expected to fail for
19.2.6. The scenarios do not gate the publication of its cohorts.

The influx MGR module cannot run in the official image of any catalogued
release. It imports the InfluxDB 1.x Python client (`influxdb`) as optional,
and its `can_run()` refuses with `influxdb python module not found`. Ceph's
packages list `python3-influxdb` only as a weak dependency (`ceph-mgr` on
Squid and Tentacle, `ceph-mgr-influx` on Umbrella), and the official images
do not install it. EPEL 9 packages it for the CentOS Stream 9 images of Squid
and Tentacle; none of the repositories configured in the Rocky Linux 10 image
of Umbrella provides it. On
Squid 19.2.5, Tentacle 20.2.4 and Umbrella 21.2.0 a running MGR reports influx,
and only influx, with `can_run` false, from the official image and from the
mgr-modules role alike. The role reproduces the official image, so influx is
recorded as a module that cannot run in the source and its check does not
require it ([Roles](ROLES.md#project-bundle)).

## Building, checking and publishing

`python3 -m ci.cohort --release <release> --variant <variant> --architecture
<architecture> --output <directory>` prepares one cohort. It runs the cohort
preflight, `bin/build-source` for a distribution variant, `bin/extract-roles`
and then `bin/check-role` for each role on the cohort's platform
(`quick/<role>/check-report.json`). The official variant extracts the
catalogue's pinned native child; a distribution source is built from its
base's Dockerfile with the Ceph version. The image requirement (quick) check of every role
is the publication gate.

The [publish roles workflow](../.github/workflows/publish-roles.yml) takes
`release`, exactly one catalogued patch version with no default. Only the
repository owner may start or retry it, from the default branch
([CI and publication access](CI_ACCESS.md)). Its first job refuses `all`, a
list, a pattern, an empty value and an uncatalogued version before any build
starts, and `python3 -m ci.publish stage` and `publish` refuse the same. Several releases are published by separate runs, which
an operator can spread over time; nothing starts them as a batch.

Each base of the release (`official` and its distribution bases) is
built, checked, staged and published by its own jobs, so a failed
base holds back neither the official images nor another base:

- a base is published only when each of its available architectures passed the
  requirement check and was staged in the same run and revision, and a cohort
  that is unavailable is neither required nor accepted;
- a retry may reuse successful candidates staged in earlier attempts of the
  same workflow run and revision; candidates from other runs, revisions or
  future attempts remain invalid. The result records each architecture's staging
  run/attempt in `candidate_runs`, and the publication's own identity in `run_id`;
- a base with a failed cohort stays unpublished and its jobs fail, while the
  other bases of the run are published.

For example, to publish 20.2.5:

```sh
gh workflow run publish-roles.yml -R JSYoo5B/ceph-testcontainers-images --ref main \
  -f release=20.2.5
```

The `publication-<base>-<release>` artifact of each base holds its result,
`publication.json` ([Publication](#publication)).

The functional scenarios are no part of a publication. `python3 -m
ci.scenario <scenario>` runs one on a built cohort, and the repository
owner requests it on a pull request with `/ci run scenario <scenario>`
([Requesting checks](CI_ACCESS.md#requesting-checks-on-a-pull-request)). The
result is extra evidence: a published version later found broken is rebuilt and
replaced.

The first publication of a base is followed by a change that adds its roles to
the release's `published` entry in the catalogue. A later publication of the
same tags needs no change.

The `helpers` entry of a published release lists under `supported` the helpers
whose functional test passed on it, and under `unsupported` those that cannot
work on it, with the reason. A publication of a helper tests it on every
release that lists it. A newly published release starts without a helper: run
`/ci run netem on <release>`, and the same for `capture` and `clock`, on the
pull request that adds the helper to `supported`, and merge it once they
passed. The official and essential images of 18.2.0, 18.2.1 and 18.2.2 lack
[`GLIBC_2.34`](EXTENSIONS.md#clock-helper-contract-1) and list clock as
unsupported.
The weekly
[published image health workflow](../.github/workflows/published-health.yml)
checks that every published role and helper tag is public on both registries,
lists exactly its available platforms with every platform image present, and
names the same index on both, without comparing it with any recorded digest. A release
published before its variant gained mgr-modules lists no mgr-modules role
until a publication adds it, and the health check covers the roles listed.

## Publication

Each role and each published helper has one repository on GHCR and one on
Docker Hub. They are the only repositories that a workflow writes to:

| Image | GHCR | Docker Hub |
| --- | --- | --- |
| Role | `ghcr.io/jsyoo5b/ceph-testcontainers-<role>:<variant>-<release>` | `docker.io/jsyoo5b/ceph-testcontainers-<role>:<variant>-<release>` |
| Helper | `ghcr.io/jsyoo5b/ceph-testcontainers-<helper>:v<contract>` | `docker.io/jsyoo5b/ceph-testcontainers-<helper>:v<contract>` |

The roles are those the catalogue gives each variant, `mgr-modules` included
for `official`. Only extracted role images and helpers are published. Source
images and images made from a user's own Ceph never are, and no command in
`bin/` can push.

A publication has one subject: one base of one catalogued release, written
`<base>-<release>`, or one helper. It publishes the images that passed
their check, by digest, in two steps:

1. The job that has the checked images of one platform runs `python3 -m
   ci.publish stage` (`stage-extension` for a helper). It verifies that each
   image is the one its passing report names and pushes it to a registry of
   its own on the runner. The files of that registry are the job's
   `staged-<subject>-<architecture>` artifact, kept for 30 days. An image
   under test is therefore never uploaded to GHCR or Docker Hub.
2. The [publish images workflow](../.github/workflows/publish-images.yml) runs
   `python3 -m ci.publish publish`. It serves those files again, which keeps
   every manifest digest, and verifies each platform image against its report.
   It puts the platforms of each image in one index and copies that index, by
   digest, to both registries, so a tag names the same index on both.

For every destination, `publication.json` (the `publication-<subject>`
artifact) records:

- the upload, or `present` when the destination already names the index;
- the authenticated readback: the destination names the published index;
- the anonymous read: a client without credentials reads the tag as that index
  and every platform image from the destination repository. An upload that the
  readback confirms but that an anonymous client cannot read fails here.

Before any upload, the job reads what every destination names now. Only HTTP
404 is a missing tag. A destination that gives any other answer without an
index digest, such as a server error or a refused anonymous read, fails and
receives nothing.

A failed destination does not stop the others. The job then fails and the
result is `incomplete`.

### Repeating a failed upload

Re-run the failed publish job of the run. It reads the staged images of the
same run, so nothing is built or checked again, and the same images give the
same index. Destinations that already name it are not uploaded again. The
staged images are available for 30 days; after that, start a new publication.

Each index records the workflow run that published it in the
`io.ceph-testcontainers.publication-run` annotation. When a later run has
published any of the subject's tags, a re-run of an older one is refused before
it writes anything. A re-run is also refused when any of these tags cannot be
read, because that tag may be the only one the later run reached; re-run the
job again once both registries answer. A first attempt does not wait for an
unreadable registry and publishes to the other one. Publications of one subject run one at a time. A second
waiting one replaces the first, which is cancelled. Other releases, bases and
helpers run at the same time.

### Throttling

HTTP 429 from a registry is throttling, never a missing tag or a refusal: an
anonymous read, the anonymous token request, the upload and the authenticated
readback all wait and retry. A request waits as long as the registry's
`Retry-After` asks, or else 30 seconds doubled per retry, for at most 5
retries; a single wait above 300 seconds is not made, and one registry's
waits add up to at most 1200 seconds per publication. Past a bound that
registry is left alone for the rest of the publication: its destinations are
recorded with the status `throttled`, the result is `incomplete`, and
`throttling` records each registry's 429 count, waited seconds and the bound it
reached. A throttled lookup of a destination never leads to an upload.

### Repository provisioning

A new role or helper needs its two public repositories,
`ceph-testcontainers-<name>` under `jsyoo5b`, before its first publication:

- GHCR: the `ceph-testcontainers-<name>` package is public, and its
  Manage Actions access settings give this repository the Write role, so that
  the workflow token can push to it. Its page takes the description and the
  link to this repository from the annotations of the published index.
- Docker Hub: the `jsyoo5b/ceph-testcontainers-<name>` repository is public.
  Its short description is the text of `DESCRIPTIONS` in
  [ci/publish.py](../ci/publish.py), and its overview links to this
  repository. The owner sets both on Docker Hub.
  The `DOCKERHUB_USERNAME` and `DOCKERHUB_TOKEN` secrets of the `publication`
  environment hold the account name and an access token with read and write
  permission ([Repository settings](CI_ACCESS.md#repository-settings)). Without
  them the GHCR destinations are still published and every Docker Hub
  destination is recorded as failed.
