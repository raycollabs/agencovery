# Module: model, ports, registry

Status: wave 0 contract. The tag `agc-contract-v0` is not set.

## Parts

| Part | File | Content |
|---|---|---|
| Error codes | `model/errors.py` | `ErrorCode` list and `AgencoveryError`. Each error holds a code and a short detail. The detail never holds payload text. |
| States | `model/states.py` | `RunState`, three state lists, one transition table, `check_transition`. |
| Digests | `model/digest.py` | Canonical JSON, SHA-256, event digest, hash chain start, segment root, effect key. |
| Types | `model/types.py` | Frozen records: `RunView`, `Event`, `EffectRecord`, `CheckpointRecord`, `Claim`, `SecretRef`. Enums: `Decision`, `RedactMode`. |
| Events | `model/events.py` | `EventKind` list for v0.1. |
| Ports | `ports/` | `RunStore`, `BlobStore`, `Snapshotter`, `Redactor`, `Pricer`, `Reconciler`. |
| Registry | `registry.py` | Adapter descriptors, URL scheme selection, no fallback. |

## Rules

1. Canonical JSON refuses floats. Money is a micro-USD integer.
   It also refuses integers outside the signed 64-bit range and nesting deeper than 64 levels.
   It also refuses text with a lone surrogate or U+0000, also in a dict key. Each gives BAD_ARGUMENT.
   A body has at most 64 levels. The body that the caller gives is level 1. The note wrapper and the event envelope do not count.
   Level 65 gives BAD_ARGUMENT before any change. This equals plan 2.17 item 9.
   Keys sort by code point. The text is not normalized.
   Text escapes follow JSON: `\"`, `\\`, `\b`, `\f`, `\n`, `\r`, `\t`, and `\u00xx` with lowercase hex for the other characters below U+0020. Other characters are raw UTF-8. Source for the JSON escapes: https://www.rfc-editor.org/rfc/rfc8259.txt. The lowercase hex rule is a choice of this project.
2. The hash chain starts with the digest of the run ID.
3. A state change outside the transition table raises ILLEGAL_TRANSITION.
4. A durable store never falls back to another store. A failed health check raises STORE_UNAVAILABLE.
5. The effect record and the intent body name the safety class `safety_class`.
6. The Decision values are CHARGED, NOT_CHARGED, HAPPENED, NOT_HAPPENED, HELD_UNKNOWN, CONTINUE and STOP.
7. RedactMode has two values: REFUSE and REDACT. A SecretRef holds the name of a secret. It never holds the value.
8. The state table has the edge RECOVERING to CANCELLED. Plan 4.2 item 2 needs it. It also has the edges RUNNING to PENDING and RECOVERING to PENDING for the sweep.
9. The error code names follow plan 2.17 item 5. The code FLOAT_IN_HASHED_BODY refuses floats. PERMISSION_DENIED and NOT_FOUND replace older names.
10. The enum also holds SNAPSHOT_PATH_INVALID, SCHEMA_VERSION_UNKNOWN, RECOVERY_OFF, OPERATOR_STOP and LEASE_EXPIRED.
11. Argument form rule (plan 2.2, rev-003 B-04). Only `run_id`, `generation` and the `digest` of `get_payload` are positional. `tenant` is the first keyword-only argument. All other arguments are keyword-only, also those with a default.
12. Stored enum text is upper case: `RecoveryPolicy` has ON and OFF. `ProbeResult.status` is a `ProbeStatus`: FOUND, NOT_FOUND or UNKNOWN. Adapter names are `store.memory`, `store.postgres` and `store.sqlite` (plan 2.17 item 11).
13. The registry refuses a duplicate adapter name. It refuses a second adapter for the same port and scheme. A second register call with an equal descriptor changes nothing.

## Freeze scope (rev-004 M-17)

1. Of the six ports, the tag `agc-contract-v0` freezes only `RunStore`, with the model types, enums, digest rules and registry names that it uses. `BlobStore`, `Snapshotter`, `Redactor`, `Pricer` and `Reconciler` are not frozen by this tag. Each of these ports is frozen when the reviewer accepts its phase 1 module.
2. The tag `agc-contract-v0` freezes the expected result of each contract case. The tester can add cases for frozen rules. A changed expected result needs a contract change. The harness protocol, the tamper hooks and the fake clock are not frozen.

## Additions to the plan port list

| Method | Reason |
|---|---|
| `RunStore.health` | The registry needs a health check at start. |
| `RunStore.get_run` | The engine reads the run view. |
| `RunStore.verify_chain` | Plan section 2.17 names it. |
| `RunStore.write_resolved` | The engine writes EFFECT_RESOLVED after an unknown outcome. |
| `RunStore.read_effects` | The engine and the operator read the effect projection (rev-003 M-14). |
| `RunStore.append_engine_event` | The engine writes RESTORED, RESTORE_FAILED and RESUMED. RESUMED moves RECOVERING to RUNNING. |

## Sample

Create a run for tenant T-ACME with request key trade-0042. The store returns the run ID. Claim it as W1. Get generation 1. Let 31 seconds pass. Claim as W2. Get generation 2 and state RECOVERING. A write with generation 1 raises STALE_GENERATION.
