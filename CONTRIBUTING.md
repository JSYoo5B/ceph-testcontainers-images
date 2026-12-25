# Contributing

Issues and pull requests are welcome. This page says which form to use and
what a pull request should report. Who may run CI and publication workflows,
and how checks are requested on a pull request, is in
[Maintaining](docs/MAINTAINING.md).

## Issues

Each issue has an issue type. Choose the form that matches it on the
[new issue page](https://github.com/JSYoo5B/ceph-testcontainers-images/issues/new/choose):

| Type | Form | Use it for |
| --- | --- | --- |
| `Bug` | [Bug report](.github/ISSUE_TEMPLATE/bug_report.yml) | A published image, contract, checker or workflow that does not behave as documented, including a missing or broken publication |
| `Feature` | [Feature request](.github/ISSUE_TEMPLATE/feature_request.yml) | A capability the images do not have yet, such as a role, helper, check or release |
| `Task` | [Task](.github/ISSUE_TEMPLATE/task.yml) | Documentation, refactoring, CI maintenance, audits and other work that is neither |

The bug form asks for the image reference, Ceph release, variant, role or
helper and platform, and for a publication problem the registry and the
affected reference. Leave a field empty, or write "unknown" or "not
applicable", when it does not apply. Redact credentials, tokens, private
hostnames and internal paths from pasted logs.

A research question that fits no form can be a blank issue. State the question,
what is known and what would answer it. A blank issue has no type; the
maintainer sets `Bug` when it investigates a suspected defect and `Task`
otherwise. Issues carry area labels; the `bugfix` label is for pull requests
only.

### Filing from the CLI or the API

Issue forms apply only on the web. A CLI or API author follows the same form:
use each field label of the form as a `###` heading, write "unknown" or "not
applicable" for a field that does not apply, and set the form's type. For
example:

```sh
gh issue create -R JSYoo5B/ceph-testcontainers-images --type Bug \
  --title "essential role misses ..." --body-file bug.md
```

With the REST API, send the type in the `type` field of the create issue
request.

## Layout

| Directory | Contents |
| --- | --- |
| [bin/](bin/README.md) | The commands, one purpose each |
| [catalog/](catalog/README.md) | The Ceph releases and their pinned inputs |
| [distros/](distros/README.md) | Source images: a base OS version with Ceph installed |
| [roles/](roles/README.md) | The role contract and the extraction of role images |
| [extensions/](extensions/README.md) | Extension images |
| [check/](check/README.md) | Checks and functional tests of local images |
| [ci/](ci/README.md) | CI selection and publication |
| docs/ | The documents that the [README](README.md#documents) lists |

Reports and logs go to the ignored `artifacts/` directory.

## Tests

The host unit tests need Python 3.9 or later and no Docker. One command runs
them all:

```sh
python3 -m unittest discover
```

CI runs them by area, each of which has its own `tests/` directory: `catalog`,
`check`, `ci`, `distros` and `roles`. One area runs with
`python3 -m unittest discover -s <area> -t .`.

The commands in [bin/](bin/README.md) build and check images; CI calls the same
commands ([Steps](docs/MAINTAINING.md#steps)).

## Pull requests

The [pull request template](.github/pull_request_template.md) asks for:

- what changes and why, with `Closes #N` only when the pull request completes
  the issue and `Refs #N` for a related or partly resolved one;
- the affected releases, variants, roles or helpers and platforms;
- the registry impact: tags that a later publication rewrites or adds, and
  repositories that need provisioning
  ([Preparing the repositories](docs/MAINTAINING.md#preparing-the-repositories-of-a-new-image));
- the checks that ran and what remains unverified.

For a change that affects role images, keep the quick requirement check
apart from functional evidence. The quick check is the publication gate
([Image requirements](docs/IMAGE_REQUIREMENTS.md)); the functional scenarios
are optional evidence and never block publication
([Publishing the roles of a release](docs/MAINTAINING.md#publishing-the-roles-of-a-release)).
A helper is published only after its quick check and, for netem, capture and
clock, its functional test on every release that lists the helper in
[the catalogue](catalog/releases.json)
([Publishing a helper](docs/MAINTAINING.md#publishing-a-helper)). A missing
essential tag of such a release can block netem and clock.

A pull request starts no functional test by itself. Ask the repository owner
to request one that the change needs
([Requesting checks](docs/MAINTAINING.md#requesting-checks-on-a-pull-request)).

A requirement may not be removed from an existing tag
([Changing a role or helper contract](docs/MAINTAINING.md#changing-a-role-or-helper-contract)).

A CLI or API author writes the template's headings into the body, for example
with `gh pr create --body-file`.
