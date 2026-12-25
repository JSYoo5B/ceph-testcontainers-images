#!/bin/sh
# Run the install step of a Ceph build into /tmp/out, in the environment where
# Ceph was built. $1 is the CMake of the build, $2 its build directory, and $3
# an install script for named targets, or empty for the complete build.
set -eu
export DESTDIR=/tmp/out HOME=/tmp
if [ ! -x "$1" ]; then
    echo "The environment lacks $1, the CMake of this build. --build-image names the image that Ceph was built in." >&2
    exit 3
fi
if [ -n "$3" ]; then
    "$1" -DCMAKE_INSTALL_DO_STRIP="$4" -P "$3"
elif [ "$4" = 1 ]; then
    "$1" --install "$2" --strip
else
    "$1" --install "$2"
fi
# setup.py of ceph-volume writes the build directory into this list of download
# locations, which only an installation from the build would read.
find /tmp/out -path '*.egg-info/dependency_links.txt' -exec sh -c 'for file; do echo > "$file"; done' sh {} +
# A run path or a script that names the build directory works only here.
find /tmp/out -type f -exec sh -c '
    build=$1; shift
    for file; do
        if readelf -d "$file" 2> /dev/null | grep -E "\((RPATH|RUNPATH)\)" | grep -qF "$build" || grep -IqF "$build" "$file"; then
            echo "${file#/tmp/out}"
        fi
    done' sh "$2" {} + > /tmp/references
