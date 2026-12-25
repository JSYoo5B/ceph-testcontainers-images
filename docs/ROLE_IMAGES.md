# Building role images

See [Roles](ROLES.md) for the runtime capability boundaries and existing test
mapping, [Image Requirements](IMAGE_REQUIREMENTS.md) for common requirements,
and the [README](../README.md#role-images) for build and review CI commands.

`bin/extract-roles <source-image>` extracts the installed runtime of a source
image into shared layers. The source image is an official Ceph image, an image
of `bin/build-source` or any other image with Ceph installed from rpm, deb or
apk packages; the extraction reads the package format, the base and the Ceph
version from the image itself. An official source also extracts the optional
mgr-modules image: ceph-mgr with every MGR module that the release ships and
their dependency closure ([Roles](ROLES.md#the-mgr-modules-role)). `bin/check-role` checks the
requirements of a role image and `bin/test-roles` runs a functional scenario. CI
extracts each catalogued release from its pinned native child
([Releases](RELEASES.md)). Publication is gated by the image requirement (quick) check; the
functional scenarios run on request and never block it
([Releases](RELEASES.md#building-checking-and-publishing)). Images contain runtime tools; consumers supply bootstrap and lifecycle.
