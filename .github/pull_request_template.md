## Summary

<!-- What changes and why. Link the issue: "Closes #N" only when this pull request completes it, "Refs #N" for a related or partly resolved issue. GitHub closes the issue for any closing keyword next to its number, even in a sentence such as "does not close #N", so write a partial or related link only as "Refs #N". -->

## Affected images

<!-- The Ceph releases, variants, roles or helpers and platforms this changes. "None" for a change that touches no image, such as documentation or CI only. -->

## Registry impact

<!-- Tags that a later publication rewrites or adds, new role or helper repositories that need provisioning, and any requirement removed from an existing tag (which needs a new tag). "None" if nothing is published differently. -->

## Verification

<!-- Keep each kind separate, and name the commit it ran on.
- Host checks: make check, and actionlint for a workflow change. A documentation-only change: the diff review and the affected links.
- Quick requirement check (the publication gate): python3 image/ci.py --scope quick, or /ci run image-quick (requested by the repository owner), with release, variant and platform.
- Functional evidence (optional for publication): python3 image/ci.py --scope full or /ci run image-full, and its functional-summary.json outcome. -->

## Not verified

<!-- Releases, variants, platforms or paths that were not exercised, and why. "None" if everything relevant ran. -->
