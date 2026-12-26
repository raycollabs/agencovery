# Threat model

This page states the trust boundary for `v0.5.0`. The design rules come from the v0.1 plan, sections 1.3, 2.4.3, 2.9, 2.10, 2.11 and 7, and from the phase 2 and 3 module contracts. Review finding m-28 asks for the chain limit below.

## Assets

1. The event log and its hash chain.
2. Intents, receipts and the one accepted result for each effect key.
3. Checkpoint rows, snapshot blobs and workspace digests.
4. Payload bytes and their digests.
5. The budget counter and each reserved maximum.
6. The lease and the generation.

## Who is trusted

1. The store process and the person who can write its files or its database.
2. The worker that holds the current generation, until the lease ends.
3. The blob store, for bytes that match the digest the checkpoint names.
4. An operator who resolves a review. The design records an actor ID. It does not prove who that person is. The requester and the agent principal of the run must not be that actor.

## What the design requires

1. One writer at a time. A write from an old generation is refused.
2. No effect before its intent is stored.
3. One accepted receipt for each effect key.
4. A restore runs when the snapshot digests match the checkpoint. A mismatch ends the run as FAILED. v0.1 does not fall back to an older checkpoint.
5. Restore refuses an absolute path, `..`, a link, a special file and a size past the limit.
6. Each blob and each payload is checked against its digest before use.
7. Each query has a tenant scope. Each write has a fence check. The lease uses the store clock.
8. The adapter session (`adapters.generic:Session`) redacts a request, a result and a note before the write. Refuse mode stops the effect. Redact mode replaces the finding. A secret reaches the log as a handle, not as the value. Direct calls through EffectRunner and ModelCache apply a payload policy before storage.
9. Stored data is JSON. The design does not use pickle and does not eval stored data.
10. Error text does not contain payload text.

## In the code

1. Line 1 (old generation refused): `store.memory:MemoryStore`, `store.sqlite:SqliteStore` and `store.postgres:PostgresStore` refuse writes from an old generation. Tests: `test_stale_generation_cannot_append`, `test_stale_generation_cannot_write_intent`.
2. Line 2 (no effect before its intent) and line 3 (one accepted receipt for each effect key): `engine.effects:EffectRunner` writes the intent before the call and stores one accepted receipt per key. Tests: `test_intent_commits_before_the_call`, `test_receipt_requires_matching_intent`.
3. Lines 4, 5 and 6 (digest checks and safe paths): `snapshot.tar:TarSnapshotter`, `blob.filesystem:FilesystemBlobStore` and `engine.recovery:recover` verify snapshot and payload digests and refuse unsafe paths. Tests: `test_workspace_digest_mismatch_ends_failed`, `test_snapshot_digest_mismatch_fails_restore`, `test_bad_digest_gives_bad_digest_without_value`.
4. Line 7 (tenant scope): a call with another tenant gives `RUN_NOT_FOUND` on single-run reads and writes. Tests: `test_run_methods_refuse_other_tenant`, `test_wrong_tenant_same_as_missing_run`.
5. Line 8 (redaction): `adapters.generic:Session` and `redact.rules:RuleRedactor` redact or refuse secrets before storage. Tests: `test_secret_argument_and_result_are_redacted_in_the_log`, `test_refuse_mode_stops_the_effect_before_the_intent`.
6. Lines 9 and 10 (JSON and error text): stored bodies reject floats and non-JSON types, and a refused call changes no state. Tests: `test_bad_digest_gives_bad_digest_without_value`, `test_refused_write_changes_nothing`.

## What the design does not stop

1. An external effect that runs twice when the target ignores the idempotency key.
2. A crash inside one effect. The effect can finish with no receipt. The safety class then chooses a retry, a probe, or a review.
3. A worker that ignores the fence after the effect has started.
4. Loss of the store. The library does not give high availability of the store.
5. A person who can rewrite the database. The hash chain links each event to the event before it. The digest of event 1 is the digest of the run ID. There is no external anchor. A person who changes an event and recomputes every later digest can make `verify_chain` accept the new bytes. Review finding m-28 records this limit. A change that does not recompute the later digests is the case the chain is meant to show.
6. A secret that the worker prints or sends before the redactor runs.
7. An application NOTE with `app_kind` `engine.superseded`. The store keeps no actor on a NOTE. The fold of the engine accepts such a NOTE and removes the named receipt from the memo. The replay of that key then gives ALREADY_RECORDED and the run stays in RECOVERING. This is a contract v1 item (review finding ENG-2).
8. A model reply that differs after resume. The design records the reply so the open segment can run again. It does not make the model deterministic.
9. Secrets outside the configured rules, direct store writes, old records and application logs remain the responsibility of the host. Restrict access to digests of low-entropy values.
10. A worker of one tenant that claims a run of another tenant. `claim` and `sweep` work on the whole store. A tenant is a scope for reads and writes, not for claims. Run one store for each trust domain.

## Checklist status

The v0.1 plan, section 7, lists eleven security checks. The reviewer runs them on each module. This document does not mark any check as passed.
