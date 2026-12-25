#!/bin/sh
# Run the quick requirement check as root in a disposable container.
# It needs no build metadata or package manager. Python probes run only
# for roles that require the interpreter.
set -u
role=${1:?role required}
shift
# The mgr-modules role takes the requested MGR module names after the role.
# A ROLES record names the roles that need the checks after it. The output of
# a check precedes its CHECK record, so that a failure can be explained.
failed=0
work=/tmp/ceph-image-check-$$

check() {
    name=$1
    shift
    version_failure=loading_failure
    if "$@" 2>&1; then
        printf 'CHECK\tpassed\t%s\n' "$name"
    else
        printf 'CHECK\tfailed\t%s\n' "$name"
        case "$name" in
            path:*|object-class:*|plugins:*) kind=missing_file ;;
            library-load:*|class-load:*) kind=loading_failure ;;
            version:*) kind=$version_failure ;;
            *) kind=quick_failure ;;
        esac
        printf 'FAILURE\t%s\t%s\n' "$kind" "$name"
        failed=1
    fi
}

# test/sleep/sh must also work through Docker exec, outside a shell.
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

printf 'ROLES\tevery role\n'
for utility in sh mkdir cp cat rm test sleep hostname awk; do
    check "path:$utility" external_command "$utility"
done
check shell test -x /bin/sh
if ! mkdir -p "$work"; then
    printf 'CHECK\tfailed\twritable:/tmp\n'
    exit 1
fi
trap 'rm -rf "$work"' EXIT HUP INT TERM

writable() {
    directory=$1
    mkdir -p "$directory" &&
        printf 'ceph-image-check\n' > "$directory/.ceph-image-check-$$" &&
        cp "$directory/.ceph-image-check-$$" "$work/copied" &&
        test "$(cat "$work/copied")" = ceph-image-check &&
        rm "$directory/.ceph-image-check-$$" "$work/copied"
}
for directory in /etc/ceph /var/lib/ceph /var/run/ceph /var/log/ceph /tmp; do
    check "writable:$directory" writable "$directory"
done
# Modules copy their own files into new directories; the path is their choice.
new_directory() {
    writable "/ceph-image-check-$$" && rmdir "/ceph-image-check-$$"
}
check new-directory new_directory
check tmp-sticky test -k /tmp
check hostname-ip /bin/sh -c 'hostname -i | awk "{print \$1}" | { read -r address; test -n "$address"; }'
check sleep-infinity /bin/sh -c '
    sleep infinity >/dev/null 2>&1 &
    sleeper=$!
    sleep 1
    if ! kill -0 "$sleeper" 2>/dev/null; then
        wait "$sleeper" 2>/dev/null
        exit 1
    fi
    kill "$sleeper"
    wait "$sleeper" 2>/dev/null || true
'

core=false
client=false
cache=false
fsmirror=false
osd=false
rgw=false
mds=false
fstools=false
mgr=false
mgrbundle=false
case "$role" in
    essential) core=true; osd=true; mgr=true ;;
    mgr-modules) mgr=true; mgrbundle=true ;;
    client) client=true ;;
    cephfs) mds=true; fsmirror=true; fstools=true ;;
    rbd-aux) cache=true ;;
    rgw) rgw=true ;;
    all) core=true; client=true; cache=true; fsmirror=true; osd=true; rgw=true; mds=true; fstools=true; mgr=true ;;
    *) exit 2 ;;
esac

version() {
    binary=$1
    shift
    external_command "$binary" || { version_failure=missing_file; return 1; }
    "$binary" "$@" --version > "$work/version" 2>&1 || {
        if awk '/^(Must provide |[Uu]sage:)/ {found=1} END {exit !found}' "$work/version"; then
            version_failure=quick_failure
        fi
        cat "$work/version" 2>/dev/null || true
        return 1
    }
    # Python startup diagnostics can precede the version (notably on Alpine).
    # Preserve them in the log, but emit exactly one protocol VERSION record.
    cat "$work/version"
    version_failure=quick_failure
    release=$(awk '/^ceph version / {count++; value=$0} END {if (count != 1) exit 1; print value}' "$work/version") || return 1
    printf 'VERSION\t%s\t%s\n' "$binary" "$release"
}
# The Go kernel owner maps with the CLI and releases through the RBD bus.
# Inspect local help and resolve libc symbols without using any kernel client.
if "$client"; then
    rbd_device_map_help() {
        rbd help device map > "$work/rbd-map-help" &&
            awk 'tolower($1) == "usage:" && $2 == "rbd" && $3 == "device" && $4 == "map" { found=1 }
                 END { exit !found }' "$work/rbd-map-help"
    }
    printf 'ROLES\tclient\n'
    check kernel-client:rbd-device-map rbd_device_map_help
    for symbol in setns mount umount2 sethostname; do
        check "library-load:kernel-client:$symbol" python3 -I -c \
            'import ctypes, sys; getattr(ctypes.CDLL(None, use_errno=True), sys.argv[1])' "$symbol"
    done
fi
# The Go library's RBD immutable object cache lease (rbd.StartImmutableObjectCache)
# runs a shell state machine in the rbd-aux client container. These are the
# tools it runs beyond the basics above, and the GNU forms it relies on. The
# library itself probes RENAME_NOREPLACE on the cache filesystem at Start.
cache_utilities="flock realpath stat sha256sum readlink ln mv dirname cut head tail touch rmdir ls tr find grep"
cache_dir() {
    directory=$work/cache-$1
    rm -rf "$directory" && mkdir "$directory"
}
# A signal sent before a background child has executed its command can be
# taken by the shell code still running in that child. Signal only a process
# whose /proc command line, which the lease also reads, is no longer this
# shell's. It need not read "sleep 30": coreutils-single runs sleep through
# a shebang wrapper of the multi-call binary.
cache_executed() {
    tries=0
    shell=$(tr '\0' ' ' < /proc/$$/cmdline) || return 1
    while seen=$(tr '\0' ' ' < "/proc/$1/cmdline" 2>/dev/null); test -z "$seen" || test "$seen" = "$shell"; do
        test "$tries" -lt 10 || return 1
        sleep 1
        tries=$((tries + 1))
    done
}
# Another holder makes flock -E 75 -w 1 -x give up with 75; once it exits,
# the same lock is taken. Like the lease, every contender locks a read-only
# descriptor of a directory, not a file opened for writing.
cache_flock() {
    cache_dir flock || return 1
    lock=$directory/lock
    mkdir "$lock" || return 1
    (exec 9<"$lock" && flock -x 9 && exec sleep 30) &
    holder=$!
    cache_executed "$holder" || { printf 'the lock holder did not start\n'; kill "$holder" 2>/dev/null; return 1; }
    status=0
    (exec 9<"$lock" && flock -E 75 -w 1 -x 9) || status=$?
    kill "$holder" 2>/dev/null
    wait "$holder" 2>/dev/null
    if test "$status" -ne 75; then
        printf 'flock -E 75 -w 1 -x exited %s while another process held the lock\n' "$status"
        return 1
    fi
    (exec 9<"$lock" && flock -E 75 -w 1 -x 9) || {
        printf 'flock could not take the lock after its holder exited\n'
        return 1
    }
}
cache_realpath() {
    cache_dir realpath || return 1
    test "$(realpath -m -- "$directory/missing/child")" = "$(cd -P "$directory" && pwd)/missing/child"
}
# Identities are device:inode:birth:mode, compared across invocations.
cache_stat() {
    cache_dir stat && : > "$directory/file" || return 1
    short=$(stat -c '%d:%i' "$directory/file") && full=$(stat -c '%d:%i:%w:%f' "$directory/file") || return 1
    case "$full" in "$short":?*:*) ;; *) printf 'stat -c printed [%s]\n' "$full"; return 1 ;; esac
    printf '%s\n' "${full##*:}" | grep -Eqx '[0-9a-f]+' &&
        test "$(stat -c '%d:%i:%w:%f' "$directory/file")" = "$full" &&
        printf '%s' "$full" | sha256sum | grep -Eqx '[0-9a-f]{64}  -' &&
        test "$(printf x | sha256sum)" = '2d711642b726b04401627ca9fbac32f5c8530fb1903cc4db02258717921a4881  -'
}
cache_find() {
    cache_dir find && printf 'ab\n' > "$directory/file" && mkdir "$directory/sub" && : > "$directory/sub/a" || return 1
    test "$(find "$directory" -mindepth 1 -maxdepth 1 -type f -printf '%s\n')" = 3 &&
        test "$(find "$directory" -mindepth 1 ! -name file -print -quit)" != "" &&
        test -z "$(find "$directory/sub" -mindepth 1 ! -name a -print -quit)" &&
        test "$(find "$directory/sub" -mindepth 1 -maxdepth 1 -printf x -quit)" = x &&
        (cd -P "$directory/sub" && find . -mindepth 1 -delete) &&
        test -z "$(ls -A "$directory/sub")"
}
# Hard links, and symbolic links that refuse an existing name. With -T an
# existing directory is a name to refuse, never a place to link into.
cache_links() {
    cache_dir links && : > "$directory/file" && mkdir "$directory/occupied" || return 1
    ln -T "$directory/file" "$directory/hard" && test "$directory/file" -ef "$directory/hard" &&
        ln -sT target "$directory/link" && test "$(readlink "$directory/link")" = target &&
        ! ln -sT other "$directory/link" 2>/dev/null && test "$(readlink "$directory/link")" = target &&
        ! ln -T "$directory/file" "$directory/hard" 2>/dev/null &&
        ! ln -T "$directory/file" "$directory/occupied" 2>/dev/null &&
        ! ln -sT target "$directory/occupied" 2>/dev/null &&
        test -d "$directory/occupied" && ! test -L "$directory/occupied" &&
        test -z "$(ls -A "$directory/occupied")"
}
# mv -nT renames a directory and never replaces an existing one.
cache_rename() {
    cache_dir rename && mkdir "$directory/a" "$directory/b" "$directory/b/inside" || return 1
    mv -nT "$directory/a" "$directory/c" && test -d "$directory/c" && ! test -e "$directory/a" || return 1
    mv -nT "$directory/b" "$directory/c" 2>/dev/null || :
    test -d "$directory/b/inside" && ! test -e "$directory/c/inside" && ! test -e "$directory/c/b"
}
cache_text() {
    cache_dir text && printf '4242:1:2\nmiddle\ndrained\n' > "$directory/file" || return 1
    test "$(head -n 1 "$directory/file" | cut -d: -f1)" = 4242 &&
        test "$(tail -n 1 "$directory/file")" = drained &&
        grep -qx drained "$directory/file" && ! grep -qx drain "$directory/file" &&
        test "$(printf 'a\nb\n' | tr -d '\n')" = ab &&
        test "$(printf 'a\000b' | tr '\0' '\n' | tail -n 1)" = b &&
        test "$(dirname "$directory/file")" = "$directory"
}
cache_directories() {
    cache_dir directories && touch "$directory/file" && test -f "$directory/file" || return 1
    mkdir "$directory/empty" && test -z "$(ls -A "$directory/empty")" &&
        rmdir "$directory/empty" && ! test -e "$directory/empty" &&
        ! rmdir "$directory" 2>/dev/null
}
cache_kill() {
    sleep 30 &
    child=$!
    cache_executed "$child" || { kill "$child" 2>/dev/null; return 1; }
    kill -s TERM "$child" || return 1
    wait "$child"
    test "$?" -gt 128
}
cache_sleep() {
    sleep 0.2
}
cache_mountinfo() {
    test -r /proc/self/mountinfo && awk 'NF >= 10 { n++ } END { exit !n }' /proc/self/mountinfo
}
# Aggregate already checks the union of these paths in cache_utilities.
essential_utilities="grep tr ls mv stat readlink"
rgw_utilities="mv readlink"
if "$core"; then
    printf 'ROLES\tessential\n'
    if ! "$cache"; then
        for utility in $essential_utilities; do check "path:$utility" external_command "$utility"; done
    fi
    check stretch-tempdir /bin/sh -c 'dir=$(mktemp -d "$1/stretch.XXXXXX") && test -d "$dir"' sh "$work"
    check stretch-crush /bin/sh -c '
        printf "device 0 osd.0\ntype 0 osd\n" > "$1/map.txt" &&
        crushtool -c "$1/map.txt" -o "$1/map.bin" &&
        crushtool -d "$1/map.bin" -o "$1/decoded.txt" &&
        grep -q "device 0 osd.0" "$1/decoded.txt"
    ' sh "$work"
    check checkpoint-copy /bin/sh -c '
        printf checkpoint > "$1/checkpoint" &&
        cp -a --sparse=always --reflink=never "$1/checkpoint" "$1/backup" &&
        test "$(cat "$1/backup")" = checkpoint
    ' sh "$work"
    check control-python python3 -I -c 'import ssl, urllib.request'
    check control-stat stat -L -c '%F %t %T %d %i@%z' "$work"
    check mon-list ls -A "$work"
    check mon-cipher /bin/sh -c 'printf "a,b\n" | tr , " " | grep -q -- "a b"'
elif "$rgw"; then
    printf 'ROLES\trgw\n'
    for utility in $rgw_utilities; do check "path:$utility" external_command "$utility"; done
fi
if "$core" || "$rgw"; then
    printf 'ROLES\tessential, rgw\n'
    check runtime-readlink /bin/sh -c 'test -n "$(readlink /proc/self/exe)"'
fi
if "$core" || "$rgw" || "$mgrbundle"; then
    printf 'ROLES\tessential, rgw\n'
    check runtime-move /bin/sh -c ': > "$1/src" && : > "$1/dst" && mv -f "$1/src" "$1/dst"' sh "$work"
fi
if "$mds" || "$rgw"; then
    printf 'ROLES\tcephfs, rgw\n'
    check keyring-move /bin/sh -c '
        printf key > "$1/new" && : > "$1/current" &&
        mv -fT "$1/new" "$1/current" && test "$(cat "$1/current")" = key
    ' sh "$work"
fi
# The command supervisor must observe an exited child while it still owns
# the child's process group. A signal-zero call checks group access without
# sending a signal. The context manager reaps the child after the probe.
if "$core" || "$client" || "$cache" || "$fsmirror" || "$rgw"; then
    printf 'ROLES\tevery role\n'
    check python-supervisor python3 -I - <<'PYTHON'
import os
import subprocess
import sys

with subprocess.Popen([sys.executable, "-c", "pass"], start_new_session=True) as child:
    state = os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOWAIT)
    if (state.si_code != os.CLD_EXITED or state.si_status != 0
            or os.getpgid(child.pid) != child.pid):
        raise RuntimeError("exited child did not retain its own process group")
    os.killpg(child.pid, 0)
PYTHON
fi
if "$core" || "$client" || "$cache" || "$fsmirror" || "$rgw" || "$mgrbundle"; then
    printf 'ROLES\tevery role\n'
    check path:ceph-conf external_command ceph-conf
    binaries="ceph ceph-conf"
    if "$core"; then binaries="$binaries ceph-mon ceph-mgr ceph-authtool monmaptool"; fi
    if "$mgrbundle"; then binaries="$binaries ceph-mgr"; fi
    if "$client" || "$cache"; then binaries="$binaries rados rbd"; fi
    for binary in $binaries; do
        case "$binary" in
            ceph|ceph-conf) printf 'ROLES\tevery role\n' ;;
            rados|rbd) printf 'ROLES\tclient, rbd-aux\n' ;;
            *) printf 'ROLES\tessential\n' ;;
        esac
        check "version:$binary" version "$binary"
    done
    printf 'ROLES\tevery role\n'
    check path:python3 external_command python3
    check python-cli python3 -c 'import rados, ceph_argparse, ceph_daemon'
    if "$client"; then
        printf 'ROLES\tclient\n'
        check python-bindings python3 -c 'import rados, rbd, cephfs, ceph_argparse, ceph_daemon'
    fi
    if "$cache"; then
        printf 'ROLES\trbd-aux\n'
        check python-rbd python3 -c 'import rados,rbd'
    fi
    if "$client"; then
    map_tools_roundtrip() {
        python3 - "$work" <<'MAPTOOLS'
from pathlib import Path
import subprocess
import sys
import tempfile

with tempfile.TemporaryDirectory(dir=sys.argv[1]) as directory:
    root = Path(directory)
    osdmap, exported, text, compiled, restored = (root/name for name in ('osdmap', 'exported', 'crush.txt', 'compiled', 'restored'))
    def run(*args):
        return subprocess.run(args, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, errors='backslashreplace', timeout=30).stdout
    run('osdmaptool', str(osdmap), '--createsimple', '2')
    printed = run('osdmaptool', str(osdmap), '--print')
    assert 'max_osd 2' in printed.splitlines(), 'synthetic OSD map lost its device limit: '+printed
    run('osdmaptool', str(osdmap), '--export-crush', str(exported))
    decoded = run('crushtool', '-d', str(exported))
    assert 'device 0 osd.0' in decoded and 'device 1 osd.1' in decoded, 'CRUSH map lost device identities'
    text.write_text(decoded)
    run('crushtool', '-c', str(text), '-o', str(compiled))
    assert run('crushtool', '-d', str(compiled)) == decoded, 'CRUSH decode/compile differs'
    run('osdmaptool', str(osdmap), '--import-crush', str(compiled))
    run('osdmaptool', str(osdmap), '--export-crush', str(restored))
    assert restored.read_bytes() == compiled.read_bytes(), 'OSD map CRUSH bytes differ'
MAPTOOLS
    }
    printf 'ROLES\tclient\n'
    check path:crushtool external_command crushtool
    check path:osdmaptool external_command osdmaptool
    check map-tools-roundtrip map_tools_roundtrip
    fi
    if "$client" || "$cache"; then
    if "$client"; then
    check path:cryptsetup external_command cryptsetup
    if external_command cryptsetup; then
        check library-load:cryptsetup-executable cryptsetup --version
    fi
    fi
    # Resolve by linker names, not package names or distribution-specific paths.
    python3 - "$role" <<'PY' || failed=1
import ctypes
import ctypes.util
import os
import subprocess
import sys
failed = False
def result(name, passed, kind, detail=''):
    # A diagnostic belongs to the next CHECK record, so print it only here.
    global failed
    if not passed and detail:
        print(detail)
    print('CHECK\t%s\t%s' % ('passed' if passed else 'failed', name))
    if not passed:
        failed = True
        print('FAILURE\t%s\t%s' % (kind, name))
libraries = {
    'rbd': ('librbd.so.1', ('rbd_encryption_format', 'rbd_encryption_load')),
    'cryptsetup': ('libcryptsetup.so.12', ('crypt_init', 'crypt_load', 'crypt_keyslot_change_by_passphrase')),
    'radosstriper': ('libradosstriper.so.1', ('rados_striper_create', 'rados_striper_write',
                                         'rados_striper_read', 'rados_striper_remove')),
}
if sys.argv[1] == 'rbd-aux':
    libraries = {}
for name, (fallback, symbols) in libraries.items():
    # find_library may need ldconfig or a compiler, neither is a role
    # requirement. The loader can resolve the supported ABI directly too.
    soname = ctypes.util.find_library(name) or fallback
    try:
        library = ctypes.CDLL(soname, mode=os.RTLD_NOW)
    except OSError as error:
        missing = str(error).startswith(soname + ': cannot open shared object file')
        result('library-present:' + name, not missing, 'missing_file', str(error))
        if not missing:
            result('library-load:' + name, False, 'loading_failure', str(error))
        continue
    result('library-present:' + name, True, 'missing_file')
    try:
        for symbol in symbols:
            getattr(library, symbol)
    except AttributeError as error:
        result('library-load:' + name, False, 'loading_failure', str(error))
    else:
        result('library-load:' + name, True, 'loading_failure')
# librbd loads a plugin by name from the plugin directory, so the parent
# cache client needs that file and its dependencies, not only librbd.
if sys.argv[1] in ('all','rbd-aux'):
    print('ROLES\trbd-aux')
    lookup_error = ''
    try:
        lookup = subprocess.run(['ceph-conf', '--show-config-value', 'plugin_dir'],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, errors='backslashreplace', check=True)
        plugin_dir = lookup.stdout.strip()
    except (OSError, subprocess.CalledProcessError) as error:
        lookup_error = str(error)
        plugin_dir = ''
    result('config:plugin_dir', bool(plugin_dir), 'quick_failure', lookup_error)
    if plugin_dir:
        plugin = os.path.join(plugin_dir, 'librbd', 'libceph_librbd_parent_cache.so')
        present = os.path.isfile(plugin)
        result('library-present:rbd-parent-cache', present, 'missing_file')
        if present:
            try:
                library = ctypes.CDLL(plugin, mode=os.RTLD_NOW)
                getattr(library, '__ceph_plugin_init')
                getattr(library, '__ceph_plugin_version')
            except (OSError, AttributeError) as error:
                result('library-load:rbd-parent-cache', False, 'loading_failure', str(error))
            else:
                result('library-load:rbd-parent-cache', True, 'loading_failure')
if sys.argv[1] != 'rbd-aux':
    print('ROLES\tclient')
    try:
        import rados, rbd
        assert callable(rbd.Image.encryption_format) and callable(rbd.Image.encryption_load)
        assert callable(rados.WriteOpCtx.execute) and callable(rados.Ioctx.lock_exclusive)
        assert callable(rados.Ioctx.unlock)
    except (ImportError, AttributeError, AssertionError) as error:
        result('python-client-features', False, 'loading_failure', str(error))
    else:
        result('python-client-features', True, 'loading_failure')
    help_output = subprocess.run(['rados', '--help'], stdout=subprocess.PIPE, stderr=subprocess.PIPE, errors='backslashreplace')
    result('rados-striper-option', help_output.returncode == 0 and '--striper' in help_output.stdout,
           'unsupported_feature')
sys.exit(1 if failed else 0)
PY
    fi
    if "$core"; then
    printf 'ROLES\tessential\n'
    check tmp-mode python3 -c 'import os, stat; assert stat.S_IMODE(os.stat("/tmp").st_mode) == 0o1777'
    check keyring ceph-authtool --create-keyring "$work/keyring" --gen-key -n client.admin
    check keyring-read /bin/sh -c 'ceph-authtool "$1" --print-key > /dev/null' check "$work/keyring"
    check monmap monmaptool --create --fsid 9df1f6ea-6047-4d0c-bb3d-408fbef094b4 \
        --addv a '[v2:127.0.0.1:3300,v1:127.0.0.1:6789]' "$work/monmap"
    fi
    if "$mgr"; then
    # The release's always-on modules, volumes, rbd_support, mirroring and
    # snap_schedule, and any requested module, each with its import closure.
    # The static import closure and an isolated module load are both required;
    # the latter substitutes only the MGR's embedded native bindings.
    printf 'ROLES\tessential\n'
    mgr_module_path=$(ceph-mgr --show-config-value mgr_module_path 2>/dev/null)
    mgr_release=$(ceph-mgr --version 2>/dev/null | awk '/^ceph version / {print $3; exit}')
    python3 - "$mgr_module_path" "$mgr_release" "$@" <<'MGR' || failed=1
raise SystemExit('MGR analyzer was not supplied')
MGR
    fi
    binaries=""
    if "$cache"; then binaries="$binaries rbd-mirror ceph-immutable-object-cache"; fi
    if "$fsmirror"; then binaries="$binaries cephfs-mirror"; fi
    for binary in $binaries; do
        case "$binary" in
            cephfs-mirror) printf 'ROLES\tcephfs\n' ;;
            *) printf 'ROLES\trbd-aux\n' ;;
        esac
        check "version:$binary" version "$binary"
    done
    if "$cache"; then
    for utility in $cache_utilities; do
        # The all role checks the tools of its other roles here too.
        case "$utility" in
            mv|readlink) printf 'ROLES\tessential, rbd-aux, rgw\n' ;;
            grep|tr|ls|stat) printf 'ROLES\tessential, rbd-aux\n' ;;
            *) printf 'ROLES\trbd-aux\n' ;;
        esac
        check "path:$utility" external_command "$utility"
    done
    printf 'ROLES\trbd-aux\n'
    check immutable-cache:flock cache_flock
    check immutable-cache:renameat2 python3 -c 'import ctypes; ctypes.CDLL(None).renameat2'
    for form in realpath stat find links rename text directories kill sleep mountinfo; do
        check "immutable-cache:$form" "cache_$form"
    done
    fi
fi

plugins() {
    directory=$1
    pattern=$2
    for library in "$directory/"$pattern; do
        test ! -f "$library" || return 0
    done
    return 1
}
if "$osd"; then
    printf 'ROLES\tessential\n'
    check version:ceph-osd version ceph-osd
    check version:ceph-bluestore-tool version ceph-bluestore-tool
    # Quincy and Reef validate the path and operation before global options.
    check version:ceph-objectstore-tool version ceph-objectstore-tool --data-path "$work/objectstore" --op list
    check version:ceph-kvstore-tool version ceph-kvstore-tool
    # monstore parses a store path and command before its global --version.
    # Version exits before opening this nonexistent store.
    check version:ceph-monstore-tool version ceph-monstore-tool "$work/monstore" get monmap
    class_dir=$(ceph-osd --show-config-value osd_class_dir) || failed=1
    plugin_dir=$(ceph-osd --show-config-value plugin_dir) || failed=1
    class_libc() {
        # Minimal roles need not contain ldd or getconf. Ask the installed ELF
        # interpreter itself; an unknown or ambiguous libc must fail closed.
        libc=
        for loader in /lib/ld-musl-*.so.1 /lib64/ld-musl-*.so.1 \
            /lib/ld-linux*.so.* /lib64/ld-linux*.so.*; do
            test -x "$loader" || continue
            LC_ALL=C "$loader" --version > "$work/libc-version" 2>&1 || :
            detected=$(awk '
                /GNU C Library|GNU libc|GLIBC/ {glibc=1}
                /musl libc/ {musl=1}
                END {if (glibc && !musl) print "glibc";
                     else if (musl && !glibc) print "musl"}' "$work/libc-version")
            test -n "$detected" || return 1
            test -z "$libc" || test "$libc" = "$detected" || return 1
            libc=$detected
        done
        test -n "$libc" || return 1
        printf '%s\n' "$libc"
    }
    class_relocate() {
        library=$1
        case "$library" in /*) ;; *) return 1 ;; esac
        libc=$(class_libc) || return 1
        status=0
        if test "$libc" = glibc; then
            # Like glibc ldd -r: check eager data/function ELF relocation in
            # the OSD export scope, without pre-main C++ constructors. This
            # intentionally does not execute constructors or IFUNC resolvers;
            # actual class methods belong to the functional scenarios.
            LC_ALL=C LD_TRACE_LOADED_OBJECTS=1 LD_WARN=1 LD_BIND_NOW=1 \
                LD_DEBUG= LD_PROFILE= LD_AUDIT= LD_BIND_NOT= \
                LD_PRELOAD="$library" ceph-osd --version \
                > "$work/class-version" 2> "$work/class-error" || status=$?
        elif test "$libc" = musl; then
            # Preserve musl's existing native preload check.
            LC_ALL=C LD_BIND_NOW=1 LD_PRELOAD="$library" ceph-osd --version \
                > "$work/class-version" 2> "$work/class-error" || status=$?
        else
            return 1
        fi
        cat "$work/class-version" "$work/class-error"
        test "$status" -eq 0 || return "$status"
        # Trace warnings (including unresolved symbols) can still exit zero.
        # Require the requested object in the trace: ignored/unsupported trace
        # mode must never turn a successful --version into a passing check.
        awk -v library="$library" -v libc="$libc" '
            BEGIN {failed=0; loaded=0}
            $1 == library && $2 ~ /^\(0x[[:xdigit:]]+\)$/ {loaded=1}
            /cannot be preloaded|cannot open shared object|wrong ELF|invalid ELF|undefined symbol|ERROR: ld.so|Error loading|Error relocating|not found|symbol lookup error|relocation error|unsupported relocation|different size in shared object/ {failed=1}
            END {exit (failed || (libc == "glibc" && !loaded))}
            ' "$work/class-version" "$work/class-error"
    }
    class_load() {
        for library in "$class_dir/libcls_$1.so"*; do
            if test -f "$library"; then
                class_relocate "$library"
                return $?
            fi
        done
        return 1
    }
    for class in rbd rgw cephfs hello lock; do
        check "object-class:$class" plugins "$class_dir" "libcls_$class.so*"
        if plugins "$class_dir" "libcls_$class.so*"; then
            check "class-load:$class" class_load "$class"
        fi
    done
    for group in compressor erasure-code; do
        check "plugins:$group" plugins "$plugin_dir/$group" '*.so*'
    done
fi
if "$rgw"; then
    printf 'ROLES\trgw\n'
    check version:radosgw version radosgw
    check version:radosgw-admin version radosgw-admin
fi
printf 'ROLES\tcephfs\n'
if "$mds"; then
    check version:ceph-mds version ceph-mds
fi
if "$fstools"; then
    check version:cephfs-journal-tool version cephfs-journal-tool
    check version:cephfs-data-scan version cephfs-data-scan
    check version:cephfs-table-tool version cephfs-table-tool
fi
printf 'COMPLETE\t%s\n' "$role"
exit "$failed"
