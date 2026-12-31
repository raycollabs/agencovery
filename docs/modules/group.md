# Group effect

A worker sends 500 trades to a booking service in one call. `send_group` saves this call as one effect. The receipt has one result for each row.

```python
from agencovery.engine.group import GroupReconciler, send_group

receipt = send_group(
    session.runner,
    effect_key="BATCH-9:1-500",
    target="ledger",
    rows=[{"key": "T-0000001", "quantity": 100}, {"key": "T-0000002", "quantity": -5}],
    gateway=gateway,
)
receipt.state  # CONFIRMED
receipt.counts()  # {"BOOKED": 1, "REJECTED": 1}
```

## Input

- `effect_key`: a stable name for the group. Use the same name after a restart.
- `rows`: 1 to 1000 rows. Each row has its own `key` of 1 to 128 characters.
- `gateway.send(ctx, request, cancel)`: sends `request["rows"]` to the target with the key `ctx.provider_idempotency_key`. It returns `{"rows": [{"key", "state", "reason"}]}` with one result for each row.

The function refuses an empty group, a repeated row key and a row key that looks like a secret. It refuses them before the send.

## States

| State | Meaning | Next call with the same key |
|---|---|---|
| `CONFIRMED` | The receipt has a result for each row. A row can be `REJECTED`. | Returns the stored receipt. |
| `DENIED` | The target refused the complete group. The gateway raised `GroupDenied`. | Returns the stored receipt. |
| `NEEDS_REVIEW` | The result is not known, or the reply does not have all rows. | Does not send. |

A gateway raises `DefiniteFailure` when the target booked nothing and a later try is correct. The function gives this error to the caller.

## After a lost receipt

Give the next worker a probe: `open_session(..., reconciler=GroupReconciler(probe))`. The probe asks the target for the group by its key.

- The proof has all rows: the receipt is `CONFIRMED`. The group is not sent again.
- The proof misses a row, or there is no proof: the run waits in `NEEDS_REVIEW`. A person settles it with `resolve_review`.

## Limits

- The target must book the group and save its reply in one transaction. If it does not, a proof can be wrong.
- The provider key belongs to one run. If two runs can send the same group, the target must also check `request["effect_key"]`.
- Long texts are cut: 32 characters for a state and 200 for a reason.
- The store reads a run again for each effect. Use a new run for each part of a large batch.
