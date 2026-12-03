# syntax=docker/dockerfile:1
FROM alpine:3.24.2 AS builder
RUN apk add --no-cache build-base bash bc bison flex elfutils-dev openssl-dev openssl \
    perl python3 pahole git patch xz cpio rsync kmod linux-headers
COPY --from=inputs / /exported-inputs/
COPY build.sh build_manifest.py contract.py /tool/
ARG INPUT_REVISION
RUN --mount=type=cache,id=ctg-desktop-${INPUT_REVISION},target=/work,sharing=locked \
    mkdir -p /work/inputs && cp -a /exported-inputs/. /work/inputs/ && timeout 2400 sh /tool/build.sh && \
    mkdir -p /output && cp -a /work/result /work/source.tar.gz /work/linux/COPYING /work/linux/LICENSES /output/

FROM alpine:3.24.2 AS runtime
RUN apk add --no-cache python3 kmod binutils util-linux && \
    mkdir -p /usr/share/ceph-testcontainers && \
    apk info -v > /usr/share/ceph-testcontainers/packages.txt
COPY runtime.py contract.py /usr/local/lib/ctg-modules/
COPY --from=builder /output/COPYING /usr/share/ceph-testcontainers/COPYING
COPY --from=builder /output/LICENSES/ /usr/share/ceph-testcontainers/LICENSES/
ENTRYPOINT ["python3", "/usr/local/lib/ctg-modules/runtime.py"]

FROM runtime AS dm-delay
COPY --from=builder /output/result/dm-delay/ /opt/ctg-modules/

FROM runtime AS krbd
COPY --from=builder /output/result/krbd/ /opt/ctg-modules/

FROM runtime AS cephfs
COPY --from=builder /output/result/cephfs/ /opt/ctg-modules/

FROM scratch AS sources
COPY --from=builder /output/source.tar.gz /source.tar.gz
