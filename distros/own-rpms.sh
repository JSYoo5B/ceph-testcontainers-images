#!/bin/sh
# Replace the Ceph packages of an official Ceph image by the .rpm files in
# /packages, which /index describes. Everything else comes from the
# repositories that the image has.
set -eu
roots="ceph-common ceph-base ceph-mon ceph-mgr ceph-osd ceph-mds ceph-radosgw cephfs-mirror rbd-mirror
    ceph-immutable-object-cache libradosstriper1 python3-rados python3-rbd python3-cephfs"
architecture=$(uname -m)

for file in /packages/*.rpm; do
    case $file in *.src.rpm) continue ;; esac
    case $(rpm -qp --nosignature --qf '%{ARCH}' "$file") in
        noarch | "$architecture") ;;
        *) echo "${file##*/} is not for $architecture" >&2; exit 1 ;;
    esac
    rpm -qp --nosignature --qf '%{NAME}\n' "$file"
done > /tmp/names
sort -u /tmp/names > /tmp/supplied

missing=
for name in $roots; do
    grep -qx "$name" /tmp/supplied || missing="$missing $name"
done
if [ -n "$missing" ]; then
    echo "Missing Ceph packages:$missing" >&2
    exit 1
fi

# Install what the image had, as far as it was supplied, and every MGR module.
rpm -qa --qf '%{NAME}\t%{SOURCERPM}\n' | awk -F '\t' '$2 ~ /^ceph-[0-9]/ { print $1 }' | sort > /tmp/replaced
wanted=$({ echo "$roots" | tr -s ' ' '\n'; comm -12 /tmp/replaced /tmp/supplied; grep '^ceph-mgr-' /tmp/supplied || :; } | sort -u)
# shellcheck disable=SC2046
rpm -e --nodeps $(cat /tmp/replaced)
# The image leaves documentation out, and with it Ceph's license.
# shellcheck disable=SC2086
dnf install -y --setopt=tsflags= --setopt=install_weak_deps=False \
    --repofrompath=own,file:///index --setopt=own.gpgcheck=0 --setopt=own.priority=1 $wanted
dnf clean all
