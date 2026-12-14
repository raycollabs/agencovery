# Threat model

This page states the v0.1 trust boundary. The words come from the v0.1 plan, sections 1.3, 2.4.3, 2.9, 2.10, 2.11 and 7. Review finding m-28 asks for the chain limit below. The code at tag `agc-contract-v0` holds the model, the ports and `store.memory:MemoryStore`. Each line below says if the code shows it.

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
8. The engine redacts a request, a result and a note before the write. Refuse mode stops the effect. Redact mode replaces the finding. A secret reaches the log as a handle, not as the value.
9. Stored data is JSON. The design does not use pickle and does not eval stored data.
10. Error text does not contain payload text.

## In the code at the tag

1. Line 1 (old generation refused): `store.memory:MemoryStore` refuses an append and an intent from an old generation. Tests: `test_stale_generation_cannot_append`, `test_stale_generation_cannot_write_intent`.
2. Line 3 in part: the store refuses a receipt that has no matching intent. Test: `test_receipt_requires_matching_intent`.
3. Line 7 in part (tenant scope): a call with another tenant gives the same error as a missing run. Tests: `test_run_methods_refuse_other_tenant`, `test_wrong_tenant_same_as_missing_run`.
4. A refused call changes no state. Test: `test_refused_write_changes_nothing`.

## Planned (not in the code)

1. Line 2 (no effect before its intent): the engine does this. The engine is not at the tag.
2. Line 3 in full (one accepted receipt for each effect key) and line 10 (error text holds no payload): no cited test yet.
3. Lines 4, 5, 6, 8 and 9: they need the modules `snapshot.tar`, `blob.filesystem` and `redact`, the engine, and the PostgreSQL and SQLite stores. These modules are not at the tag.

## What the design does not stop

1. An external effect that runs twice when the target ignores the idempotency key.
2. A crash inside one effect. The effect can finish with no receipt. The safety class then chooses a retry, a probe, or a review.
3. A worker that ignores the fence after the effect has started.
4. Loss of the store. The library does not give high availability of the store.
5. A person who can rewrite the database. The hash chain links each event to the event before it. The digest of event 1 is the digest of the run ID. There is no external anchor. A person who changes an event and recomputes every later digest can make `verify_chain` accept the new bytes. Review finding m-28 records this limit. A change that does not recompute the later digests is the case the chain is meant to show.
6. A secret that the worker prints or sends before the redactor runs.
7. An application NOTE with `app_kind` `engine.superseded`. The store keeps no actor on a NOTE. The fold of the engine accepts such a NOTE and removes the named receipt from the memo. The replay of that key then gives ALREADY_RECORDED and the run stays in RECOVERING. This is a contract v1 item (review finding ENG-2).
8. A model reply that differs after resume. The design records the reply so the open segment can run again. It does not make the model deterministic.
9. A call of `EffectRunner` or `ModelCache` that does not use an adapter session. These two do not redact. Only the adapter session redacts the request and the result.
10. A worker of one tenant that claims a run of another tenant. `claim` and `sweep` work on the whole store. A tenant is a scope for reads and writes, not for claims. Run one store for each trust domain.

## Checklist status

The v0.1 plan, section 7, lists eleven security checks. The reviewer runs them on each module. This document does not mark any check as passed.
