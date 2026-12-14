# Version policy

Status: phase 2 draft. The project uses semantic versioning from version 1.0. Before 1.0, a minor version or a release candidate (for example 0.3.0rc8) can break the API. A patch version does not. The CHANGELOG lists each break under "Changed" or "Removed".

## Rules

1. The version number has the form MAJOR.MINOR.PATCH.
2. A change in a name listed in `docs/api.md` is an API change.
3. Before 1.0, each API change goes in the CHANGELOG under the heading "Changed" or "Removed".
4. The run log format has a version. A change in the event kinds, the body keys or the digest rules needs a new contract tag. The tags so far are `agc-contract-v0`, `agc-contract-v1` and `agc-contract-v2`.
5. A new version reads every log that an older version in the same line wrote. A new version can refuse a log that it cannot read, with a typed error. It never reads such a log in a wrong way.
6. A database migration only goes forward. A migration is safe to apply two times. The migration number is part of the store contract.
7. An optional extra (`postgres`, `mcp`, `langgraph`, `deepagents`) can pin another range of its package in a minor version. The range change goes in the CHANGELOG.
8. The supported Python versions are 3.11 to 3.13. The supported PostgreSQL versions are 15 to 17. A change of these lists is a minor change.
9. A security fix can ship in a patch version with a short note in the CHANGELOG.

## Release steps (each needs the user)

1. The reviewer passes the release candidate with executed checks.
2. The user approves the version number and the tag.
3. The tag is made on the clean history only.
