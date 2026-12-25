#!/bin/sh
# Record the installed packages of an Alpine source image with their SPDX
# license expressions and exact aports recipe commits. grow-mirror-stack.py
# records the ELF stack-header adjustment.
set -eu
directory=${SOURCE_NOTICE_DIR:-/usr/share/ceph-testcontainers}
database=${APK_INSTALLED_DB:-/lib/apk/db/installed}
. "${OS_RELEASE:-/etc/os-release}"
branch=${VERSION_ID%.*}
mkdir -p "$directory"
{
    printf '# package\tversion\tsource-package\tlicense\taports-commit\tproject-url\n'
    awk '
        function emit() {
            if (name != "") printf "%s\t%s\t%s\t%s\t%s\t%s\n", name, version, origin, license, commit, url
            name=version=origin=license=commit=url=""
        }
        /^P:/ {name=substr($0,3)}
        /^V:/ {version=substr($0,3)}
        /^o:/ {origin=substr($0,3)}
        /^L:/ {license=substr($0,3)}
        /^c:/ {commit=substr($0,3)}
        /^U:/ {url=substr($0,3)}
        /^$/ {emit()}
        END {emit()}
    ' "$database" | sort
} > "$directory/source-packages.txt"
cat > "$directory/SOURCES.txt" <<NOTICE
Ceph testcontainers Alpine image: licenses and corresponding source

This image contains Alpine v$branch packages listed in
source-packages.txt. Each row records its version, source package (origin),
SPDX license expression, aports commit and upstream project URL. Package
notices supplied by those packages are retained.
The packages omit Ceph's license notice; the role images carry it as
/usr/share/doc/ceph/COPYING. When present, modifications.json records the cephfs-mirror ELF GNU_STACK
size adjustment, with original and modified hashes. Executable code and
stack permission flags are unchanged; distros/grow-mirror-stack.py is the
complete adjustment procedure.

Corresponding source, patches and build instructions are identified by each
package's aports commit and origin:
- https://gitlab.alpinelinux.org/alpine/aports/-/tree/<aports-commit>
  Find main/<source-package>/APKBUILD or community/<source-package>/APKBUILD
  at that commit. Its source entries identify the original source archives
  and patches; subpackages use the same origin recipe.
- Alpine source archives: https://distfiles.alpinelinux.org/distfiles/
- Ceph ${CEPH_RELEASE}: https://github.com/ceph/ceph/tree/v${CEPH_RELEASE}

Built with https://github.com/JSYoo5B/ceph-testcontainers-images (distros/alpine-$branch).
NOTICE
