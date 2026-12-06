# Release signing

This note is a design only. No publish step runs from this file.

1. Build the wheel with `python -m pip wheel . --no-deps`.
2. Record the SHA-256 digest of that wheel.
3. After the user approves the release, sign that digest with Sigstore keyless signing.
4. Publish to PyPI with GitHub Actions trusted publishing.
5. The publish workflow uses OIDC. It stores no token.
6. This repository has no publish workflow. Add one only after the user approves publication.

Check date: 2026-12-05.

The exact Sigstore command and the PyPI trusted-publisher form are UNVERIFIED in this note.
