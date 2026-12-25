# Checks

The checks of local images, whoever built them.

- `role_check.py` with `check-runtime.sh` and `mgr_modules.py`: the requirement
  check of a role, for `bin/check-role`.
- `functional/`: the scenarios on real clusters, for `bin/test-roles`.
- `extension_*.py`: the checks and functional tests of the helpers, for
  `bin/check-extension` and `bin/test-extension`.

[Checker](../docs/CHECKING.md) says what a pass means.
