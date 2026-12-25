# check=skip=InvalidDefaultArgInFrom
# A source image with the user's own files placed over it.
# Build it with: bin/build-source-from-files <source-image> <directory>
ARG SOURCE
FROM alpine:3.24.2@sha256:294b683cb724975bec92580e1e685676bd4b50bda910ddb8c51d4cabeaec77e6 AS supplied
ARG STRIP
RUN apk add --no-cache binutils
COPY --from=files / /supplied/
COPY own-strip.sh /
RUN cd /supplied && find . -type f -exec sha256sum {} + > /sha256sums \
    && if [ -n "$STRIP" ]; then sh /own-strip.sh; fi

FROM ${SOURCE} AS own-files
RUN --network=none --mount=type=bind,from=supplied,target=/mnt --mount=type=bind,from=request,target=/media \
    python3 /media/own-place.py

FROM scratch AS report
COPY --from=own-files /usr/share/ceph-testcontainers/supplied.json /
