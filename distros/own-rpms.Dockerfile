# check=skip=InvalidDefaultArgInFrom
# An official Ceph image with its Ceph packages replaced by the user's own.
# Build it with: bin/build-source-from-packages <official-image> <directory>
ARG SOURCE
FROM ${SOURCE} AS index
RUN dnf install -y createrepo_c && mkdir /index
RUN --mount=type=bind,from=packages,target=/packages \
    createrepo_c --baseurl file:///packages --outputdir /index /packages

FROM ${SOURCE} AS own-packages
COPY own-rpms.sh own-packages.py /usr/local/lib/ceph-testcontainers/
RUN --mount=type=bind,from=packages,target=/packages --mount=type=bind,from=index,source=/index,target=/index \
    sh /usr/local/lib/ceph-testcontainers/own-rpms.sh \
    && python3 /usr/local/lib/ceph-testcontainers/own-packages.py /tmp/replaced \
    && rm /tmp/names /tmp/replaced /tmp/supplied

FROM scratch AS report
COPY --from=own-packages /usr/share/ceph-testcontainers/supplied.json /
