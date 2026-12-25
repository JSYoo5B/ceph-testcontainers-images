# Ubuntu 24.04 with one Ceph release from Ceph's own package repository.
# Build it with: bin/build-source ubuntu-24.04 <ceph-version>
FROM ubuntu:24.04@sha256:534baea6a22c03a63003dbc8dbe78fe34bc0d7e595d9a9dc9834884ff530eb55 AS base-amd64
FROM ubuntu:24.04@sha256:534baea6a22c03a63003dbc8dbe78fe34bc0d7e595d9a9dc9834884ff530eb55 AS base-arm64
# Ceph's Ubuntu packages crash with SIGILL in tcmalloc's default stack unwinder
# on some ARM64 hosts (pointer authentication); frame-pointer unwinding avoids
# it. The same setting makes the amd64 daemons crash.
ENV TCMALLOC_STACKTRACE_METHOD=generic_fp

FROM base-${TARGETARCH} AS source
ARG CEPH_RELEASE
ENV DEBIAN_FRONTEND=noninteractive
ADD --chmod=644 --checksum=sha256:46207b03a3645e7d6f83790dc6c0fddb6bd08fd5a21843845cb1f294d96d8c3e \
    https://download.ceph.com/keys/release.asc /etc/apt/keyrings/ceph.asc
# The repository holds one Ceph version, and its MGR module packages that only
# some versions have are installed when it has them.
RUN apt-get update \
    && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends ca-certificates \
    && . /etc/os-release \
    && echo "deb [signed-by=/etc/apt/keyrings/ceph.asc] https://download.ceph.com/debian-${CEPH_RELEASE} ${VERSION_CODENAME} main" \
        > /etc/apt/sources.list.d/ceph.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
        ceph-common ceph-mon ceph-mgr ceph-osd ceph-mds radosgw \
        cephfs-mirror rbd-mirror ceph-immutable-object-cache libradosstriper1 \
        python3-rados python3-rbd python3-cephfs cryptsetup-bin procps \
        $(apt-cache pkgnames ceph-mgr- | grep -xE 'ceph-mgr-(mirroring|snap-schedule)') \
    && rm -rf /var/lib/apt/lists/* \
    && ceph --version | grep -F "ceph version ${CEPH_RELEASE} "
COPY write-deb-sources.sh /usr/local/lib/ceph-testcontainers/
RUN sh /usr/local/lib/ceph-testcontainers/write-deb-sources.sh
