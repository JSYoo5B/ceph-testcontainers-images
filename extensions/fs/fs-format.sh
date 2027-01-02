#!/bin/sh
# Formats one target, or injects one formatter fault (docs/EXTENSIONS.md).
set -u

usage() {
    cat <<'USAGE'
Usage: fs-format [--mode MODE] TYPE TARGET [MKFS-OPTION...]

TYPE    ext4, xfs or btrfs
TARGET  absolute path of an existing block device or regular file
MODE    normal       format the target (default)
        fail-before  fail before the first write to the target
        fail-after   format the target, then fail
        stall        print "fs-format: stalled before write", then wait for a signal

MKFS-OPTION is passed to mkfs.TYPE. An XFS target must read as zeros.

Exit status: 0 formatted, 64 refused request, 70 injected failure, 128+N ended
by signal N, otherwise the status of the command that failed.
USAGE
}

refuse() {
    printf 'fs-format: %s\n' "$1" >&2
    exit 64
}

stage=
running=
cleanup() {
    test -z "$stage" || rm -rf "$stage"
}
interrupted() {
    trap '' HUP INT TERM
    if test -n "$running"; then
        kill -TERM "$!" 2>/dev/null
        wait "$!" 2>/dev/null
    fi
    exit "$1"
}
trap cleanup EXIT
trap 'interrupted 129' HUP
trap 'interrupted 130' INT
trap 'interrupted 143' TERM

# The shell handles a signal only between foreground commands. A background
# command can be stopped at once, and it does not outlive this script.
run() {
    running=1
    "$@" </dev/null &
    wait "$!"
    status=$?
    running=
    return "$status"
}

mode=normal
case "${1-}" in
    --help) usage; exit 0 ;;
    --mode) test $# -ge 2 || refuse "--mode needs a value"; mode=$2; shift 2 ;;
    --mode=*) mode=${1#--mode=}; shift ;;
esac
case "$mode" in
    normal|fail-before|fail-after|stall) ;;
    *) refuse "unknown mode '$mode'; choose normal, fail-before, fail-after or stall" ;;
esac
test $# -ge 2 || refuse "name a filesystem type and a target; see fs-format --help"
type=$1
target=$2
shift 2
case "$type" in
    ext4|xfs|btrfs) ;;
    *) refuse "unknown filesystem type '$type'; choose ext4, xfs or btrfs" ;;
esac
case "$target" in
    /*) ;;
    *) refuse "the target '$target' is not an absolute path" ;;
esac
if test ! -b "$target" && test ! -f "$target"; then
    refuse "the target '$target' is not an existing block device or regular file"
fi

# mkfs.xfs changes the sector size of a block device, which needs a privilege.
# It formats a sparse file instead, and dd copies that file to the target.
if test "$type" = xfs; then
    if test -b "$target"; then
        size=$(blockdev --getsize64 "$target") || exit
        sector=$(blockdev --getss "$target") || exit
    else
        size=$(stat -L -c %s "$target") || exit
        sector=512
    fi
    # dd skips the zeros of the sparse file, so old data would stay there.
    run cmp -s -n "$size" "$target" /dev/zero
    case $? in
        0) ;;
        1) refuse "the XFS target '$target' is not blank" ;;
        *) printf 'fs-format: cannot read %s\n' "$target" >&2; exit 1 ;;
    esac
    stage=$(mktemp -d) || exit
    data="file=1,name=$stage/volume,size=$((size / 4096 * 4096))"
    run mkfs.xfs "$@" -d "$data" || exit
    # The kernel mounts no XFS whose sectors are smaller than those of its
    # device, which mkfs.xfs cannot see here. It refuses a second -s size, so a
    # size of the caller that is too small ends here as a failure.
    staged=$(xfs_db -r -f -c 'sb 0' -c 'print sectsize' "$stage/volume") || exit
    if test "${staged##* }" -lt "$sector"; then
        rm "$stage/volume" && run mkfs.xfs "$@" -s "size=$sector" -d "$data" || exit
    fi
fi

case "$mode" in
    fail-before)
        echo "fs-format: injected failure before write" >&2
        exit 70 ;;
    stall)
        echo "fs-format: stalled before write"
        # Short sleeps, so that none is left for long after a SIGKILL.
        while run sleep 1; do :; done
        exit 1 ;;
esac

case "$type" in
    xfs) run dd if="$stage/volume" of="$target" bs=1M conv=sparse,notrunc,fsync ;;
    *) run "mkfs.$type" "$@" "$target" ;;
esac || exit
if test "$mode" = fail-after; then
    echo "fs-format: injected failure after write" >&2
    exit 70
fi
