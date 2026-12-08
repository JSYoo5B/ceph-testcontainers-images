#!/bin/sh
# Quick check of the image requirements. No build metadata, package manager or
# Python probes run only in roles that provide the interpreter. Run only in a disposable container as root.
set -u
role=${1:?role required}
shift
# The mgr-modules role takes the requested MGR module names after the role.
failed=0
work=/tmp/ceph-image-check-$$

check() {
    name=$1
    shift
    if "$@"; then
        printf 'CHECK\tpassed\t%s\n' "$name"
    else
        printf 'CHECK\tfailed\t%s\n' "$name"
        case "$name" in
            path:*|object-class:*) kind=missing_file ;;
            library-load:*|class-load:*|version:*) kind=loading_failure ;;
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
    external_command "$binary" && "$binary" "$@" --version > "$work/version" 2>&1 || {
        cat "$work/version" 2>/dev/null || true
        return 1
    }
    # Python startup diagnostics can precede the version (notably on Alpine).
    # Preserve them in the log, but emit exactly one protocol VERSION record.
    cat "$work/version"
    release=$(awk '/^ceph version / {count++; value=$0} END {if (count != 1) exit 1; print value}' "$work/version") || return 1
    printf 'VERSION\t%s\t%s\n' "$binary" "$release"
}
# pgrep -f reports exactly a live process found by its command line, and
# nothing once that process has exited and been reaped.
pgrep_inspection() {
    sentinel=ceph-image-check-pgrep-$$
    rm -f "$work/pgrep-ready"
    python3 -c 'import sys, time; open(sys.argv[1], "w").close(); time.sleep(60)' \
        "$work/pgrep-ready" "$sentinel" &
    child=$!
    tries=0
    while ! test -e "$work/pgrep-ready" && test "$tries" -lt 10; do
        sleep 1
        tries=$((tries + 1))
    done
    found=$(pgrep -f -- "$sentinel")
    status=$?
    kill "$child" 2>/dev/null
    wait "$child" 2>/dev/null
    if test "$status" -ne 0 || test "$found" != "$child"; then
        printf 'pgrep -f found [%s] with exit %s while process %s ran\n' "$found" "$status" "$child"
        return 1
    fi
    found=$(pgrep -f -- "$sentinel")
    status=$?
    if test "$status" -ne 1 || test -n "$found"; then
        printf 'pgrep -f found [%s] with exit %s after process %s exited\n' "$found" "$status" "$child"
        return 1
    fi
}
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
# The command supervisor must observe an exited child while it still owns
# the child's process group. A signal-zero call checks group access without
# sending a signal. The context manager reaps the child after the probe.
if "$cache" || "$fsmirror" || "$rgw"; then
    check python-supervisor python3 - <<'PYTHON'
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
    binaries="ceph"
    if "$core"; then binaries="$binaries ceph-mon ceph-mgr ceph-authtool monmaptool"; fi
    if "$mgrbundle"; then binaries="$binaries ceph-mgr"; fi
    if "$client" || "$cache"; then binaries="$binaries rados rbd"; fi
    for binary in $binaries; do
        check "version:$binary" version "$binary"
    done
    check path:python3 external_command python3
    check python-cli python3 -c 'import rados, ceph_argparse, ceph_daemon'
    if "$client"; then
        check python-bindings python3 -c 'import rados, rbd, cephfs, ceph_argparse, ceph_daemon'
    fi
    if "$cache"; then check python-rbd python3 -c 'import rados,rbd'; fi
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
        return subprocess.run(args, check=True, capture_output=True, text=True, errors='backslashreplace', timeout=30).stdout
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
    check path:pgrep external_command pgrep
    if external_command pgrep; then
        check process-inspection:pgrep pgrep_inspection
    fi
    # Resolve by linker names, not package names or distribution-specific paths.
    python3 - "$role" <<'PY' || failed=1
import ctypes
import ctypes.util
import os
import subprocess
import sys
failed = False
def result(name, passed, kind):
    global failed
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
        print(str(error))
        missing = str(error).startswith(soname + ': cannot open shared object file')
        result('library-present:' + name, not missing, 'missing_file')
        if not missing:
            result('library-load:' + name, False, 'loading_failure')
        continue
    result('library-present:' + name, True, 'missing_file')
    try:
        for symbol in symbols:
            getattr(library, symbol)
    except AttributeError as error:
        print(str(error))
        result('library-load:' + name, False, 'loading_failure')
    else:
        result('library-load:' + name, True, 'loading_failure')
# librbd loads a plugin by name from the plugin directory, so the parent
# cache client needs that file and its dependencies, not only librbd.
if sys.argv[1] in ('all','rbd-aux'):
    config_program = 'ceph-conf' if sys.argv[1] == 'rbd-aux' else 'ceph-mgr'
    plugin_dir = subprocess.run([config_program, '--show-config-value', 'plugin_dir'],
                                capture_output=True, text=True, errors='backslashreplace').stdout.strip()
    plugin = os.path.join(plugin_dir, 'librbd', 'libceph_librbd_parent_cache.so')
    present = bool(plugin_dir) and os.path.isfile(plugin)
    result('library-present:rbd-parent-cache', present, 'missing_file')
    if present:
        try:
            library = ctypes.CDLL(plugin, mode=os.RTLD_NOW)
            getattr(library, '__ceph_plugin_init')
            getattr(library, '__ceph_plugin_version')
        except (OSError, AttributeError) as error:
            print(str(error))
            result('library-load:rbd-parent-cache', False, 'loading_failure')
        else:
            result('library-load:rbd-parent-cache', True, 'loading_failure')
if sys.argv[1] != 'rbd-aux':
    try:
        import rados, rbd
        assert callable(rbd.Image.encryption_format) and callable(rbd.Image.encryption_load)
        assert callable(rados.WriteOpCtx.execute) and callable(rados.Ioctx.lock_exclusive)
        assert callable(rados.Ioctx.unlock)
    except (ImportError, AttributeError, AssertionError) as error:
        print(str(error))
        result('python-client-features', False, 'loading_failure')
    else:
        result('python-client-features', True, 'loading_failure')
    help_output = subprocess.run(['rados', '--help'], capture_output=True, text=True, errors='backslashreplace')
    result('rados-striper-option', help_output.returncode == 0 and '--striper' in help_output.stdout,
           'unsupported_feature')
sys.exit(1 if failed else 0)
PY
    fi
    if "$core"; then
    if "$core"; then
        check path:pgrep external_command pgrep
        check process-inspection:pgrep pgrep_inspection
    fi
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
    mgr_module_path=$(ceph-mgr --show-config-value mgr_module_path 2>/dev/null)
    mgr_release=$(ceph-mgr --version 2>/dev/null | awk '/^ceph version / {print $3; exit}')
    python3 - "$mgr_module_path" "$mgr_release" "$@" <<'MGR' || failed=1
import ast
import concurrent.futures
import json
import operator
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading

# Observed with `ceph mgr module ls` on a MON of each catalogued release
# (Squid 19.2.5, Tentacle 20.2.4 and Umbrella 21.2.0), keyed by major release.
ALWAYS_ON = dict.fromkeys(('19', '20', '21'), (
    'balancer', 'crash', 'devicehealth', 'orchestrator', 'pg_autoscaler', 'progress',
    'rbd_support', 'status', 'telemetry', 'volumes'))
BASELINE = ('volumes', 'rbd_support', 'mirroring', 'snap_schedule')
# Files a module needs besides Python, checked only when it is selected.
ASSETS = {'dashboard': ('frontend/dist',)}
# Provided by the embedded MGR interpreter, not by an importable file.
EMBEDDED = {'ceph_module'}
NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_]*\Z')
failed = False


def result(name, passed, kind, detail=''):
    global failed
    if detail:
        print(detail)
    print('CHECK\t%s\t%s' % ('passed' if passed else 'failed', name))
    if not passed:
        failed = True
        print('FAILURE\t%s\t%s' % (kind, name))


# The exceptions a handler must name to catch a failed import: a missing
# module raises ModuleNotFoundError, a missing name ImportError, and an error
# while a found module runs only Exception and BaseException catch.
CATCHES = {'ModuleNotFoundError': {'ModuleNotFoundError', 'ImportError', 'Exception', 'BaseException'},
           'ImportError': {'ImportError', 'Exception', 'BaseException'},
           'SystemExit': {'SystemExit', 'BaseException'}}
TRY = tuple(t for t in (ast.Try, getattr(ast, 'TryStar', None)) if t)
# Calls that end the interpreter: sys.exit raises SystemExit, and os._exit
# and os.abort end the process, which the MGR import does not survive either.
EXITS = {('sys', 'exit'), ('os', '_exit'), ('os', 'abort'), (None, 'exit'), (None, 'quit')}
RERAISE = ''


def catching(kind):
    """The handler names that catch an exception of this name."""
    return CATCHES.get(kind, {kind, 'Exception', 'BaseException'})


def name_of(node):
    if isinstance(node, ast.Call):
        node = node.func
    return getattr(node, 'id', getattr(node, 'attr', None))


def raised(node, handler):
    """The exception a statement unconditionally raises, RERAISE for the
    exception being handled, or None when the statement can complete."""
    if isinstance(node, ast.Raise):
        if node.exc is None or (isinstance(node.exc, ast.Name) and node.exc.id == handler):
            return RERAISE
        return name_of(node.exc) or 'Exception'
    if isinstance(node, ast.Assert):
        # The MGR does not run optimized, so an assert always runs.
        try:
            return None if ast.literal_eval(node.test) else 'AssertionError'
        except ValueError:
            return None
    if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
        func = node.value.func
        owner = func.value.id if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) else None
        return 'SystemExit' if (owner, name_of(func)) in EXITS else None
    if isinstance(node, ast.If):
        body, orelse = gated(node)
        branches = [b for b, skipped in ((node.body, body), (node.orelse, orelse)) if not skipped]
        kinds = [exits(branch, handler) for branch in branches]
        return kinds[0] if kinds and None not in kinds else None
    if isinstance(node, (ast.With, ast.AsyncWith)):
        # A context manager may suppress the exception; contextlib.suppress does.
        if any(name_of(item.context_expr) == 'suppress' for item in node.items):
            return None
        return exits(node.body, handler)
    if isinstance(node, TRY):
        final = exits(node.finalbody, handler)
        if final is not None:
            return final
        kind = exits(node.body, handler)
        if kind is None:
            kind = exits(node.orelse, handler)
        if kind is None:
            return None
        # A handler of the raised exception may complete instead.
        for h in node.handlers:
            if (kind == RERAISE or caught(h) & catching(kind)) and exits(h.body, h.name or handler) is None:
                return None
        return kind
    # return, break and continue complete the import without an exception,
    # and a loop, a match or a nested definition may complete.
    return None


def exits(nodes, handler=None):
    """The exception a block unconditionally raises, as raised() names it,
    or None when the block can complete normally: the first statement that
    cannot complete ends the block."""
    for node in nodes:
        kind = raised(node, handler)
        if kind is not None:
            return kind
    return None


def caught(handler):
    """The exception names a handler catches; a bare except catches any."""
    if handler.type is None:
        return {'BaseException'}
    types = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return {getattr(t, 'id', getattr(t, 'attr', '')) for t in types}


def environ(node):
    """Whether an expression reads the environment (os.environ, os.getenv, or
    the names imported from os)."""
    return any((isinstance(n, ast.Attribute) and n.attr in ('environ', 'getenv')
                and isinstance(n.value, ast.Name) and n.value.id == 'os')
               or (isinstance(n, ast.Name) and n.id in ('environ', 'getenv')) for n in ast.walk(node))


COMPARE = {ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge,
           ast.Eq: operator.eq, ast.NotEq: operator.ne}


def version_gate(test):
    """The value of a `sys.version_info <op> (x, y)` test for this
    interpreter, which is the MGR's, or None for any other test."""
    if not (isinstance(test, ast.Compare) and len(test.ops) == 1 and type(test.ops[0]) in COMPARE):
        return None
    left = test.left
    if not ((isinstance(left, ast.Attribute) and left.attr == 'version_info'
             and isinstance(left.value, ast.Name) and left.value.id == 'sys')
            or (isinstance(left, ast.Name) and left.id == 'version_info')):
        return None
    try:
        bound = ast.literal_eval(test.comparators[0])
    except ValueError:
        return None
    if not (isinstance(bound, tuple) and all(isinstance(part, int) for part in bound)):
        return None
    return COMPARE[type(test.ops[0])](tuple(sys.version_info), bound)


def package_version(node, versions, parsers):
    """A known plain numeric Version argument or literal parser result."""
    if isinstance(node, ast.Name):
        return versions.get(node.id)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in parsers \
            and len(node.args) == 1 and not node.keywords:
        try:
            text = ast.literal_eval(node.args[0])
        except (ValueError, TypeError):
            return None
        if isinstance(text, str) and re.fullmatch(r'[0-9]+(?:\.[0-9]+)*', text):
            return tuple(int(part) for part in text.split('.'))
    return None


def package_version_gate(test, versions, parsers):
    """Compare only observed, unmodified plain Version values. Unknown
    expressions retain both branches of the import closure."""
    if not isinstance(test, ast.Compare) or any(type(op) not in COMPARE for op in test.ops):
        return None
    values = [package_version(item, versions, parsers) for item in [test.left] + test.comparators]
    if any(item is None for item in values):
        return None
    def compare(left, op, right):
        width = max(len(left), len(right))
        return COMPARE[type(op)](left + (0,) * (width-len(left)), right + (0,) * (width-len(right)))
    return all(compare(left, op, right) for left, op, right in zip(values, test.ops, values[1:]))


def gated(node, versions=None, parsers=()):
    """Which branches of an if are type-checking or environment-gated hooks
    (UNITTEST, COVERAGE_ENABLED), or Python-version branches this interpreter
    never takes: (body, orelse)."""
    test = node.test
    taken = package_version_gate(test, versions or {}, parsers)
    if taken is None:
        taken = version_gate(test)
    if taken is not None:
        return not taken, taken
    if (getattr(test, 'id', None) or getattr(test, 'attr', None)) == 'TYPE_CHECKING':
        return True, False
    if isinstance(test, ast.Compare) and len(test.ops) == 1 and environ(test.comparators[0]):
        if isinstance(test.ops[0], ast.In):
            return True, False
        if isinstance(test.ops[0], ast.NotIn):
            return False, True
    if environ(test):
        return True, False
    return False, False


def requirements(path):
    """What a file needs to load, as a tree in statement order: an import
    is an ('external', spec), ('internal', parts, name, shown) or
    ('failure', exception name, report) leaf, a block is ('all', items),
    and a try is ('try', body, handlers, orelse), each handler a
    (caught names, block, ended) triple, ended saying how a handler that
    cannot complete normally ends. finally always runs, so its imports join
    the enclosing block."""
    # The package a relative import starts from: the file's directory, as
    # the MGR imports each module directory as a package.
    package = path.relative_to(root).parts[:-1]

    def ended(handler):
        """How a handler that cannot complete ends, as (exception name or
        RERAISE, report), or None."""
        kind = exits(handler.body, handler.name)
        if kind is None:
            return None
        where = '%s:%d' % (path.relative_to(root), handler.lineno)
        return kind, where + (': the handler re-raises' if kind == RERAISE else ': the handler raises ' + kind)

    tree = ast.parse(path.read_bytes(), str(path))
    observed = VERSION_ARGUMENTS.get(str(path.relative_to(root)), {})
    definitions = [node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
    functions = {node.name: node for node in tree.body if node in definitions}

    def writes(nodes):
        """Names rebound or whose attributes/items can change."""
        found = []
        for stmt in nodes:
            for node in ast.walk(stmt):
                if isinstance(node, (ast.Name, ast.Attribute, ast.Subscript)) and isinstance(node.ctx, (ast.Store, ast.Del)):
                    while isinstance(node, (ast.Attribute, ast.Subscript)):
                        node = node.value
                    if isinstance(node, ast.Name):
                        found.append(node.id)
        return found

    # A parser alias must still mean the imported parser in every scope.
    parsers = {alias.asname or alias.name for node in tree.body if isinstance(node, ast.ImportFrom)
               for alias in node.names if (node.module, alias.name) in
               (('pkg_resources', 'parse_version'), ('packaging.version', 'parse'), ('packaging.version', 'Version'))}
    imports = [alias.asname or alias.name.split('.')[0] for node in ast.walk(tree)
               if isinstance(node, (ast.Import, ast.ImportFrom)) for alias in node.names]
    shadowed = set(writes(tree.body)) | {node.arg for node in ast.walk(tree) if isinstance(node, ast.arg)}
    shadowed.update(node.name for node in definitions)
    shadowed.update(node.name for node in ast.walk(tree) if isinstance(node, ast.ClassDef))
    parsers = {name for name in parsers if name not in shadowed and imports.count(name) == 1}
    observations, parameters, immutable, locals_after = {}, {}, {}, {}
    for node in definitions:
        args = node.args.posonlyargs + node.args.args + node.args.kwonlyargs
        parameters[node.lineno] = [arg.arg for arg in args]
        stored = writes(node.body)
        immutable[node.lineno] = set(parameters[node.lineno])-set(stored)
        facts = observed.get('%d:%s' % (node.lineno, node.name), {})
        observations[node.lineno] = facts
        # A local Version is useful only after its one direct parser
        # assignment; branch-local assignments and later mutations are not
        # resolved. The argument to the parser came from the actual load.
        local = {}
        for stmt in node.body:
            if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name) \
                    and isinstance(stmt.value, ast.Call) and isinstance(stmt.value.func, ast.Name) \
                    and stmt.value.func.id in parsers:
                name = stmt.targets[0].id
                values = facts.get(name, set())
                if stored.count(name) == 1 and len(values) == 1 and None not in values:
                    local[stmt.lineno] = (name, next(iter(values)))
        locals_after[node.lineno] = local
    bindings = {node.lineno: {name: next(iter(values)) for name, values in observations[node.lineno].items()
                             if name in immutable[node.lineno] and len(values) == 1 and None not in values}
                for node in definitions}

    # Same-file helpers can receive an observed version. All syntactic
    # call sites constrain that inference, including module-level and keyword
    # calls; an unknown/mixed input invalidates an observed binding too.
    for _ in range(len(functions) * 2 + 1):
        incoming = {}
        def calls(node, environment):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                return
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in functions:
                target = functions[node.func.id]
                positional = target.args.posonlyargs + target.args.args
                supplied = {arg.arg: value for arg, value in zip(positional, node.args)}
                supplied.update({kw.arg: kw.value for kw in node.keywords if kw.arg is not None})
                unknown = any(isinstance(arg, ast.Starred) for arg in node.args) or any(kw.arg is None for kw in node.keywords)
                for name in parameters[target.lineno]:
                    value = None if unknown or name not in supplied else package_version(supplied[name], environment, parsers)
                    incoming.setdefault((target.lineno, name), set()).add(value)
            for child in ast.iter_child_nodes(node):
                calls(child, environment)
        def body_calls(nodes, environment, local):
            environment = dict(environment)
            for stmt in nodes:
                calls(stmt, environment)
                if stmt.lineno in local:
                    name, value = local[stmt.lineno]
                    environment[name] = value
        body_calls(tree.body, {}, {})
        for function in functions.values():
            body_calls(function.body, bindings[function.lineno], locals_after[function.lineno])
        updated = {line: dict(values) for line, values in bindings.items()}
        for (line, name), values in incoming.items():
            facts = observations[line].get(name, set())
            if name not in immutable[line] or None in values or len(values) != 1 \
                    or (facts and (None in facts or len(facts) != 1 or facts != values)):
                updated[line].pop(name, None)
            elif not facts or facts == values:
                updated[line][name] = next(iter(values))
        if updated == bindings:
            break
        bindings = updated

    def block(nodes, environment=None, local=None):
        items = []
        environment = dict(environment or {})
        for node in nodes:
            visit(node, items, environment)
            if local and node.lineno in local:
                name, value = local[node.lineno]
                environment[name] = value
        return ('all', items)

    def visit(node, out, environment):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.extend(block(node.body, bindings.get(node.lineno, {}), locals_after.get(node.lineno))[1])
            return
        if isinstance(node, TRY):
            out.append(('try', block(node.body, environment),
                        [(caught(h), block(h.body, environment), ended(h)) for h in node.handlers], block(node.orelse, environment)))
            out.extend(block(node.finalbody, environment)[1])
            return
        if isinstance(node, ast.If):
            body, orelse = gated(node, environment, parsers)
            visit(node.test, out, environment)
            if not body:
                out.extend(block(node.body, environment)[1])
            if not orelse:
                out.extend(block(node.orelse, environment)[1])
            return
        if isinstance(node, ast.Import):
            for alias in node.names:
                out.extend(dependency(alias.name, None, 'import ' + alias.name))
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            for alias in node.names:
                out.extend(dependency(node.module, None if alias.name == '*' else alias.name,
                                      shown(node.module, alias.name)))
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                out.append(relative(package, node.level, node.module,
                                    None if alias.name == '*' else alias.name))
        for child in ast.iter_child_nodes(node):
            visit(child, out, environment)

    return block(tree.body)


def sources(root, name):
    """The Python files of an internal name; module test suites are not run."""
    if (root / (name + '.py')).is_file():
        return [root / (name + '.py')]
    def test_file(path):
        parts = path.relative_to(root / name).parts
        return (any(part in ('tests', 'test') for part in parts[:-1])
                or parts[-1].startswith('test_') or parts[-1] == 'conftest.py')
    return sorted(p for p in (root / name).rglob('*.py') if not test_file(p))


def spec(module, name):
    """The probe argument and the reported form of an import."""
    return module + ':' + name if name else module


def internal(top):
    return ((root / (top + '.py')).is_file() or (root / top / '__init__.py').is_file()
            or (root / top / 'module.py').is_file())


def located(parts):
    """Whether an internal dotted path has a file. Internal files cannot be
    imported outside the MGR, so the path is checked on disk (a directory is
    a namespace package)."""
    path = root.joinpath(*parts)
    return (path.with_name(path.name + '.py').is_file() or path.is_dir()
            or any(path.parent.glob(path.name + '.*.so')))


def shown(module, name):
    return 'from %s import %s' % (module, name) if name else 'import ' + module


def relative(package, level, module, name):
    """The leaf of `from .module import name` (level dots) in package,
    resolved as the import statement does. Relative imports stay within
    their top-level name, so the target is internal."""
    written = shown('.' * level + (module or ''), name or '*')
    if not package:
        return ('failure', 'ImportError', '%s: relative import with no parent package' % written)
    if level > len(package):
        return ('failure', 'ImportError', '%s: relative import beyond the top-level package' % written)
    parts = package[:len(package) - level + 1] + tuple(module.split('.') if module else ())
    return ('internal', parts, name, written)


# Names every module has without binding them.
MODULE_NAMES = {'__name__', '__file__', '__doc__', '__package__', '__spec__', '__loader__',
                '__path__', '__builtins__', '__cached__'}


def bound(path, cache={}):
    """The names a module file binds at module level, or None when it may
    bind any name (a star import, a module __getattr__ or globals())."""
    if path in cache:
        return cache[path]
    names = set(MODULE_NAMES)

    def visit(node):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
            # Only a global statement binds module names from a nested scope.
            for inner in ast.walk(node):
                if isinstance(inner, ast.Global):
                    names.update(inner.names)
                elif isinstance(inner, ast.Name) and inner.id == 'globals':
                    names.add(None)
            return
        if isinstance(node, ast.Lambda):
            return
        if isinstance(node, ast.Import):
            names.update(alias.asname or alias.name.split('.')[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            names.update(None if alias.name == '*' else alias.asname or alias.name for alias in node.names)
        elif isinstance(node, ast.Name) and (isinstance(node.ctx, ast.Store) or node.id == 'globals'):
            names.add(node.id if isinstance(node.ctx, ast.Store) else None)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            names.add(node.name)
        for child in ast.iter_child_nodes(node):
            visit(child)

    visit(ast.parse(path.read_bytes(), str(path)))
    cache[path] = None if None in names or '__getattr__' in names else names
    return cache[path]


def provides(parts, name):
    """Whether `from <parts> import name` finds name: a submodule, or a name
    the module binds. A regular package is its __init__.py, a namespace
    package has only submodules, and an extension module is not parsed."""
    if located(parts + (name,)):
        return True
    path = root.joinpath(*parts)
    if (path / '__init__.py').is_file():
        names = bound(path / '__init__.py')
    elif path.with_name(path.name + '.py').is_file():
        names = bound(path.with_name(path.name + '.py'))
    elif path.is_dir():
        return False
    else:
        return True
    return names is None or name in names


def dependency(module, name, written):
    """The leaves of `import module` or `from module import *` (name None)
    or of `from module import name`, written as in the source.
    Dotted imports keep their full path: a present parent package does not
    stand in for a missing submodule."""
    top = module.split('.')[0]
    if top in EMBEDDED:
        return []
    if top in sys.builtin_module_names:
        # A built-in module always loads; its names still count.
        return [('external', spec(module, name))] if module != top or name else []
    if internal(top):
        return [('internal', tuple(module.split('.')), name, written)]
    return [('external', spec(module, name))]


def leaves(node):
    if node[0] == 'all':
        return [leaf for item in node[1] for leaf in leaves(item)]
    if node[0] == 'try':
        return leaves(node[1]) + [leaf for _, h, _ in node[2] for leaf in leaves(h)] + leaves(node[3])
    return [node]


def load(names):
    """Import external dependencies in a clean interpreter, as the MGR does,
    and return each failure by spec as (exception name, report), with the
    report of a crashed probe. `from module import name` passes when name is
    an attribute of module or an importable submodule, as the import
    statement resolves it, and otherwise raises ImportError as it does.
    Imported modules may print anything, in any encoding: the results come
    back as JSON in a file of their own, the probe's stdout is discarded and
    undecodable bytes of its stderr and of failure reports are escaped."""
    if not names:
        return {}, None
    program = ('import importlib, json, os, sys\n'
               'channel = os.fdopen(int(sys.argv[1]), "w")\n'
               'failures = {}\n'
               'for n in sys.argv[2:]:\n'
               '    module, _, name = n.partition(":")\n'
               '    try:\n'
               '        loaded = importlib.import_module(module)\n'
               '        if name and not hasattr(loaded, name):\n'
               '            try:\n'
               '                importlib.import_module(module + "." + name)\n'
               '            except ModuleNotFoundError as e:\n'
               '                if e.name != module + "." + name:\n'
               '                    raise\n'
               '                raise ImportError("cannot import name %r from %r" % (name, module)) from None\n'
               '    except Exception as e:\n'
               '        shown = "from %s import %s" % (module, name) if name else module\n'
               '        report = "%s: %s: %s" % (shown, type(e).__name__, str(e).splitlines()[0] if str(e) else "")\n'
               '        # A message may carry undecodable bytes of a file name.\n'
               '        failures[n] = [type(e).__name__, report.encode("ascii", "backslashreplace").decode()]\n'
               'json.dump({"failures": failures}, channel)\n'
               'channel.close()\n')
    with tempfile.TemporaryFile() as channel:
        output = subprocess.run([sys.executable, '-I', '-c', program, str(channel.fileno())] + sorted(names),
                                cwd='/', stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE, text=True, errors='backslashreplace', timeout=120, pass_fds=(channel.fileno(),))
        channel.seek(0)
        written = channel.read()
    try:
        failures = {name: tuple(failure) for name, failure in json.loads(written)['failures'].items()}
    except (ValueError, KeyError, TypeError, AttributeError):
        failures = {}
        if not output.returncode:
            return failures, ('dependency probe exited 0 without a result: %s' % output.stderr.strip()[-500:])
    crash = None
    if output.returncode:
        crash = 'dependency probe exited %d: %s' % (output.returncode, output.stderr.strip()[-500:])
    return failures, crash


def unique(items):
    seen = set()
    return [item for item in items if not (item in seen or seen.add(item))]


class Closure:
    """The load failures of internal names with their import closures,
    each an ordered list of (exception name, report): the first is the one
    the import raises. A try loads when its body loads and then its else,
    or when the first handler that catches the body's failure loads and
    completes, so a fallback needs one branch that loads, a handler that
    only records a missing optional import needs nothing, and a handler that
    re-raises, raises or exits does not recover the import."""

    def __init__(self, names):
        self.trees, todo, external = {}, list(names), set()
        while todo:
            top = todo.pop()
            if top in self.trees:
                continue
            self.trees[top] = [requirements(path) for path in sources(root, top)]
            for leaf in (leaf for tree in self.trees[top] for leaf in leaves(tree)):
                if leaf[0] == 'external':
                    external.add(leaf[1])
                elif leaf[0] == 'internal':
                    todo.append(leaf[1][0])
        self.loaded, self.crash = load(external)
        # Internal names import each other in cycles: iterate to a fixed point.
        self.failures = dict.fromkeys(self.trees, [])
        for _ in range(len(self.trees) + 1):
            failures = {top: unique(problem for tree in trees for problem in self.evaluate(tree))
                        for top, trees in self.trees.items()}
            if failures == self.failures:
                break
            self.failures = failures

    def evaluate(self, node):
        if node[0] == 'all':
            return [problem for item in node[1] for problem in self.evaluate(item)]
        if node[0] == 'try':
            _, body, handlers, orelse = node
            failed = self.evaluate(body)
            if not failed:
                return self.evaluate(orelse)
            for names, handler, ended in handlers:
                if names & catching(failed[0][0]):
                    fallback = self.evaluate(handler)
                    if ended:
                        # The handler propagates the failure, or raises its own
                        # exception, which an enclosing try may still catch.
                        kind, report = ended
                        return fallback + [(failed[0][0] if kind == RERAISE else kind, report)] + failed
                    return fallback + failed if fallback else []
            return failed
        if node[0] == 'external':
            return [self.loaded[node[1]]] if node[1] in self.loaded else []
        if node[0] == 'failure':
            return [node[1:]]
        _, parts, name, written = node
        # The top-level internal name runs first, then its submodule is found.
        problems = list(self.failures.get(parts[0], ()))
        dotted = '.'.join(parts)
        if not located(parts):
            problems.append(('ModuleNotFoundError', '%s: internal module %s not found under %s'
                             % (written, dotted, root)))
        elif name and not provides(parts, name):
            problems.append(('ImportError', '%s: internal name %s.%s not found under %s'
                             % (written, dotted, name, root)))
        return problems

    def problems(self, name):
        found = sorted(report for _, report in self.failures[name])
        return found + [self.crash] if self.crash else found


# Loads one module as the MGR does: import its package, take the first
# MgrModule subclass it binds, and call that class's can_run(). The embedded
# ceph_module is replaced by a module whose every name is an empty class, so
# only the MGR's native methods are missing; the module is never instantiated.
# A completed load reports the module it loaded and one outcome: "runs",
# "refuses" (can_run() returned false, with the module's reason) or "fails"
# (an error at import or in can_run(), or no MgrModule subclass). An
# interrupt is not caught, so an interrupted load reports nothing.
CAN_RUN = r"""
import importlib, json, os, sys, types
channel = os.fdopen(int(sys.argv[1]), "w")
root, name = sys.argv[2], sys.argv[3]
native = types.ModuleType("ceph_module")
native.__getattr__ = lambda attribute: type(attribute, (), {})
sys.modules["ceph_module"] = native
sys.path.insert(0, root)
versions, unknown = {}, set()
def capture(frame, event, arg):
    if event not in ("call", "return") or not frame.f_code.co_filename.startswith(root + os.sep):
        return
    code = frame.f_code
    if not code.co_name.isidentifier():
        return
    file = os.path.relpath(code.co_filename, root)
    function = "%d:%s" % (code.co_firstlineno, code.co_name)
    names = code.co_varnames[:code.co_argcount + code.co_kwonlyargcount] if event == "call" else frame.f_locals
    for name in names:
        value = frame.f_locals.get(name)
        kind = type(value)
        plain = False
        if kind.__name__ == "Version" and kind.__module__.endswith("packaging.version"):
            try:
                plain = (not value.epoch and value.pre is None and value.post is None and value.dev is None
                         and value.local is None)
            except AttributeError:
                pass  # An argument may be the Version being initialized.
        key = (file, function, name)
        target = versions.get(file, {}).get(function, {})
        if not plain:
            unknown.add(key)
            if name in target and None not in target[name]:
                target[name].append(None)
        else:
            entries = versions.setdefault(file, {}).setdefault(function, {}).setdefault(name, [])
            if key in unknown and None not in entries:
                entries.append(None)
            release = list(value.release)
            if release not in entries:
                entries.append(release)

sys.setprofile(capture)
try:
    base = importlib.import_module("mgr_module").MgrModule
    package = importlib.import_module(name)
    found = [v for v in vars(package).values() if isinstance(v, type) and issubclass(v, base) and v is not base]
    if not found:
        outcome, reason = "fails", "no MgrModule subclass in package %s" % name
    else:
        runs, reason = found[0].can_run() if hasattr(found[0], "can_run") else (True, "")
        outcome, reason = ("runs", "") if runs else ("refuses", str(reason) or "can_run() returned false")
except (Exception, SystemExit) as e:
    outcome, reason = "fails", "%s: %s" % (type(e).__name__, str(e).splitlines()[0] if str(e) else "")
sys.setprofile(None)
json.dump({"module": name, "outcome": outcome, "reason": reason, "versions": versions}, channel)
channel.close()
"""
# The longest a single module may take to load before its probe is
# inconclusive; a slow builder makes the check fail, never pass or exempt.
RUN_TIMEOUT = 120
VERSION_ARGUMENTS = {}
VERSION_LOCK = threading.Lock()


def version_arguments(data):
    """Validate optional observations; malformed evidence is inconclusive."""
    if not isinstance(data, dict):
        return None
    result = {}
    for file, functions in data.items():
        if not isinstance(file, str) or Path(file).is_absolute() or '..' in Path(file).parts or not isinstance(functions, dict):
            return None
        result[file] = {}
        for function, arguments in functions.items():
            if not isinstance(function, str) or not re.fullmatch(r'[1-9][0-9]*:[A-Za-z_]\w*', function) or not isinstance(arguments, dict):
                return None
            result[file][function] = {}
            for name, values in arguments.items():
                if not isinstance(name, str) or not name.isidentifier() or not isinstance(values, list) or not values:
                    return None
                if any(v is not None and (not isinstance(v, list) or not v or any(type(part) is not int or part < 0 for part in v)) for v in values):
                    return None
                result[file][function][name] = {tuple(value) if value is not None else None for value in values}
    return result


def one_line(text):
    """A reason as one printable ASCII line, so no module can forge a line
    of the report."""
    return text.encode('unicode_escape').decode('ascii')


def can_run(name):
    """(outcome, reason) of loading one module. The outcome is the completed
    load's "runs", "refuses" or "fails", or "timeout" or "inconclusive" when
    the load did not complete with a report for this module: a timeout, an
    abnormal exit or a signal, or a missing, malformed or foreign report.
    Each module loads in a clean interpreter of its own, as each MGR module
    runs in its own sub-interpreter, and writes no bytecode into the image."""
    with tempfile.TemporaryFile() as channel:
        try:
            output = subprocess.run([sys.executable, '-I', '-B', '-c', CAN_RUN, str(channel.fileno()), str(root), name],
                                    cwd='/', stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.PIPE, text=True, errors='backslashreplace',
                                    timeout=RUN_TIMEOUT, pass_fds=(channel.fileno(),))
        except subprocess.TimeoutExpired:
            return 'timeout', 'loading the module took more than %d seconds' % RUN_TIMEOUT
        channel.seek(0)
        written = channel.read()
    stderr = output.stderr.strip()[-500:]
    if output.returncode != 0:
        return 'inconclusive', 'the module probe exited %d: %s' % (output.returncode, stderr)
    try:
        report = json.loads(written)
    except ValueError:
        report = None
    if not isinstance(report, dict) or set(report) not in ({'module', 'outcome', 'reason'}, {'module', 'outcome', 'reason', 'versions'}) \
            or not isinstance(report['reason'], str):
        return 'inconclusive', 'the module probe wrote no valid report: %r' % written[:200]
    if report['module'] != name:
        return 'inconclusive', 'the module probe reported %r, not this module' % (report['module'],)
    arguments = version_arguments(report.get('versions', {}))
    if arguments is None:
        return 'inconclusive', 'the module probe wrote invalid version observations'
    outcome = report['outcome']
    if not ((outcome == 'runs' and not report['reason'])
            or (outcome in ('refuses', 'fails') and report['reason'])):
        return 'inconclusive', 'the module probe reported an invalid outcome: %r' % (report,)
    if outcome in ('runs', 'refuses'):
        with VERSION_LOCK:
            for file, functions in arguments.items():
                for function, values in functions.items():
                    target = VERSION_ARGUMENTS.setdefault(file, {}).setdefault(function, {})
                    for name, versions in values.items():
                        target.setdefault(name, set()).update(versions)
    if outcome == 'runs' and not report['reason']:
        return outcome, ''
    if outcome in ('refuses', 'fails') and report['reason']:
        return outcome, report['reason']
    return 'inconclusive', 'the module probe reported an invalid outcome: %r' % (report,)


# How each outcome of a load is reported: whether the check passes, its
# failure kind and its detail. Only "refuses" is the module's own refusal;
# timeout and inconclusive say nothing about the module.
RUN_REPORTS = {
    'runs': (True, 'loading_failure', ''),
    'refuses': (False, 'loading_failure', 'MGR module %s cannot run: %s'),
    'fails': (False, 'loading_failure', 'MGR module %s failed to load: %s'),
    'timeout': (False, 'timeout', 'MGR module %s run probe was inconclusive: %s'),
    'inconclusive': (False, 'checker_failure', 'MGR module %s run probe was inconclusive: %s'),
}


root, release, requested = Path(sys.argv[1]), sys.argv[2], sys.argv[3:]
present = bool(sys.argv[1]) and (root / 'mgr_module.py').is_file()
result('mgr-module-path', present, 'missing_file',
       '' if present else 'mgr_module_path %r has no mgr_module.py' % sys.argv[1])
always_on = ALWAYS_ON.get(release.split('.')[0], None)
result('mgr-baseline-list', always_on is not None, 'quick_failure',
       '' if always_on is not None else 'no recorded always-on MGR modules for release %r' % release)
invalid = [name for name in requested if not NAME.match(name)]
result('mgr-module-names', not invalid, 'quick_failure',
       '' if not invalid else 'invalid MGR module names: ' + ', '.join(invalid))
if present:
    selected = sorted(set(always_on or ()) | set(BASELINE) | {n for n in requested if NAME.match(n)})
    available = [name for name in selected if (root / name / 'module.py').is_file()]
    # Loading first provides version arguments from the module's actual
    # initialization. The static closure remains a separate requirement,
    # including imports inside functions the load never called.
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(8, os.cpu_count() or 1))) as pool:
        runs = dict(zip(available, pool.map(can_run, available)))
    closure = Closure(['mgr_module'] + available)
    problems = closure.problems('mgr_module')
    result('mgr-module-load:mgr_module', not problems, 'loading_failure', '\n'.join(problems))
    loadable = [name for name in available if not problems and not closure.problems(name)]
    for name in selected:
        exists = (root / name / 'module.py').is_file()
        result('mgr-module:' + name, exists, 'missing_file',
               '' if exists else 'MGR module %s has no %s' % (name, root / name / 'module.py'))
        if not exists:
            continue
        problems = closure.problems(name)
        result('mgr-module-load:' + name, not problems, 'loading_failure',
               '\n'.join('MGR module %s dependency %s' % (name, line) for line in problems))
        for asset in ASSETS.get(name, ()):
            path = root / name / asset
            ok = path.is_dir() and any(path.iterdir())
            result('mgr-module-assets:' + name, ok, 'missing_file',
                   '' if ok else 'MGR module %s has no %s' % (name, path))
        if name in loadable:
            outcome, reason = runs[name]
            passed, kind, detail = RUN_REPORTS[outcome]
            result('mgr-module-run:' + name, passed, kind, detail and detail % (name, one_line(reason)))
    if 'cephadm' in requested:
        # The cephadm module reads the executable it deploys at load time.
        option = subprocess.run(['ceph-mgr', '--show-config-value', 'cephadm_path'],
                                capture_output=True, text=True, errors='backslashreplace').stdout.strip()
        ok = bool(option) and os.path.isfile(option) and os.access(option, os.R_OK)
        result('mgr-module-assets:cephadm', ok, 'missing_file',
               '' if ok else 'cephadm_path %r is not a readable file' % option)
sys.exit(1 if failed else 0)
MGR
    fi
    binaries=""
    if "$cache"; then binaries="$binaries rbd-mirror ceph-immutable-object-cache"; fi
    if "$fsmirror"; then binaries="$binaries cephfs-mirror"; fi
    for binary in $binaries; do
        check "version:$binary" version "$binary"
    done
    if "$cache"; then
    for utility in $cache_utilities; do
        check "path:$utility" external_command "$utility"
    done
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
    check version:ceph-osd version ceph-osd
    check version:ceph-bluestore-tool version ceph-bluestore-tool
    check version:ceph-objectstore-tool version ceph-objectstore-tool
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
    check path:readlink external_command readlink
    check version:radosgw version radosgw
    check version:radosgw-admin version radosgw-admin
fi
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
