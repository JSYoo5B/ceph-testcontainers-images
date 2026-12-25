# CI and publication access

Only the repository owner starts, authorizes or retries work that builds
images for this repository or writes to its registries: the canonical
`ghcr.io/jsyoo5b/ceph-testcontainers-images` repository with its candidate
and helper tags, and the role and helper repositories on GHCR and
Docker Hub ([Distribution](RELEASES.md#distribution)). Everyone else can open
issues and pull requests; their pull request checks run once the owner approves
them, with a read-only token.

## Steps

Each step is a job of its own that checks at most one Ceph release, so a slow
or failed release neither holds back nor cancels another, and GitHub's "Re-run
failed jobs" repeats only what failed. The jobs run commands of this
repository, which reproduce them on any Docker host:

| Step | Command | Starts by itself on |
| --- | --- | --- |
| Host unit tests of one area | `python3 -m unittest discover -s <area> -t .`, with the area `catalog`, `check`, `ci`, `distros` or `roles` | A change of that area |
| Helper build and requirement check, per architecture | `bin/build-extension <helper>`, then `bin/check-extension <helper> <image>` | A change of that helper, or of an input shared by all helpers |
| One helper functional test on one release | `bin/test-extension <helper> <test> <image> --release <release>` | Never |
| Role build and requirement check of one release, base and architecture | `python3 -m ci.cohort --release <release> --variant <base> --architecture <architecture> --output <directory>`, which runs `bin/build-source` for a distribution, `bin/extract-roles` and `bin/check-role` for each role | A change of that base's build, or of an input shared by all role builds, on the default release, or on the newest release of a base that the default release does not use |
| One role scenario on the images of that build | `python3 -m ci.scenario <scenario> --release <release> --variant <base>`, which runs `bin/test-roles` with the images that the scenario needs | Never |

[pull-request.yml](../.github/workflows/pull-request.yml) runs the steps that
start by themselves, on every pull request and after a merge.
[ci/steps.py](../ci/steps.py) selects them from the changed paths
with one table of path patterns: documentation starts nothing, and catalogue
data starts unit tests only. `python3 -m ci.steps changed --base
origin/main` prints the selection for a local change. Everything else runs on
[request](#requesting-checks-on-a-pull-request) or as part of a publication.

## Who may run what

| Operation | Workflow and trigger | Who may start or retry it | Registry access |
| --- | --- | --- | --- |
| Automatic checks of a pull request | [checks](../.github/workflows/pull-request.yml), `pull_request` | Starts automatically for a branch of this repository, which only the owner can push. A fork's pull request runs after the owner approves the run. | None. Every job has a read-only token and no publication secret. |
| The same checks after a merge | [checks](../.github/workflows/pull-request.yml), `push` to `main` | The owner, by merging | None; read-only token |
| Requested checks on a pull request | [requested checks](../.github/workflows/ci-command.yml), `/ci` comment | The owner's comment on an open pull request from a branch of this repository | None; the jobs that run the pull request's code have a read-only token |
| Helper publication | [publish helper](../.github/workflows/publish-helper.yml), manual | The owner, on `main` only | Read-only checks come first; the stage, promote and distribute jobs then write that one helper |
| Role image publication | [publish roles](../.github/workflows/publish-roles.yml), manual | The owner, on `main` only | Each base of the release builds, checks, stages, promotes and distributes in its own [publish-base.yml](../.github/workflows/publish-base.yml) jobs |
| Redistribution | [redistribute](../.github/workflows/redistribute.yml), manual | The owner, on `main` only | Distributes one base of one release again |
| Published image health | [published image health](../.github/workflows/published-health.yml), weekly schedule or manual | Runs unattended | Read only |

The health workflow reads published tags and manifests. It holds no registry
write permission and no publication secret, so it may run unattended.

## How the workflows enforce it

GitHub records the user who started a run as `github.actor` and the user who
started the current attempt, a re-run included, as `github.triggering_actor`.
[ci/authorize.py](../ci/authorize.py) requires both to be the repository
owner. A publication also requires the default branch and an event other than
`pull_request`.

- Both publication workflows and the redistribute workflow first run that
  check in a read-only job that every other job needs. The jobs and workflow
  calls that hold `packages: write` also carry the owner and default-branch
  conditions themselves. Pull request and requested checks use read-only
  tokens.
- Every job that writes to a registry runs the authorization check
  as its first step after a checkout that does not keep the token. Each attempt repeats it, so re-running one
  failed job alone is checked as well. A refused attempt fails the job before
  any build, login, stage, promotion or distribution step.
- A helper's build and test jobs have a read-only token, also in a
  publication. They keep the tested image and every report as artifacts. The
  stage job loads that image, and `python3 -m ci.publish stage-extension` refuses
  it unless the reports together pass the helper's gate and its identity and
  platform match them, before uploading it.
- [ci/request.py](../ci/request.py) accepts a `/ci` command only
  when the owner wrote it and the owner started the attempt, and freezes the
  pull request's head commit. Each job checks the attempt again with the
  trusted revision before it checks out that commit.
- The Docker Hub credentials are secrets of the `publication` environment. Only
  the [distribute](../.github/workflows/distribute.yml) job uses that
  environment, and only the default branch may deploy to it. Callers forward
  the two secret names explicitly to the reusable workflow so GitHub resolves
  their values from `publication`. A failed Docker Hub login is reported after
  distribution and receipt upload, even when all destinations were reused.
  GHCR writes use the job's `GITHUB_TOKEN`. Only registry writers and
  their workflow callers request `packages: write`.

The unit tests in [ci/tests/test_authorize.py](../ci/tests/test_authorize.py)
and [ci/tests/test_production_workflows.py](../ci/tests/test_production_workflows.py)
run the authorization as a dry run for the owner, a non-owner, retries by
either and refs other than the default branch. The tests enumerate all jobs and
workflow calls with `packages: write`. They check owner and default-branch
conditions on directly triggered workflows.
For workflows triggered only by `workflow_call`, the caller caps permissions.
The tests check that each job executing registry writes authorizes the
attempt before using the registry, including jobs in reusable workflows.

## Repository settings

The workflows rely on these settings, which the owner keeps:

- The owner is the only user with write access. Anyone with write access can
  push a branch and dispatch its workflows, so granting it to another user
  gives that user the publication path as well.
- Actions settings: the default `GITHUB_TOKEN` permission is read, workflows
  cannot approve pull requests, and runs of fork pull requests from every
  outside contributor wait for the owner's approval ("Require approval for all
  external contributors").
- The `publication` environment allows deployments only from `main` and holds
  the `DOCKERHUB_USERNAME` and `DOCKERHUB_TOKEN` secrets. The repository has no
  repository-level copy of them.
- The `main` ruleset requires a pull request and refuses force pushes and
  deletion.
- Each GHCR package gives this repository the Write role in its Manage Actions
  access settings ([Repository provisioning](RELEASES.md#repository-provisioning)).
  No other repository has write access to them.

## Requesting checks on a pull request

The automatic checks run on every pull request; for one from a fork they start
once the owner approves the run. The owner requests any step with a comment on
the pull request:

| Command | Runs |
| --- | --- |
| `/ci run unit [catalog\|check\|ci\|distros\|roles]` | The host unit tests, or those of one area |
| `/ci run <helper>` | The helper's build, its requirement check and every functional test |
| `/ci run <helper> check` | Only the build and the requirement check |
| `/ci run netem [delay\|selectors\|rate\|packet-faults]`, `/ci run capture traffic`, `/ci run clock load` | The build, the requirement check and that one functional test |
| `/ci run roles [official\|<base>]` | The role build and requirement check, of `official` when no base is named. A base is a directory of [distros](../distros/README.md), such as `debian-12` |
| `/ci run scenario <name> [official\|<base>]` | The same, then that scenario |
| `/ci list` | Prints every name and the releases it has, in the run's log |

Two columns narrow a command: `on <release>`, `on <codename>` or `on all`, and
`amd64` or `arm64`. Without them a check uses the default release and both
architectures. For example:

```text
/ci run netem packet-faults on 18.2.0
/ci run scenario rbd-snapshot-mirror debian-12 on 18.2.8 amd64
/ci run roles ubuntu-22.04 on reef
```

A request runs what it names and the builds that this needs, nothing else. An
unknown name, or a release that the named check does not have, is refused and
the run's log lists the valid choices. `python3 -m ci.steps request "/ci
run ..."` prints the same plan or refusal locally.

The commit status, named after the request, links the run. It covers the pull
request's head commit at the time of the comment; a later push needs a new
request. Requested checks are extra evidence: none is a required status, so a
check that nobody requested never blocks a merge.

A contributor who needs a check asks in the pull request. The command accepts
only open pull requests from a branch of this repository, so for a fork's
change the owner pushes the reviewed commits to a branch here and requests the
checks on that pull request.
