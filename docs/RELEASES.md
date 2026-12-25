# Releases

[The catalogue](../catalog/README.md) lists the releases, the bases each one can
be built on, and the roles that are published.
Being catalogued, being marked published and having a pullable registry tag
are separate facts: `bin/list-releases` shows the first two, and only the
registry manifest the third. A successful promotion publishes its selected release
under these tags:

```text
ghcr.io/jsyoo5b/ceph-testcontainers-images:<variant>-<release>-<role>
ghcr.io/jsyoo5b/ceph-testcontainers-images:<variant>-<release>-<role>-linux-<architecture>
```

Variants are `official` and the distribution bases, written in a tag without
the dash: `debian12`, `ubuntu22.04`, `ubuntu24.04`, `alpine3.23` and
`alpine3.24`. The `debian` and `ubuntu` tags do not name the OS version; they
stay available and checked, and receive no new builds. Roles are `essential`,
`client`, `cephfs`, `rbd-aux`, `rgw` and `all`, and the `official` variant
also publishes the optional `mgr-modules` role
([Roles](ROLES.md#the-mgr-modules-role)). A published release that turns
out to be broken is rebuilt and its tags are replaced by a later publication.
Each promotion receipt records the manifests the tags pointed to before.
Consumers select these images by tag; see
[Selecting images by tag](../README.md#selecting-images-by-tag) for what a
republication under an existing tag may and may not change. Each promoted
role index is then distributed, unchanged, to one repository per role on GHCR
and Docker Hub ([Distribution](#distribution)).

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

`bin/list-releases` shows what each release can be built on. Promotion includes
only available platforms. A variant that a release does not have has no role
indexes, distribution tags or published roles for that release. The following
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

| Patch | Final run attempt | Debian | Canonical indexes | Platform tags | Distributed tags | Auxiliary full checks |
| --- | --- | --- | ---: | ---: | ---: | --- |
| 18.2.0 | [51571464897](https://github.com/JSYoo5B/ceph-testcontainers-images/actions/runs/51571464897/attempts/2) | none | 13 | 26 | 26 | 4 failed |
| 18.2.1 | [51571464867](https://github.com/JSYoo5B/ceph-testcontainers-images/actions/runs/51571464867/attempts/1) | amd64 | 19 | 32 | 38 | 5 failed |
| 18.2.2 | [51571465048](https://github.com/JSYoo5B/ceph-testcontainers-images/actions/runs/51571465048/attempts/2) | amd64 | 19 | 32 | 38 | 5 failed |
| 18.2.4 | [51571464883](https://github.com/JSYoo5B/ceph-testcontainers-images/actions/runs/51571464883/attempts/2) | amd64 | 19 | 32 | 38 | 5 failed |
| 18.2.5 | [51571464984](https://github.com/JSYoo5B/ceph-testcontainers-images/actions/runs/51571464984/attempts/2) | amd64 | 19 | 32 | 38 | 5 failed |
| 18.2.6 | [51571464789](https://github.com/JSYoo5B/ceph-testcontainers-images/actions/runs/51571464789/attempts/1) | amd64 | 19 | 32 | 38 | 5 failed |
| 18.2.7 | [51571464799](https://github.com/JSYoo5B/ceph-testcontainers-images/actions/runs/51571464799/attempts/1) | amd64 | 19 | 32 | 38 | 5 failed |
| 18.2.8 | [51571464747](https://github.com/JSYoo5B/ceph-testcontainers-images/actions/runs/51571464747/attempts/2) | amd64 | 19 | 32 | 38 | 5 passed |

Anonymous GHCR reads of all 146 canonical indexes matched the SHA-256 and
platform descriptors in each run's `promotion.json`. All 250 child manifests
were read both by platform tag and by digest, matching the promoted manifest
and config digests. Each `distribution.json` identifies the same promotion by
its SHA-256. On each of GHCR and Docker Hub, the records show successful
readback and anonymous access for 146 tags with 250 platform entries.
Every destination matched its canonical index digest and exact platform
digest set. These counts describe the initial publication. Tags can change
on republication.

In the promotion records for the 34 cohorts before 18.2.8, only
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
starts, and `python3 -m ci.publish stage` and `promote` refuse the same for their
required `--release`. Several releases are published by separate runs, which
an operator can spread over time; nothing starts them as a batch.

Each base of the release (`official` and its distribution bases) is
built, checked, staged, promoted and distributed by its own jobs, so a failed
base holds back neither the official images nor another base:

- a base is promoted only when each of its available architectures passed the
  requirement check and was staged in the same run and revision, and a cohort
  that is unavailable is neither required nor accepted;
- a retry may reuse successful candidates staged in earlier attempts of the
  same workflow run and revision; candidates from other runs, revisions or
  future attempts remain invalid. Promotion records each architecture's staging
  run/attempt in `candidate_runs`, and the promotion's own identity in `run_id`;
- a base with a failed cohort stays unpublished and its jobs fail, while the
  other bases of the run are published.

For example, to publish 20.2.5:

```sh
gh workflow run publish-roles.yml -R JSYoo5B/ceph-testcontainers-images --ref main \
  -f release=20.2.5
```

Each base's `promotion-<base>` artifact holds its receipt, `promotion.json`.

The functional scenarios are no part of a publication. `python3 -m
ci.scenario <scenario>` runs one on a built cohort, and the repository
owner requests it on a pull request with `/ci run scenario <scenario>`
([Requesting checks](CI_ACCESS.md#requesting-checks-on-a-pull-request)). The
result is extra evidence: a published version later found broken is rebuilt and
replaced.

The first promotion of a base is followed by a change that adds its roles to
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
checks that every published role tag still resolves and lists exactly its
available platforms, without comparing it with any recorded digest. A release
published before its variant gained mgr-modules lists no mgr-modules role
until a publication adds it, and the health check covers the roles listed.

## Distribution

The canonical repository `ghcr.io/jsyoo5b/ceph-testcontainers-images` holds
every upload: release roles, helpers, staged `ci-` candidates and any other
project image. Each role or helper passes its publication gate before staging.
Role images require the quick check. [Helper gates](EXTENSIONS.md#published-helpers)
also require functional tests for netem, capture and clock. After promotion in
the canonical repository, the publication workflow calls the
[distribute workflow](../.github/workflows/distribute.yml) for that base or
helper. The [redistribute workflow](../.github/workflows/redistribute.yml)
repeats it for one base of a release of an earlier run
([Redistribution](#redistribution)). It copies each promoted index to these
tags:

| Canonical tag | GHCR | Docker Hub |
| --- | --- | --- |
| `<variant>-<release>-<role>` | `ghcr.io/jsyoo5b/ceph-testcontainers-<role>:<variant>-<release>` | `docker.io/jsyoo5b/ceph-testcontainers-<role>:<variant>-<release>` |
| `extension-<helper>-v<N>` | `ghcr.io/jsyoo5b/ceph-testcontainers-<helper>:v<N>` | `docker.io/jsyoo5b/ceph-testcontainers-<helper>:v<N>` |

For example `official-20.2.4-essential` becomes
`ceph-testcontainers-essential:official-20.2.4` and `extension-netem-v1`
becomes `ceph-testcontainers-netem:v1`. The roles are those the catalogue
gives each variant, `mgr-modules` included for `official`; the helpers are the
published ones, with their contract version. `python3 -m ci.distribute map`
prints every destination of the published releases and helpers. Only role and
helper indexes are distributed: a distributed index lists the same platform
images as its canonical tag, so an unavailable cohort is absent
there too. The `-linux-<architecture>` platform tags, candidates and
other uploads stay in the canonical repository only.

A distribution has one subject: one base of one catalogued release, written
`<base>-<release>`, or one published helper. `python3 -m ci.distribute distribute --promotions <artifact>
--subject <base>-<release>|<helper> --source-run <run ID> --output distribution.json`
first refuses any other subject (`all`, a list, a pattern, an empty value) and
a run that is not a run ID, then selects the subject's receipt from the
downloaded promotion artifact, which may hold other releases. The artifact
must hold exactly one receipt of the subject, made by the given run and
passed; a missing, repeated, foreign or unfinished promotion is refused before
any registry is read, and the other receipts are neither distributed nor
changed. The receipt's SHA-256, its run and revision
identify the accepted generation, recorded under `promotion` in the result.
It then copies each index the receipt promoted, by the digest the receipt
records, never by tag. Nothing is rebuilt and no check runs again. For every
destination it records, in `distribution.json` (uploaded as the
`distributions-<subject>` artifact, `<subject>/distribution.json`):

- the copy, or `present` when the destination already names the index;
- the authenticated readback: the destination names the accepted index digest
  and lists exactly its tested platform digests;
- the anonymous read: a client without credentials reads the tag as that index
  and every platform image from the destination repository. A push that the
  readback confirms but that an anonymous client cannot read fails here.

A failed destination does not stop the others and never changes the canonical
publication. The job then fails and the result is `incomplete`.

`--progress <directory>` names earlier `distribution.json` records, from any
artifact. A destination that one of them records as passed is reused, without
a registry request, when the record belongs to the same receipt (the same
SHA-256) and names the same canonical tag, index digest and platform digests;
the reused record keeps its original evidence and adds `reused_from` (the
distribution run and start time that verified it). Records of another
generation are listed under `progress.ignored` and never used. The distribute
workflow passes the `distributions-*` artifacts of the progress run: an earlier
attempt of the same run, the promotion run, or the run it is given. Re-running
a failed distribute job alone (not every failed job of the run, which would
run the promotion again) therefore requests only the destinations that it has
not verified.

Do not re-run an older promotion after a newer publication of the same
release. While the old candidates are still available, promotion can move
the canonical tags back to the older build. To publish again, dispatch a
new publication run from `main`.

HTTP 429 from a registry is throttling, never a missing tag or a refusal: an
anonymous read, the anonymous token request, the copy and the authenticated
readback all wait and retry. A request waits as long as the registry's
`Retry-After` asks, or else 30 seconds doubled per retry, for at most 5
retries; a single wait above 300 seconds is not made, and one registry's
waits add up to at most 1200 seconds per distribution. Past a bound that
registry is left alone for the rest of the distribution: its destinations are
recorded with the step `throttled` and the status `throttled`, the result is
`incomplete`, and `throttling` records each registry's 429 count, waited
seconds and the bound it reached. A throttled lookup of a destination never
leads to a copy. A throttled canonical read is recorded under `unverified` and
not copied.

A promotion's receipt fixes its generation: a distribution copies only the
indexes that promotion accepted, each a single index by digest, so platforms of
different promotions cannot mix. Before copying an index it reads the
canonical tag; when a newer promotion has replaced it, that tag is recorded as
`superseded` and not copied, and the newer promotion's distribution copies its
own. Distributions of one subject take one lock,
`images-distribution-<base>-<release>` or `images-distribution-<helper>`,
whether a publication or the redistribute workflow starts them, so copies to
the same tags never interleave. Other releases and bases run at the same time:
one that waits out a registry's throttling neither holds back nor cancels
them. As with promotion, a second waiting distribution of the same subject
replaces the first, which is cancelled and can be dispatched again.

### Redistribution

The [redistribute workflow](../.github/workflows/redistribute.yml) distributes
again the passed promotion of one base of a release from an earlier publish
roles run, for example after registry throttling left it incomplete. Only the repository
owner may run it, from the default branch. It takes `release`
(exactly one catalogued patch version), `base`, `run_id` (the publish roles run
whose `promotion-<base>` artifact holds the receipt) and optionally
`progress_run_id` (the run whose distribution records are reused; by default
the publish roles run). Its first job refuses anything but one catalogued
release and run IDs. It does not build, check or promote, and it reads only
the selected receipt and its destinations. For example:

```sh
gh workflow run redistribute.yml -R JSYoo5B/ceph-testcontainers-images --ref main \
  -f release=19.2.7 -f base=official -f run_id=<publish roles run>
```

The result is the `distributions-official-19.2.7` artifact of the redistribute
run, `official-19.2.7/distribution.json`, and `gh run view <run> --log` shows
each destination as distributed, reused or throttled. If that run is still
incomplete, dispatch again later with `-f progress_run_id=<that run>` so its
verified destinations are reused. The results of other bases and releases are
separate artifacts and are not changed.

The weekly [published image health workflow](../.github/workflows/published-health.yml)
also runs `python3 -m ci.distribute health`: every distributed tag of the
published releases and helpers must be anonymously readable as exactly the
index its canonical tag names, with every platform image present. A
republication whose distribution failed is reported there until a
distribution succeeds.

### Repository provisioning

Each registry has one public repository per role and per published helper,
`ceph-testcontainers-<name>` under `jsyoo5b`. A new role or helper needs its
two repositories before its first distribution:

- GHCR: the `ceph-testcontainers-<name>` package is public, and its
  Manage Actions access settings give this repository the Write role, so that
  the workflow token can push to it.
- Docker Hub: the `jsyoo5b/ceph-testcontainers-<name>` repository is public.
  The `DOCKERHUB_USERNAME` and `DOCKERHUB_TOKEN` secrets of the `publication`
  environment hold the account name and an access token with read and write
  permission ([Repository settings](CI_ACCESS.md#repository-settings)). Without
  them the GHCR destinations are still distributed and every Docker Hub
  destination is recorded as failed.

