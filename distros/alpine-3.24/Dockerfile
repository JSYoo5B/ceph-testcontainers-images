# Alpine 3.24 with the Ceph release of its stable community repository.
# Build it with: bin/build-source alpine-3.24 <ceph-version>
ARG CEPH_RELEASE
FROM alpine:3.24.2@sha256:294b683cb724975bec92580e1e685676bd4b50bda910ddb8c51d4cabeaec77e6 AS ceph-18
FROM alpine:3.24.2@sha256:294b683cb724975bec92580e1e685676bd4b50bda910ddb8c51d4cabeaec77e6 AS ceph-19
# This branch's Squid loads every MGR module into one interpreter by default, a
# backport under which a CephFS mirroring command can reach another module's
# registry. Restore the separate interpreters that Squid has upstream.
ENV CEPH_ARGS=--mgr-subinterpreter-modules=*

FROM ceph-${CEPH_RELEASE%%.*} AS source
ARG CEPH_RELEASE
# Alpine names its packages after the major version. The immutable object cache
# and the parent cache plugin of librbd are in the parent package, ceph<major>.
# The cache lease needs options of flock and find that busybox lacks.
RUN major=${CEPH_RELEASE%%.*} \
    && printf 'https://dl-cdn.alpinelinux.org/alpine/v3.24/%s\n' main community > /etc/apk/repositories \
    && apk upgrade --no-cache \
    && apk add --no-cache "ceph$major" "ceph$major-radosgw" "ceph$major-utils" \
        "cephfs$major-mirror" "rbd-mirror$major" "libradosstriper$major" \
        ca-certificates coreutils cryptsetup findutils flock procps py3-setuptools \
    && mkdir -p /etc/ceph /var/lib/ceph /var/run/ceph /var/log/ceph \
    && chmod 1777 /tmp \
    && ceph --version | grep -F "ceph version ${CEPH_RELEASE} "
COPY write-apk-sources.sh grow-mirror-stack.py /usr/local/lib/ceph-testcontainers/
RUN sh /usr/local/lib/ceph-testcontainers/write-apk-sources.sh \
    && python3 /usr/local/lib/ceph-testcontainers/grow-mirror-stack.py /usr/bin/cephfs-mirror /usr/share/ceph-testcontainers
