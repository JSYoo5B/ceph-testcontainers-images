# CI and publication access

Only the repository owner starts, authorizes or retries work that builds
images for this repository or writes to its registries: the canonical
`ghcr.io/jsyoo5b/ceph-testcontainers-images` repository with its candidate,
build cache and helper tags, and the role and helper repositories on GHCR and
Docker Hub ([Distribution](RELEASES.md#distribution)). Everyone else can open
issues and pull requests; their pull request checks run once the owner approves
them, with a read-only token.

## Who may run what

| Operation | Workflow and trigger | Who may start or retry it | Registry access |
| --- | --- | --- | --- |
| Host unit tests and helper image checks | [checker](../.github/workflows/test.yml), `pull_request` | Opens automatically for a branch of this repository, which only the owner can push. A fork's pull request runs after the owner approves the run. | None. A pull request run never logs in or writes, and a fork's run has a read-only token and no secrets. |
| The same checks after a merge | [checker](../.github/workflows/test.yml), `push` to `main` | The owner, by merging | Writes the netem helper's build cache when the owner started the attempt |
| Helper publication | [checker](../.github/workflows/test.yml), manual with `publish` | The owner, on `main` only | Stages, promotes and distributes the helpers |
| Requested role image checks on a pull request | [CI command](../.github/workflows/ci-command.yml), `/ci` comment | The owner's comment on an open pull request from a branch of this repository | None; the native jobs have a read-only token |
| Role image build | [images](../.github/workflows/images.yml), manual | The owner, on any branch | None without `publish` |
| Role image publication | [images](../.github/workflows/images.yml), manual with `publish` | The owner, on `main` only | Stages, promotes and distributes one release |
| Redistribution | [redistribute](../.github/workflows/redistribute.yml), manual | The owner, on `main` only | Distributes one release again |
| Published image health | [published image health](../.github/workflows/published-health.yml), weekly schedule or manual | Runs unattended | Read only |
| Published digest checks | [published images](../.github/workflows/published-images.yml), [published extension](../.github/workflows/published-extension.yml), manual or called by a publication | Anyone who can dispatch a workflow, which is the owner; a publication calls the extension check | Read only |

The read-only workflows in the last two rows pull published images and run the
checkers against them. They hold no registry write permission and no
publication secret, so they may run unattended.

## How the workflows enforce it

GitHub records the user who started a run as `github.actor` and the user who
started the current attempt, a re-run included, as `github.triggering_actor`.
[image/authorize.py](../image/authorize.py) requires both to be the repository
owner. A publication or build cache write also requires the default branch and
an event other than `pull_request`.

- Every job that holds `packages: write`, and the distribution job, runs that
  check as its first step after a checkout that does not keep the token. Each
  attempt repeats it, so re-running one failed job alone is checked as well.
  A refused publication fails the job before any build, login, stage,
  promotion or distribution step.
- The helper jobs of the checker decide their writes with
  `image/authorize.py registry`. A requested publication that is not
  authorized fails. Without a publication, an attempt that is not authorized
  builds and checks the helper with no build cache write.
- [image/ci_command.py](../image/ci_command.py) accepts a `/ci` command only
  when the owner wrote it and the owner started the attempt. The native jobs of
  [image checks](../.github/workflows/image-checks.yml) check the attempt again
  with the trusted revision before they check out the requested head.
- The Docker Hub credentials are secrets of the `publication` environment. Only
  the [distribute](../.github/workflows/distribute.yml) job uses that
  environment, and only the default branch may deploy to it. GHCR writes use
  the job's `GITHUB_TOKEN`; only the jobs that stage, promote, distribute or
  write the build cache request `packages: write`.

The unit tests in [image/tests/test_authorize.py](../image/tests/test_authorize.py)
and [image/tests/test_production_workflows.py](../image/tests/test_production_workflows.py)
run the authorization as a dry run for the owner, a non-owner, retries by
either and refs other than the default branch, and check that every
registry-writing job authorizes each attempt first.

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

The checker runs on every pull request that changes files outside the
documentation paths. For a pull request from a fork it starts once the owner
approves the run.

Role image checks are requested by the owner with a comment on the pull
request:

```text
/ci run image-quick
/ci run image-full on 19.2.5
/ci run image-full on all
```

A contributor who needs them asks in the pull request. The command accepts
only pull requests from a branch of this repository, so for a fork's change
the owner pushes the reviewed commits to a branch here and runs the checks on
that pull request. Quick selects official/amd64 of the default release; full
selects every available variant and architecture of the requested releases
([Building, checking and publishing](RELEASES.md#building-checking-and-publishing)).
