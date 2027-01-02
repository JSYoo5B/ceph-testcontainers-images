# Maintaining

CI checks what a change touches, and the repository owner publishes images by
hand, one Ceph release or one helper at a time. This document says which steps
run when, how the owner requests and publishes, and what to do when an upload
fails. Only the owner starts, authorizes or retries work that builds images on
request or writes to a registry.

## Steps

Each step is a job of its own and covers at most one Ceph release. A slow or
failed release does not hold back another, and GitHub's "Re-run failed jobs"
repeats only what failed. The commands work on any Docker host:

| Step | Command | Starts by itself on |
| --- | --- | --- |
| Unit tests of one area | `python3 -m unittest discover -s <area> -t .`, with the area `catalog`, `check`, `ci`, `distros` or `roles` | A change of that area |
| Helper build and requirement check, per architecture | `bin/build-extension <helper>`, then `bin/check-extension <helper> <image>` | A change of that helper, or of an input shared by all helpers |
| One helper functional test on one release | `bin/test-extension <helper> <test> <image> --release <release>` | Never |
| Role build and requirement check of one release, base and architecture | `python3 -m ci.cohort --release <release> --variant <base> --architecture <architecture> --output <directory>` | A change of that base's build, or of an input shared by all role builds, on the default release, or on the newest release of a base that the default release does not use |
| One role scenario on the images of that build | `python3 -m ci.scenario <scenario> --release <release> --variant <base>` | Never |

[pull-request.yml](../.github/workflows/pull-request.yml) runs the steps that
start by themselves, on every pull request and after a merge.
[ci/steps.py](../ci/steps.py) selects them from the changed paths: documents
start nothing, and catalogue data starts unit tests only. This prints the
selection for a local change:

```sh
python3 -m ci.steps changed --base origin/main
```

`ci.cohort` runs `bin/build-source` for a distribution, `bin/extract-roles`, and
`bin/check-role` for each role. The amd64 image of Umbrella needs an x86-64-v3
CPU. On an older host `ci.cohort` ends with exit status 3 and records
`environment_ineligible`, which is neither a build failure nor a failed check.

## Requesting checks on a pull request

The owner requests any step with a comment on the pull request:

| Command | Runs |
| --- | --- |
| `/ci run unit [catalog\|check\|ci\|distros\|roles]` | The unit tests, or those of one area |
| `/ci run <helper>` | The helper's build, its requirement check and every functional test |
| `/ci run <helper> check` | Only the build and the requirement check |
| `/ci run netem [delay\|selectors\|rate\|packet-faults]`, `/ci run capture traffic`, `/ci run clock load` | The build, the requirement check and that one functional test |
| `/ci run roles [official\|<base>]` | The role build and requirement check, of `official` when no base is named. A base is a directory of [distros](../distros/README.md), such as `debian-12`. |
| `/ci run scenario <name> [official\|<base>]` | The same, then that scenario |
| `/ci list` | Prints every name and the releases it has, in the run's log |

`on <release>`, `on <codename>` or `on all`, and `amd64` or `arm64`, narrow a
command. Without them a check uses the default release and both architectures:

```text
/ci run netem packet-faults on 18.2.0
/ci run scenario rbd-snapshot-mirror debian-12 on 18.2.8 amd64
/ci run roles ubuntu-22.04 on reef
```

A request runs what it names and the builds that this needs. An unknown name, or
a release that the check does not have, is refused, and the log lists the valid
choices. This prints the same plan or refusal locally:

```sh
python3 -m ci.steps request "/ci run roles ubuntu-22.04 on reef"
```

The commit status, named after the request, links the run. It covers the head
commit at the time of the comment, so a later push needs a new request. No
request is a required status, so a check that nobody requested never blocks a
merge.

A contributor asks for a check in the pull request. The command accepts only
open pull requests from a branch of this repository. For a change from a fork,
the owner pushes the reviewed commits to a branch here and requests the checks on
that pull request.

## Publishing the roles of a release

```sh
gh workflow run publish-roles.yml -R JSYoo5B/ceph-testcontainers-images --ref main \
  -f release=20.2.5
```

[publish-roles.yml](../.github/workflows/publish-roles.yml) takes exactly one
catalogued version and refuses anything else before a build starts. Start one run
for each release.

Each base of the release, `official` included, has its own jobs, so a failed base
holds back no other:

- The gate is the requirement check of every role. Functional scenarios are not
  part of a publication. Request one with `/ci run scenario` when you want the
  evidence.
- A base is published only when each of its available architectures passed and was
  staged in the same run and revision. A missing architecture is neither required
  nor accepted.
- A base that failed stays unpublished and its jobs fail.

After the first publication of a base, open a pull request that adds its roles
to `published` of the release in [releases.json](../catalog/releases.json), and
write the [catalogue](CATALOGUE.md) again:

```sh
python3 -m catalog.document
```

The unit tests fail while the catalogue document does not match the data. A later
publication of the same tags needs no change. To correct a broken image,
[publish it again under the same tag](IMAGE_REQUIREMENTS.md#what-a-tag-guarantees).

## Publishing a helper

```sh
gh workflow run publish-helper.yml -R JSYoo5B/ceph-testcontainers-images --ref main \
  -f helper=netem
```

[publish-helper.yml](../.github/workflows/publish-helper.yml) publishes one
helper for amd64 and arm64:

1. Each architecture builds the helper and runs its requirement check. `netem`,
   `capture` and `clock` then run every functional test on every release that
   lists the helper under `supported`. A failed test can be run again alone.
2. The stage job refuses the image unless the reports together hold the check and
   every one of these tests, all passed on that image and platform.
3. The publish job puts both architectures in one index and uploads it.
4. Each platform is pulled by digest without credentials and checked again.

Two lists in the `helpers` entry of a release in `releases.json` control this:
`supported` names the helpers whose functional test passed on the release, and
`unsupported` those that cannot work on it, with the reason. A newly published
release starts without a helper. Open a pull request that adds it to `supported`,
request `/ci run netem on <release>`, and the same for `capture` and `clock`, and
merge it when they passed. The tests of `netem` and `clock` need the published
`essential` image of the release.

## How an upload works

A publication has one subject: one base of one release, or one helper. An image
under test never reaches GHCR or Docker Hub:

1. `python3 -m ci.publish stage` (`stage-extension` for a helper) verifies that
   each image is the one that its passing report names, and pushes it to a
   registry on the runner. The files of that registry are the artifact
   `staged-<subject>-<architecture>`, kept for 30 days.
2. [publish-images.yml](../.github/workflows/publish-images.yml) runs
   `python3 -m ci.publish publish`. It serves those files again, verifies each
   image against its report, makes one index of the platforms and copies it by
   digest to both registries.

Before any upload the job reads what each destination names. Only HTTP 404 means
a missing tag. A destination that gives another answer without a digest fails and
receives nothing.

The artifact `publication-<subject>` holds `publication.json`. It records for each
destination the upload (`present` when it already named the index), the readback
with credentials, the read without credentials and the index that the tag named
before. It also records the staging attempt of each architecture in
`candidate_runs`. A failed destination does not stop the others. The job then
fails with the result `incomplete`.

Only role images from `bin/extract-roles` and helpers are published. Source images
and images made from your own Ceph are not, and no command in `bin/` can push.

## When an upload fails

Re-run the failed publish job of the run. It uses the staged images of the same
run, so nothing is built or checked again and the index stays the same.
Destinations that already name it are skipped. After 30 days, start a new
publication.

- A retry accepts only images that an earlier attempt of the same run and revision
  staged.
- A re-run is refused before it writes when a later run has published any tag of
  the subject. The index names its run in the annotation
  `io.ceph-testcontainers.publication-run`.
- A re-run is also refused when one of these tags cannot be read. Run it again
  when both registries answer. A first attempt does not wait for an unreadable
  registry and publishes to the other one.
- Publications of one subject run one at a time. A second waiting one replaces the
  first, which is cancelled. Other subjects run at the same time.

HTTP 429 is throttling, never a missing tag. Each request waits as long as
`Retry-After` asks, or 30 seconds doubled for each retry, for at most 5 retries. A
single wait above 300 seconds is not made, and the waits of one registry add up to
at most 1200 seconds. Past a bound, the rest of that registry gets the status
`throttled`, the result is `incomplete`, and `throttling` records the count, the
waited seconds and the bound. Re-run the job later.

## Preparing the repositories of a new image

A new role or helper needs two public repositories before its first publication:

- GHCR: the package `ceph-testcontainers-<name>` is public, and its Manage Actions
  access gives this repository the Write role. Its description and its link to this
  repository come from the annotations of the published index. The package has to
  exist first, and only a push creates it. The publication does not make that push:
  GHCR answers an anonymous read of a missing package with 403, as for a private one.
  Copy a published helper into the new package with a token that has
  `write:packages`:

  ```sh
  docker buildx imagetools create --tag ghcr.io/jsyoo5b/ceph-testcontainers-<name>:bootstrap \
    ghcr.io/jsyoo5b/ceph-testcontainers-clock:v1
  ```

  The command can end with `403 Forbidden` after it created the package. What counts
  is that the package exists, also when it has no `bootstrap` tag:

  ```sh
  gh api user/packages/container/ceph-testcontainers-<name> --jq .visibility
  ```

  Then set the visibility and the access. The copied image is public from then on
  under the name of the new one. After the first publication, delete the versions
  that are older than it. Keep the untagged versions of the publication itself: they
  are the platform images of `v1`.

- Docker Hub: the repository `jsyoo5b/ceph-testcontainers-<name>` is public. Its
  short description is the text of `DESCRIPTIONS` in
  [ci/publish.py](../ci/publish.py), and its overview links to this repository.
  The owner sets both on Docker Hub.

`DOCKERHUB_USERNAME` and `DOCKERHUB_TOKEN` hold the account name and an access
token with read and write permission. Without them the GHCR destinations are still
published, and every Docker Hub destination is recorded as failed.

## Weekly health check

[published-health.yml](../.github/workflows/published-health.yml) checks every
week that each published role and helper tag is public on both registries, lists
exactly its platforms with every platform image present, and names the same index
on both. It compares no recorded digest. It covers the roles listed under
`published`, only reads, and can also be started by hand.

## Adding a release or a base

- A release: add the index digest of `quay.io/ceph/ceph` and the digest of each
  architecture to [releases.json](../catalog/releases.json), without `published`.
  There is no 18.2.3; the official release was tagged again as 18.2.4.
- A Ceph version of a base: add it to [bases.json](../catalog/bases.json), the
  only file to change. When an Alpine branch moves to another patch version, the
  build of the listed one fails, and this file has to follow.
- A new base also needs its [Dockerfile](../distros/README.md).
- A source without Ceph's `COPYING` needs an entry in
  [ceph-licenses.json](../roles/ceph-licenses.json), which pins the upstream text
  to the exact Ceph commit and SHA-256.

A missing architecture or a known defect goes to `gaps` or `defects` in
`releases.json`. Run `python3 -m catalog.document` after each change.

## Changing a role or helper contract

A change may add a requirement to an existing tag. A change that removes one needs
a new tag: a new role name, or the next contract version of the helper. A review
refuses a removal under the same tag.

## Vulnerability updates

- Official roles: every file comes from the pinned official image. A fix arrives
  with a new Ceph release, never by a changed package in an existing one.
- Distribution roles and the Debian-based helpers: a build installs the current
  packages of the distribution. Publish the same tag again to pick up updates.

No vulnerability count gates a publication. When you read a scan:

- Trivy does not evaluate CentOS Stream packages, so it reports no OS package of
  an official role. Grype matches them with Red Hat data, so check whether the
  CentOS Stream package already has the fix.
- A match on a Python package can be wrong when the distribution backported the
  fix. Read the advisory of the distribution package.
- A scanner does not know which Ceph feature a test uses.

## Who may run what

| Operation | Who may start or retry it | Registry access |
| --- | --- | --- |
| [Automatic checks](../.github/workflows/pull-request.yml) of a pull request | Start by themselves for a branch of this repository. For a fork, the owner approves the run. | None; read-only token |
| The same checks after a merge | The owner, by merging | None; read-only token |
| [Requested checks](../.github/workflows/ci-command.yml) | The owner, by a `/ci` comment | None; read-only token |
| [Helper publication](../.github/workflows/publish-helper.yml) | The owner, on `main` only | Only the publish job writes, to that helper |
| [Role publication](../.github/workflows/publish-roles.yml) | The owner, on `main` only | Only the publish job of each [base](../.github/workflows/publish-base.yml) writes, to its roles |
| [Weekly health check](../.github/workflows/published-health.yml) | Runs unattended | Read only |

[ci/authorize.py](../ci/authorize.py) requires that the owner started both the run
(`github.actor`) and the current attempt (`github.triggering_actor`). A
publication also requires the default branch and an event other than
`pull_request`.

- Both publication workflows run this check first. The one job that writes repeats
  it before any login, in every attempt. Jobs and workflow calls with
  `packages: write` carry the same conditions.
- [ci/request.py](../ci/request.py) accepts a `/ci` command only from the owner and
  fixes the head commit. Each job checks the attempt again with the trusted
  revision before it checks out that commit.
- The Docker Hub credentials are secrets of the `publication` environment, which
  only the publish job uses. GHCR writes use the job's `GITHUB_TOKEN`.

The unit tests in [ci/tests](../ci/tests) check these conditions for every job
that can write.

## Repository settings

The workflows rely on settings that the owner keeps:

- The owner is the only user with write access. Anyone with write access could
  push a branch and dispatch its workflows, and so publish.
- Actions: the default `GITHUB_TOKEN` permission is read, workflows cannot approve
  pull requests, and "Require approval for all external contributors" is on for
  runs of fork pull requests.
- The `publication` environment deploys only from `main` and holds
  `DOCKERHUB_USERNAME` and `DOCKERHUB_TOKEN`. The repository has no copy of them at
  repository level.
- The `main` ruleset requires a pull request and refuses force pushes and deletion.
- Each package on GHCR gives the Write role to this repository and to no other.
