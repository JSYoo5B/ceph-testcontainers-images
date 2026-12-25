# Debian 12 with one Ceph release from Ceph's own package repository.
# Build it with: bin/build-source debian-12 <ceph-version>
FROM debian:bookworm-slim@sha256:3783cc01769c7b2b1b83a5c5ad96c815348e28ed7da68e2e3687004faa906251 AS base

# The same with the user's own packages:
# bin/build-source-from-packages debian-12 <directory>
FROM base AS own-packages
ENV DEBIAN_FRONTEND=noninteractive
COPY own-debs.sh own-packages.py write-deb-sources.sh /usr/local/lib/ceph-testcontainers/
RUN --mount=type=bind,from=packages,target=/packages \
    sh /usr/local/lib/ceph-testcontainers/own-debs.sh python3-distutils python3-bcrypt \
    && python3 /usr/local/lib/ceph-testcontainers/own-packages.py \
    && sh /usr/local/lib/ceph-testcontainers/write-deb-sources.sh

FROM scratch AS report
COPY --from=own-packages /usr/share/ceph-testcontainers/supplied.json /

FROM base AS source
ARG CEPH_RELEASE
ENV DEBIAN_FRONTEND=noninteractive
ADD --chmod=644 --checksum=sha256:46207b03a3645e7d6f83790dc6c0fddb6bd08fd5a21843845cb1f294d96d8c3e \
    https://download.ceph.com/keys/release.asc /etc/apt/keyrings/ceph.asc
# The repository holds one Ceph version, and its MGR module packages that only
# some versions have are installed when it has them.
# python3-distutils and python3-bcrypt are imported by MGR modules of some
# versions whose packages do not depend on them.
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
        python3-distutils python3-bcrypt \
        $(apt-cache pkgnames ceph-mgr- | grep -xE 'ceph-mgr-(mirroring|snap-schedule)') \
    && rm -rf /var/lib/apt/lists/* \
    && ceph --version | grep -F "ceph version ${CEPH_RELEASE} "
COPY write-deb-sources.sh /usr/local/lib/ceph-testcontainers/
RUN sh /usr/local/lib/ceph-testcontainers/write-deb-sources.sh
