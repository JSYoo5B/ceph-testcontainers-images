#!/bin/sh
# Image-only probe: no network, capabilities, module input, state or kernel
# queries. It never inserts a module.
# shellcheck disable=SC2329
set -u
failed=0

check() {
    name=$1
    shift
    cli_failure=loading_failure
    if "$@" 2>&1; then
        printf 'CHECK\tpassed\t%s\n' "$name"
    else
        printf 'CHECK\tfailed\t%s\n' "$name"
        case "$name" in
            path:*) kind=missing_executable ;;
            cli:*) kind=$cli_failure ;;
            version:*|python-runtime) kind=loading_failure ;;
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
for utility in sh python3 insmod modinfo insmoder; do
    check "path:$utility" external_command "$utility"
done

version() {
    output=$(insmod --version 2>&1) || { printf '%s\n' "$output"; return 1; }
    output=$(printf '%s\n' "$output" | sed -n 1p)
    case "$output" in
        *kmod*) printf 'VERSION\tkmod\t%s\n' "$output" ;;
        *) printf '%s\n' "$output"; return 1 ;;
    esac
}
check version:kmod version

cli_help() {
    output=$("$1" --help 2>&1) || { printf '%s\n' "$output"; return 1; }
    shift
    missing=
    for required in "$@"; do
        case "$output" in
            *"$required"*) ;;
            *) missing="$missing $required" ;;
        esac
    done
    test -n "$missing" || return 0
    # The tool runs but lacks what its consumers use.
    cli_failure=unsupported_feature
    printf 'help lacks%s\n' "$missing"
    return 1
}
check cli:modinfo cli_help modinfo --field
check cli:insmoder cli_help insmoder check load status verify-restart retire --confirm-engine-kernel

# Without a mounted plan the helper must refuse before any kernel query, with
# the contract's exit status and a machine-readable result.
refuses_missing_input() {
    output=$(insmoder check 2>&1)
    test $? -eq 2 || { printf '%s\n' "$output"; return 1; }
    case "$output" in
        *'"result": "refused"'*'"kind": "invalid_input"'*|*'"kind": "invalid_input"'*'"result": "refused"'*) ;;
        *) printf '%s\n' "$output"; return 1 ;;
    esac
}
check contract:refuses-missing-input refuses_missing_input

check user:root python3 -c 'import os; assert os.geteuid() == 0'
check python-runtime python3 -c '
import argparse, errno, fcntl, gzip, hashlib, json, os, pathlib, platform, re, subprocess, sys, time
'
# The image carries loading tools only.
no_payload() {
    python3 - / <<'PYTHON'
import os
import sys

root = sys.argv[1]
device = os.stat(root).st_dev
pending = [root]
while pending:
    path = pending.pop()
    try:
        entries = os.scandir(path)
    except PermissionError as error:
        # With all capabilities dropped, apt may own private directories.
        if path == root:
            raise
        print(error, file=sys.stderr)
        continue
    with entries:
        for entry in entries:
            if entry.name.endswith(".ko") or ".ko." in entry.name:
                sys.exit("Unexpected module payload: " + entry.path)
            if entry.is_dir(follow_symlinks=False) and entry.stat(follow_symlinks=False).st_dev == device:
                pending.append(entry.path)
PYTHON
}
check payload:none no_payload
no_builder() {
    for tool in gcc cc make ld; do
        ! external_command "$tool" || return 1
    done
}
check builder:none no_builder
printf 'COMPLETE\tinsmoder\n'
exit "$failed"
