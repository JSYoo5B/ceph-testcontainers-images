# Installed Ceph source runtime for the dependency-based role assembler.
# Release-specific inputs come from catalog/releases.py.
# Final role images are produced by roles/extract.py.
ARG BASE_IMAGE=ubuntu:22.04@sha256:5ec03bb3441e8b0bf3b4f9cd4629a1ae763010dc3035bb8da3ae6cf026486401
ARG BASE_NAME=ubuntu:22.04

# Ceph's Ubuntu packages (first seen on Noble) crash with SIGILL in tcmalloc's default stack unwinder on
# some ARM64 hosts (pointer authentication); frame-pointer unwinding avoids it.
# The same setting makes the amd64 daemons crash, so it is set for arm64 only.
FROM ${BASE_IMAGE} AS base-amd64
FROM ${BASE_IMAGE} AS base-arm64
ENV TCMALLOC_STACKTRACE_METHOD=generic_fp

FROM base-${TARGETARCH} AS common
ARG BASE_NAME
ARG CEPH_RELEASE=20.2.3
ARG CEPH_SUITE=jammy
ARG CEPH_PACKAGE_VERSION=20.2.3-1jammy
ARG CEPH_MGR_PACKAGES=
ENV CEPH_MGR_PACKAGES=${CEPH_MGR_PACKAGES}
ENV CEPH_RELEASE=${CEPH_RELEASE} CEPH_SUITE=${CEPH_SUITE} CEPH_PACKAGE_VERSION=${CEPH_PACKAGE_VERSION} \
    DEBIAN_FRONTEND=noninteractive
ADD --chmod=644 --checksum=sha256:46207b03a3645e7d6f83790dc6c0fddb6bd08fd5a21843845cb1f294d96d8c3e \
    https://download.ceph.com/keys/release.asc /etc/apt/keyrings/ceph.asc
COPY write-sources.sh /usr/local/lib/ceph-testcontainers/write-sources.sh
# The pinned base is upgraded to the distribution's current package updates
# before the Ceph repository is added.
RUN apt-get update \
    && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends ca-certificates \
    && echo "deb [signed-by=/etc/apt/keyrings/ceph.asc] https://download.ceph.com/debian-${CEPH_RELEASE} ${CEPH_SUITE} main" \
        > /etc/apt/sources.list.d/ceph.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends "ceph-common=${CEPH_PACKAGE_VERSION}" \
        "python3-rados=${CEPH_PACKAGE_VERSION}" "python3-rbd=${CEPH_PACKAGE_VERSION}" \
        "python3-cephfs=${CEPH_PACKAGE_VERSION}" \
    && rm -rf /var/lib/apt/lists/*
LABEL org.opencontainers.image.source="https://github.com/JSYoo5B/ceph-testcontainers-images" \
      org.opencontainers.image.description="Ceph role image built on Ubuntu from Ceph packages; see /usr/share/ceph-testcontainers/SOURCES.txt for licenses and corresponding source" \
      org.opencontainers.image.base.name="${BASE_NAME}" \
      io.ceph-testcontainers.source-notice="/usr/share/ceph-testcontainers/SOURCES.txt"

FROM common AS all
RUN apt-get update && apt-get install -y --no-install-recommends "ceph-mon=${CEPH_PACKAGE_VERSION}" \
        "ceph-mgr=${CEPH_PACKAGE_VERSION}" ${CEPH_MGR_PACKAGES} "rbd-mirror=${CEPH_PACKAGE_VERSION}" \
        "cephfs-mirror=${CEPH_PACKAGE_VERSION}" "ceph-osd=${CEPH_PACKAGE_VERSION}" \
        "ceph-immutable-object-cache=${CEPH_PACKAGE_VERSION}" \
        "radosgw=${CEPH_PACKAGE_VERSION}" "ceph-mds=${CEPH_PACKAGE_VERSION}" cryptsetup-bin procps \
        "libradosstriper1=${CEPH_PACKAGE_VERSION}" \
    && rm -rf /var/lib/apt/lists/* && sh /usr/local/lib/ceph-testcontainers/write-sources.sh
LABEL io.ceph-testcontainers.role="all"
