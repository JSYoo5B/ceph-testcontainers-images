# CI and publication

What only the workflows need; builds and checks are the commands in
[bin/](../bin/README.md). Each module runs as `python3 -m ci.<name>`:

- `steps`: select the jobs of a change, a request or a publication.
- `authorize`, `request`: who may start a run, and the `/ci` comment.
- `cohort`, `scenario`: call the commands for one release, base and
  architecture.
- `publish`, `distribute`: stage, promote and copy the checked images.

[CI and publication access](../docs/CI_ACCESS.md) describes the workflows.
