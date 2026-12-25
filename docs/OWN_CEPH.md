# Building from your own Ceph

Yes, Ceph that you built yourself can become role images. One command puts your
packages, your installed files or your build directory into a source image, and
[`bin/extract-roles`](DISTRIBUTIONS.md#extracting-the-roles) does the rest. Ceph
has to be compiled already.

| You have | Command | Placed on |
| --- | --- | --- |
| A Ceph build directory | `bin/build-source-from-build` | A source image or an official Ceph image |
| Some built files, or an install tree | `bin/build-source-from-files` | A source image or an official Ceph image |
| `.deb` packages | `bin/build-source-from-packages` | `debian-12`, `ubuntu-22.04` or `ubuntu-24.04` |
| `.rpm` packages | `bin/build-source-from-packages` | An official Ceph image |

Each command prints the name of the new source image, by default
`ceph-source:<base>-<release>-own`, and `Report:` with the JSON file that lists
what you supplied. The images stay local.

## A build directory

```sh
bin/build-source ubuntu-24.04 20.2.6
bin/build-source-from-build ceph-source:ubuntu24.04-20.2.6 ~/ceph/build --target ceph-osd
bin/extract-roles ceph-source:ubuntu24.04-20.2.6-own --role essential
bin/check-role essential ceph-testcontainers:ubuntu24.04-20.2.6-own-essential
```

`--target` installs only the files of that target and can be repeated. Use it
after building one daemon. A target is named by its built file, without `.so` and
what follows: `rados` is the program and `librados` the library `librados.so.2`.

Without `--target` the whole build is installed, which needs a complete build:

```sh
bin/build-source-from-build ceph-source:ubuntu24.04-20.2.6 ~/ceph/build --build-image ceph-build:ubuntu24.04 --leave-out '/*'
bin/extract-roles ceph-source:ubuntu24.04-20.2.6-own
bin/check-role all ceph-testcontainers:ubuntu24.04-20.2.6-own-all
```

`--leave-out '/*'` is for what the source image never had, such as headers,
`ceph-volume` and the dashboard. Run the command without it first to see
[the list](#new-files).

The command runs the install step of the build, `cmake --install`, because files
in `build/bin` load libraries from the build directory. The step runs where Ceph
was built:

- On this machine by default. It needs the CMake of the build, and for a complete
  build also its Python and compiler.
- In an image with `--build-image`, for a Ceph that was built in a container. The
  build directory must be inside the source tree.

Your source and build directory do not change: the step sees them through a
copy-on-write mount. This needs a Docker engine on the same Linux machine.

Configure the build for the paths of the packages. `do_cmake.sh` does not, and
the paths are compiled into the programs. For Debian and Ubuntu:

```sh
cmake -S . -B build -DCMAKE_INSTALL_PREFIX=/usr -DCMAKE_INSTALL_LIBDIR=/usr/lib -DCMAKE_INSTALL_SYSCONFDIR=/etc -DCMAKE_INSTALL_LOCALSTATEDIR=/var
```

An official image needs `/usr/lib64`. Leave the other installation directories,
such as `CMAKE_INSTALL_DATADIR`, at their defaults. A build for other paths, or
made on another base OS or architecture than the source image, is refused with the
reason.

## Files or an install tree

The directory holds each file at its installed path, for example
`my-install-tree/usr/bin/ceph-osd`. With `DESTDIR` set to it,
`cmake --install` makes a complete one.

```sh
bin/build-source-from-files ceph-source:ubuntu24.04-20.2.6 ./my-install-tree --leave-out '/*'
bin/extract-roles ceph-source:ubuntu24.04-20.2.6-own
bin/check-role all ceph-testcontainers:ubuntu24.04-20.2.6-own-all
```

`--leave-out '/*'` leaves out [what the source image never had](#new-files).

Files for another architecture are refused. So are links to nothing and files that
need a shared library, or a version of one, that the source image lacks; the message
names each. Plain files do not declare what they depend on, so nothing is installed for them.
Add such a library to the directory.

## Packages

```sh
bin/build-source-from-packages debian-12 ./my-debs
bin/extract-roles ceph-source:debian12-20.2.6-own
bin/check-role essential ceph-testcontainers:debian12-20.2.6-own-essential
```

```sh
bin/build-source-from-packages quay.io/ceph/ceph:v20.2.6 ./my-rpms
bin/extract-roles ceph-source:official-20.2.6-own
bin/check-role essential ceph-testcontainers:official-20.2.6-own-essential
```

The directory can hold every package of the build; only those that the roles need
are installed. Other dependencies come from the repositories of the base. A Ceph
package that is missing, or has another version than the rest, stops the build
with its name. It is never taken from a public repository.

On an official image your packages replace all of its Ceph packages. The command
prints those that you did not supply, such as `ceph-mgr-dashboard`.

## New files

The extraction chooses files by their package. A file that replaces a packaged one
keeps its place in the roles. A new file belongs to no package, so the command
stops and lists it until you decide:

- `--assign essential,client=/usr/lib/libmine.so.1` gives it to these roles.
- `--leave-out /usr/include` keeps it out of the image, and `--leave-out '/*'`
  every new file that you did not assign.

A path can be a file, a directory or a quoted pattern, and the longest one that
matches a file decides. A source image keeps these roles when you place files over
it again. Python bytecode is ignored, because role images have none.

## When a few files are enough

Ceph programs, `libceph-common` and the plugins depend on each other. A single
patched daemon works when it is built from the version of the source image. For
another version, supply everything: the packages, an install tree or a complete
build.

Debug information is removed from programs and libraries, because it makes them
many times larger. `--keep-debug` keeps it.

## The report

| Field | Contents |
| --- | --- |
| `packages` | Each supplied package with its version, SHA-256 and whether it was installed |
| `packages_removed` | Ceph packages of the official image that you did not supply |
| `files` | Each placed file: `replaced` or `new`, its roles when new, the SHA-256 as supplied and in the image, the build ID of a program or library, and the Ceph version that a program prints |
| `left_out` | New files that you left out |

Every role image has the same list as
`/usr/share/ceph-testcontainers/supplied.json`.
