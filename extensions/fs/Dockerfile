# Formats one ext4, XFS or Btrfs target, or injects a formatter fault. The
# Debian tools stay as they are; only fs-format knows the fault modes. The
# caller owns the target and decides that it may be overwritten.
ARG BASE_IMAGE=debian:bookworm-slim@sha256:3783cc01769c7b2b1b83a5c5ad96c815348e28ed7da68e2e3687004faa906251
ARG BASE_NAME=debian:bookworm-slim

FROM ${BASE_IMAGE}
ARG BASE_NAME
COPY write-sources.sh /usr/local/lib/ceph-testcontainers/write-sources.sh
# The pinned base is upgraded to the distribution's current package updates.
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y \
    && apt-get install -y --no-install-recommends e2fsprogs xfsprogs btrfs-progs \
    && rm -rf /var/lib/apt/lists/* && sh /usr/local/lib/ceph-testcontainers/write-sources.sh
COPY --chmod=0755 fs-format.sh /usr/local/bin/fs-format
LABEL org.opencontainers.image.source="https://github.com/JSYoo5B/ceph-testcontainers-images" \
      org.opencontainers.image.description="ext4, XFS and Btrfs formatting and fault-injection helper; see /usr/share/ceph-testcontainers/SOURCES.txt for licenses and corresponding source" \
      org.opencontainers.image.base.name="${BASE_NAME}" \
      io.ceph-testcontainers.extension="fs" \
      io.ceph-testcontainers.extension.contract="1" \
      io.ceph-testcontainers.source-notice="/usr/share/ceph-testcontainers/SOURCES.txt"
CMD ["sleep", "infinity"]
