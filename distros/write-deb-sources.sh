#!/bin/sh
# Record the installed packages of a Debian or Ubuntu source image with their
# source package and version, so that the image carries its own licenses and
# corresponding-source pointers.
set -eu
directory=${SOURCE_NOTICE_DIR:-/usr/share/ceph-testcontainers}
. "${OS_RELEASE:-/etc/os-release}"
case $ID in
    debian) archive='https://deb.debian.org/debian/ and https://snapshot.debian.org/' ;;
    ubuntu) archive='https://archive.ubuntu.com/ubuntu/ (or ports.ubuntu.com for arm64) and https://snapshot.ubuntu.com/' ;;
    *) echo "No source archive is known for $ID" >&2; exit 1 ;;
esac
mkdir -p "$directory"
{
    printf '# package\tversion\tsource-package\tsource-version\n'
    dpkg-query -W -f='${Package}\t${Version}\t${source:Package}\t${source:Version}\n' | sort
} > "$directory/source-packages.txt"
cat > "$directory/SOURCES.txt" <<NOTICE
Ceph testcontainers $NAME image: licenses and corresponding source

This image is built from unmodified $NAME and Ceph packages listed in
source-packages.txt in this directory, with their source package and version.
Each package keeps its own license; its copyright file is kept under
/usr/share/doc/<package>/copyright.

Corresponding source for a package is its source package:
- Ceph packages: https://download.ceph.com/debian-${CEPH_RELEASE}/ (${VERSION_CODENAME}, deb-src)
  and https://github.com/ceph/ceph
- $NAME packages: $archive
  (apt-get source <source-package>=<source-version>)

Built with https://github.com/JSYoo5B/ceph-testcontainers-images (distros/$ID-$VERSION_ID).
NOTICE
