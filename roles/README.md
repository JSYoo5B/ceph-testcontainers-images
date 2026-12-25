# Role images

`contract.py` defines what each role contains. `extract.py` runs on the host
for `bin/extract-roles`; it copies the other modules into a container of the
source image, where they select the packages and files of each role and write
the image layers. They run there as plain scripts, so they import each other
without the package name. [Requirements](../docs/IMAGE_REQUIREMENTS.md)
says what each role must contain.
