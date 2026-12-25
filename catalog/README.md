# Catalogue

- `releases.json` pins the official image of every Ceph release and records what
  is published.
- `bases.json` lists the Ceph versions of each distribution base, with their
  architectures. The Dockerfiles are in [distros](../distros/README.md).

`releases.py` reads both, and `bin/list-releases` shows them.
[Releases](../docs/RELEASES.md) explains the entries.
