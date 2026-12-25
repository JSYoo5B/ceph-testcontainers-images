#!/bin/sh
# Install Ceph from the .deb files in /packages, and everything else from the
# repositories of the base. The arguments are packages of the base that Ceph
# needs without declaring it.
set -eu
roots="ceph-common ceph-mon ceph-mgr ceph-osd ceph-mds radosgw cephfs-mirror rbd-mirror
    ceph-immutable-object-cache libradosstriper1 python3-rados python3-rbd python3-cephfs"
architecture=$(dpkg --print-architecture)

mkdir /own
ln -s /packages /own/pool
echo 'Label: own-packages' > /own/Release
for file in /packages/*.deb; do
    case $(dpkg-deb -f "$file" Architecture) in
        all | "$architecture") ;;
        *) echo "${file##*/} is not for $architecture" >&2; exit 1 ;;
    esac
    dpkg-deb -f "$file"
    printf 'Filename: ./pool/%s\nSize: %s\nSHA256: %s\n\n' "${file##*/}" "$(stat -c %s "$file")" \
        "$(sha256sum "$file" | cut -d ' ' -f 1)"
done > /own/Packages

missing=
for name in $roots; do
    grep -qx "Package: $name" /own/Packages || missing="$missing $name"
done
if [ -n "$missing" ]; then
    echo "Missing Ceph packages:$missing" >&2
    exit 1
fi

# The base has Ceph packages of its own. A supplied package always wins, and
# own-packages.py refuses a Ceph package that was not supplied.
echo 'deb [trusted=yes] file:/own ./' > /etc/apt/sources.list.d/own.list
printf 'Package: *\nPin: release l=own-packages\nPin-Priority: 1001\n' > /etc/apt/preferences.d/own
apt-get update
apt-get upgrade -y
# shellcheck disable=SC2046,SC2086
apt-get install -y --no-install-recommends ca-certificates cryptsetup-bin procps "$@" $roots \
    $(grep -xE 'Package: ceph-mgr-(mirroring|snap-schedule)' /own/Packages | cut -d ' ' -f 2 | sort -u)
rm -rf /own /etc/apt/sources.list.d/own.list /etc/apt/preferences.d/own /var/lib/apt/lists/*
