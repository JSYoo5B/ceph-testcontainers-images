# Extension helpers

One directory for each helper image: tools that the official Ceph image does
not ship, for a feature that a caller selects. `bin/build-extension` builds a
helper, `bin/check-extension` checks its contract and `bin/test-extension` runs
a functional test. [Extension Images](../docs/EXTENSIONS.md) defines the
contracts. `clock-probe` is a retained research helper and is not published.
