# Source images

One directory for each base OS version, with the Dockerfile that installs Ceph
on it. `bin/build-source <base> <release>` builds a source image with the
package versions of [the catalogue](../catalog/README.md), and
`bin/extract-roles` makes the role images from it. The official Ceph image
already is a source image. `alpine-3.24` is an experiment with one fixed
release and is not published.
