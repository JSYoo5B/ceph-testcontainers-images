#!/bin/sh
# Image-only probe: no network, capabilities or host devices. Its targets are
# sparse files of this container.
# shellcheck disable=SC2329
set -u
failed=0

check() {
    name=$1
    shift
    if "$@" 2>&1; then
        printf 'CHECK\tpassed\t%s\n' "$name"
    else
        printf 'CHECK\tfailed\t%s\n' "$name"
        case "$name" in
            path:*) kind=missing_executable ;;
            version:*) kind=loading_failure ;;
            *) kind=quick_failure ;;
        esac
        printf 'FAILURE\t%s\t%s\n' "$kind" "$name"
        failed=1
    fi
}

external_command() {
    (IFS=:
    for directory in $PATH; do
        test -n "$directory" || directory=.
        if test -f "$directory/$1" && test -x "$directory/$1"; then
            return 0
        fi
    done
    return 1)
}
for utility in sh sleep dd blkid mkfs.ext4 dumpe2fs e2fsck resize2fs mkfs.xfs xfs_info xfs_repair xfs_growfs mkfs.btrfs btrfs fs-format; do
    check "path:$utility" external_command "$utility"
done

version() {
    output=$("$2" "$3" 2>&1) || { printf '%s\n' "$output"; return 1; }
    output=$(printf '%s\n' "$output" | sed -n 1p)
    case "$output" in
        *"$4"*) printf 'VERSION\t%s\t%s\n' "$1" "$output" ;;
        *) printf '%s\n' "$output"; return 1 ;;
    esac
}
check version:e2fsprogs version e2fsprogs mkfs.ext4 -V mke2fs
check version:xfsprogs version xfsprogs mkfs.xfs -V mkfs.xfs
check version:btrfs-progs version btrfs-progs mkfs.btrfs -V btrfs-progs
check version:dd version dd dd --version coreutils

work=$(mktemp -d) || exit 1
trap 'rm -rf "$work"' EXIT
# The staging files of fs-format go here, so a leftover shows.
mkdir "$work/tmp"
export TMPDIR="$work/tmp"
uuid=3f2b8a54-6c1d-4e0f-9a77-5d0c2e9b1f46
bytes=$((512 * 1024 * 1024))

fresh() { rm -f "$1" && truncate -s "$bytes" "$1"; }
blank() {
    test "$(stat -c %s "$1")" = "$bytes" && cmp -n "$bytes" "$1" /dev/zero && return 0
    echo "the target was written"
    return 1
}
# The filesystem on the target, whatever the formatter reported.
formatted() {
    found=$(blkid -p -o value -s TYPE "$2") && test "$found" = "$1" || { echo "found type '$found'"; return 1; }
    found=$(blkid -p -o value -s UUID "$2") && test "$found" = "$uuid" || { echo "found UUID '$found'"; return 1; }
    test "$(stat -c %s "$2")" = "$bytes" || { echo "the target size changed"; return 1; }
    case "$1" in
        ext4) e2fsck -f -n "$2" ;;
        xfs) xfs_repair -n -f "$2" ;;
        btrfs) btrfs check --readonly "$2" ;;
    esac >"$work/fsck" 2>&1 || { cat "$work/fsck"; return 1; }
}
no_leftovers() {
    test -z "$(ls -A "$TMPDIR")" && return 0
    echo "fs-format left staging files"
    return 1
}
# format MODE TYPE TARGET: with the options that set the UUID. With launch=exec,
# fs-format replaces the calling subshell and so receives its signals.
launch=
format() {
    case "$2" in
        ext4) set -- "$@" -q -U "$uuid" -E nodiscard ;;
        xfs) set -- "$@" -q -K -m "uuid=$uuid" ;;
        btrfs) set -- "$@" -q -K -U "$uuid" ;;
    esac
    $launch fs-format --mode "$@"
}
exits() {
    expected=$1
    shift
    "$@"
    status=$?
    test "$status" -eq "$expected" && return 0
    echo "exit status $status, not $expected"
    return 1
}

normal() {
    fresh "$work/normal" && exits 0 format normal "$1" "$work/normal" && formatted "$1" "$work/normal" && no_leftovers
}
fail_before() {
    fresh "$work/before" && exits 70 format fail-before "$1" "$work/before" && blank "$work/before" && no_leftovers
}
fail_after() {
    fresh "$work/after" && exits 70 format fail-after "$1" "$work/after" && formatted "$1" "$work/after" && no_leftovers
}
# Another invocation formats its own target while this one waits.
stall() {
    fresh "$work/stall" && fresh "$work/other" || return 1
    (launch="exec"; format stall "$1" "$work/stall") >"$work/signal" 2>&1 &
    pid=$!
    tries=0
    until grep -qx 'fs-format: stalled before write' "$work/signal"; do
        tries=$((tries + 1))
        if test "$tries" -gt 300 || ! kill -0 "$pid" 2>/dev/null; then
            cat "$work/signal"
            echo "no stall signal"
            kill "$pid" 2>/dev/null
            return 1
        fi
        sleep 0.1
    done
    result=0
    exits 0 format normal "$1" "$work/other" && formatted "$1" "$work/other" || result=1
    kill -0 "$pid" 2>/dev/null || { echo "the stall ended by itself"; result=1; }
    kill -TERM "$pid"
    exits 143 wait "$pid" && blank "$work/stall" && no_leftovers || result=1
    # The pattern does not match the command line of grep itself.
    ! grep -l 'fs-forma[t]' /proc/[0-9]*/cmdline 2>/dev/null || { echo "fs-format still runs"; result=1; }
    return "$result"
}
check mode:normal-ext4 normal ext4
check mode:normal-xfs normal xfs
check mode:normal-btrfs normal btrfs
check mode:fail-before-ext4 fail_before ext4
check mode:fail-before-xfs fail_before xfs
check mode:fail-before-btrfs fail_before btrfs
check mode:fail-after-ext4 fail_after ext4
check mode:fail-after-xfs fail_after xfs
check mode:fail-after-btrfs fail_after btrfs
check mode:stall-ext4 stall ext4
check mode:stall-xfs stall xfs
check mode:stall-btrfs stall btrfs

default_mode() {
    fresh "$work/default" && exits 0 fs-format ext4 "$work/default" -q -U "$uuid" && formatted ext4 "$work/default"
}
check mode:default default_mode

unknown_mode() {
    for kind in ext4 xfs btrfs; do
        fresh "$work/unknown" && exits 64 format fail-sometimes "$kind" "$work/unknown" && blank "$work/unknown" || return 1
    done
}
check mode:refuses-unknown unknown_mode

# A write that fails keeps its own status under fail-after. The substitute
# commands fail in place of the write to the target.
real_failure() {
    mkdir -p "$work/failing" || return 1
    for tool in dd mkfs.ext4 mkfs.btrfs; do
        printf '#!/bin/sh\nexit 5\n' >"$work/failing/$tool" && chmod 0755 "$work/failing/$tool" || return 1
    done
    for kind in ext4 xfs btrfs; do
        fresh "$work/real" || return 1
        (PATH="$work/failing:$PATH" && exits 5 format fail-after "$kind" "$work/real") && no_leftovers || return 1
    done
}
check mode:fail-after-keeps-a-real-failure real_failure

# The sparse copy would leave old data in the filesystem.
xfs_not_blank() {
    fresh "$work/used" && printf data | dd of="$work/used" bs=1 seek=4096 conv=notrunc 2>/dev/null || return 1
    cp --sparse=always "$work/used" "$work/before-refusal" || return 1
    exits 64 format normal xfs "$work/used" && cmp "$work/used" "$work/before-refusal"
}
check xfs:refuses-a-used-target xfs_not_blank

grow_ext4() {
    fresh "$work/grow" && mkfs.ext4 -q -b 4096 "$work/grow" 65536 && e2fsck -f -n "$work/grow" >/dev/null 2>&1 || return 1
    resize2fs "$work/grow" && dumpe2fs -h "$work/grow" 2>/dev/null | grep -q '^Block count: *131072$'
}
check tools:grow-ext4 grow_ext4
inspect_xfs() {
    fresh "$work/inspect" && mkfs.xfs -q "$work/inspect" && xfs_info "$work/inspect" | grep -q 'blocks=131072'
}
check tools:inspect-xfs inspect_xfs
inspect_btrfs() {
    fresh "$work/inspect" && mkfs.btrfs -q "$work/inspect" \
        && btrfs inspect-internal dump-super "$work/inspect" | grep -q "^total_bytes.*$bytes"
}
check tools:inspect-btrfs inspect_btrfs
printf 'COMPLETE\tfs\n'
exit "$failed"
