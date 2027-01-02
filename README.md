# ceph-testcontainers-images

This repository publishes Ceph images for integration tests, and has the
commands that build and check them. The images are used by
[ceph-testcontainers-go](https://github.com/JSYoo5B/ceph-testcontainers-go),
which starts the containers and does the whole cluster setup. The images hold
only Ceph and its tools.

## Which image do I need?

| Kind | Use it for | Is there an alternative? |
| --- | --- | --- |
| Official roles | The default. The official Ceph image, made smaller and split by role. | Yes. The official image `quay.io/ceph/ceph` always works in their place. |
| Distribution roles | Compatibility tests of Ceph on another base: the same roles on Debian, Ubuntu or Alpine. | Build them yourself for a base that is not published. |
| Extensions | Features that the official image cannot provide, such as packet delay and packet capture. | No. These features require an extension image. |

Pull only the roles that a test uses:

| Role | Contains |
| --- | --- |
| `essential` | MON, MGR and OSD. Every cluster needs it. |
| `client` | The `ceph`, `rados` and `rbd` commands and the Python bindings |
| `cephfs` | MDS and `cephfs-mirror` |
| `rbd-aux` | `rbd-mirror` and the immutable object cache |
| `rgw` | The RADOS Gateway and `radosgw-admin` |
| `all` | The five roles above in one image |
| `mgr-modules` | MGR with every module of the official image, such as the dashboard |

The extensions are `netem` (network faults), `capture` (packet capture),
`blockio` (block device faults), `fs` (filesystem formatting and its failures),
`clock` (clock offsets) and `insmoder` (insertion of your own kernel modules).

## Published images

Every image is on GHCR and, with the same tags and digests, on Docker Hub under
`docker.io/jsyoo5b`:

```text
ghcr.io/jsyoo5b/ceph-testcontainers-<role>:<variant>-<release>
ghcr.io/jsyoo5b/ceph-testcontainers-<extension>:v<contract>
```

```sh
docker pull ghcr.io/jsyoo5b/ceph-testcontainers-essential:official-20.2.4
docker pull ghcr.io/jsyoo5b/ceph-testcontainers-netem:v1
```

The [catalogue](docs/CATALOGUE.md) lists every release, variant and
architecture. Select images by tag: a corrected build replaces the image under
the same tag and [never loses a component](docs/IMAGE_REQUIREMENTS.md#what-a-tag-guarantees).

### Deprecated combined package

`ghcr.io/jsyoo5b/ceph-testcontainers-images` is deprecated and will be deleted.
It is frozen and receives no release, update or correction. The replacements
are under `ghcr.io/jsyoo5b` and `docker.io/jsyoo5b`:

| Tag of the combined package | Replacement |
| --- | --- |
| `<variant>-<release>-<role>` | `ceph-testcontainers-<role>:<variant>-<release>` |
| `extension-<helper>-v<contract>` | `ceph-testcontainers-<helper>:v<contract>` |
| Either of these with `-linux-<architecture>` | The same replacement with `--platform linux/<architecture>` |
| `<variant>-<release>-control`, `<variant>-<release>-osd` | `ceph-testcontainers-essential:<variant>-<release>` |
| `<variant>-<release>-mds` | `ceph-testcontainers-cephfs:<variant>-<release>` |
| `ci-*` and `buildcache-*` | None. They were never meant for use. |

## Commands

The commands in `bin/` need Python 3.9 or later and Docker Engine 28.1 (API
1.49) or later. Images that they build stay local. Each command has `--help`.

| Command | Purpose |
| --- | --- |
| `bin/list-releases` | Show the Ceph releases and the bases of each |
| `bin/build-source <base> <release>` | Build a source image: a base OS with Ceph installed |
| `bin/build-source-from-packages <base> <directory>` | The same from your own Ceph packages |
| `bin/build-source-from-files <source-image> <directory>` | Place your own built files over a source image |
| `bin/build-source-from-build <source-image> <build-directory>` | The same from a compiled Ceph build directory |
| `bin/extract-roles <source-image>` | Extract the role images from a source image or the official image |
| `bin/check-role <role> <image>` | Check that an image has everything a role needs |
| `bin/test-roles <scenario> <image>...` | Run one functional scenario on a real cluster |
| `bin/build-extension <extension>` | Build an extension image |
| `bin/check-extension <extension> <image>` | Check that an image meets the contract of an extension |
| `bin/test-extension <extension> <test> <image>` | Run one functional test of an extension |

From a source image to a checked role image:

```sh
bin/build-source ubuntu-24.04 20.2.6
bin/extract-roles ceph-source:ubuntu24.04-20.2.6
bin/check-role essential ceph-testcontainers:ubuntu24.04-20.2.6-essential
```

## Documents

| Document | Question |
| --- | --- |
| [Why](docs/WHY.md) | Why do these images exist, and when is the official image enough? |
| [Requirements](docs/IMAGE_REQUIREMENTS.md) | What must each role contain, and which feature needs it? |
| [Checker](docs/CHECKING.md) | How do I check my own image, and what does a pass mean? |
| [Building by distribution](docs/DISTRIBUTIONS.md) | How are source images made and roles extracted? |
| [Building from your own Ceph](docs/OWN_CEPH.md) | How do I make role images from Ceph that I built? |
| [Building extensions](docs/EXTENSIONS.md) | What is each extension for, and what must its image provide? |
| [Catalogue](docs/CATALOGUE.md) | What is published, and what is known to be broken? |
| [Maintaining](docs/MAINTAINING.md) | How do CI and publication work? |
| [Contributing](CONTRIBUTING.md) | How do I report an issue or change this repository? |

## License

The code and documents are under the [MIT License](LICENSE). The images contain
Ceph and distribution packages under their own licenses; see
[Licenses and sources](docs/DISTRIBUTIONS.md#licenses-and-sources) before you
distribute one.
