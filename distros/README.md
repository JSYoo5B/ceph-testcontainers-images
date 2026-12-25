# Source images

One directory for each base OS version, with the Dockerfile that installs Ceph
on it. `bin/build-source <base> <ceph-version>` builds a source image, and
`bin/extract-roles` makes the role images from it. The official Ceph image
already is a source image.
[Building by distribution](../docs/DISTRIBUTIONS.md) explains the bases.

The Ceph version is the only input of a Dockerfile.
[bases.json](../catalog/bases.json) lists the versions that each base has. The
scripts next to the directories run inside the builds: `write-deb-sources.sh`
and `write-apk-sources.sh` record packages, licenses and source locations, and
`grow-mirror-stack.py` sets the stack size of Alpine's `cephfs-mirror`.

The `own*` files make source images from a user's own Ceph, for
`bin/build-source-from-packages`, `bin/build-source-from-files` and
`bin/build-source-from-build`. The Python modules with an underscore run on the
host, the scripts with a hyphen inside a container.
[Building from your own Ceph](../docs/OWN_CEPH.md) explains the inputs.
