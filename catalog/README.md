# Catalogue

`releases.json` pins the inputs of every Ceph release and records what is
published; `releases.py` reads it. [Releases](../docs/RELEASES.md) explains the
entries. `bin/list-releases` shows them, and `bin/build-source` takes its
package versions from here.
