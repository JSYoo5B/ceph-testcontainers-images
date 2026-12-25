# Inserts operator-supplied kernel modules and observes residency. The image
# carries loading tools only: no module payload, kernel source or compiler.
# The caller owns the privileged runtime, its input and state volumes, and the
# engine restart that alone removes inserted modules.
ARG BASE_IMAGE=debian:bookworm-slim@sha256:3783cc01769c7b2b1b83a5c5ad96c815348e28ed7da68e2e3687004faa906251
ARG BASE_NAME=debian:bookworm-slim

FROM ${BASE_IMAGE}
ARG BASE_NAME
COPY write-sources.sh /usr/local/lib/ceph-testcontainers/write-sources.sh
# The pinned base is upgraded to the distribution's current package updates.
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y \
    && apt-get install -y --no-install-recommends python3 kmod \
    && rm -rf /var/lib/apt/lists/* && sh /usr/local/lib/ceph-testcontainers/write-sources.sh
COPY --chmod=0755 insmoder.py /usr/local/bin/insmoder
LABEL org.opencontainers.image.source="https://github.com/JSYoo5B/ceph-testcontainers-images" \
      org.opencontainers.image.description="kernel-module insertion helper for operator-supplied modules; see /usr/share/ceph-testcontainers/SOURCES.txt for licenses and corresponding source" \
      org.opencontainers.image.base.name="${BASE_NAME}" \
      io.ceph-testcontainers.extension="insmoder" \
      io.ceph-testcontainers.extension.contract="1" \
      io.ceph-testcontainers.source-notice="/usr/share/ceph-testcontainers/SOURCES.txt"
ENTRYPOINT ["insmoder"]
CMD ["status"]
