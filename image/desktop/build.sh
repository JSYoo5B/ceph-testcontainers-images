#!/bin/sh
# Build against exported VM inputs on a case-sensitive Linux build filesystem.
set -eu
cd /work
test "$(uname -m)" = aarch64
test "$(gcc -dumpfullversion)" = 15.2.0
ld --version | head -1 | grep -F '2.45.1'
test "$(pahole --version)" = v1.30
grep -F 'gcc (Alpine 15.2.0) 15.2.0, GNU ld (GNU Binutils) 2.45.1' inputs/version
test "$(cat inputs/src/kernel-url)" = 'https://git.launchpad.net/~ubuntu-kernel/ubuntu/+source/linux/+git/resolute'
test "$(cat inputs/src/kernel-version)" = Ubuntu-7.0.0-33.33
if ! test -e linux/.ctg-patched; then
    rm -rf linux
    git init linux
    cd linux
    git remote add origin "$(cat ../inputs/src/kernel-url)"
    timeout 300 git -c http.version=HTTP/1.1 fetch --progress --depth 1 origin "refs/tags/$(cat ../inputs/src/kernel-version)"
    git checkout --detach FETCH_HEAD
    test "$(git rev-parse HEAD)" = d6779423febce846dfd3503b42cbf2cfabf2f7fe
    for patch in /work/inputs/src/patches/*.patch; do
        patch --batch --forward --fuzz=0 -p1 < "$patch"
    done
    touch .ctg-patched
else
    cd linux
fi
test "$(git rev-parse HEAD)" = d6779423febce846dfd3503b42cbf2cfabf2f7fe
cp ../inputs/config .config
make LOCALVERSION= olddefconfig
scripts/diffconfig ../inputs/config .config > /work/config-diff
test ! -s /work/config-diff
for symbol in MODULES MODVERSIONS DEBUG_INFO_BTF BLK_DEV_LOOP BLK_DEV_DM NETFS_SUPPORT FSCACHE FS_ENCRYPTION; do
    grep -qx "CONFIG_${symbol}=y" .config
done
grep -qx '# CONFIG_MODULE_UNLOAD is not set' .config
mkdir -p /work/headers
tar -xJf ../inputs/src/kheaders.tar.xz -C /work/headers
python3 /tool/build_manifest.py headers
# A full core build supplies the actual version table; modules_prepare does not.
make LOCALVERSION= -j6 vmlinux modules
test "$(cat include/config/kernel.release)" = "$(cat ../inputs/release)"
cp Module.symvers /work/kernel.symvers
python3 /tool/build_manifest.py baseline
# Only these six additions are permitted. No built-in prerequisite is changed.
for symbol in CEPH_LIB BLK_DEV_RBD CEPH_FS DM_DELAY CRYPTO_KRB5 CRYPTO_KRB5ENC; do
    scripts/config --module "$symbol"
done
make LOCALVERSION= olddefconfig
scripts/diffconfig ../inputs/config .config > /work/config-delta
python3 /tool/build_manifest.py delta
make LOCALVERSION= prepare
python3 /tool/build_manifest.py modules
