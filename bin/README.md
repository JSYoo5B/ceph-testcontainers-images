# Commands

Each command does one thing and has its own `--help`. They need Python 3.9 or
later and Docker, and leave every image local.

| Command | Purpose |
| --- | --- |
| `list-releases` | Show every Ceph release and the bases prepared for it |
| `build-source <base> <release>` | Build a source image: a base OS version with Ceph installed |
| `extract-roles <source-image>` | Extract the role images from a source image |
| `check-role <role> <image>` | Check whether an image meets the requirements of a role |
| `test-roles <scenario> <image>...` | Run one functional scenario on a real cluster |
| `build-extension <extension>` | Build an extension helper image |
| `check-extension <extension> <image>` | Check whether an image meets the contract of a helper |
| `test-extension <extension> <test> <image>` | Run one functional test of a helper against one Ceph release |
