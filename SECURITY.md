# Security policy

## Report a problem

Open a private report: go to the Security tab of this repository and select "Report a vulnerability". If that button is not there, open an issue that asks for a private contact. Do not put details, secrets or customer data in a public issue.

Give the version, the store, the smallest steps that show the problem and the effect.

## Supported versions

The project is pre-alpha. Fixes go to the newest release only.

## Scope

Read `docs/threat-model.md` for the trust boundary. A person who can write to the database is trusted. Agencovery does not give exactly-once effects when the target has no key support.
