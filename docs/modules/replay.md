# Offline replay (phase 3, P3-4)

Status: phase 3 work in progress.

`ReplayEnvironment(events, read_payload)` replays the effects of a recorded run with no network and no new effect.

1. The environment lists each effect that has an intent and a receipt, in intent order.
2. `call(request)` returns the recorded answer for the next effect. The request digest must match the recorded request digest.
3. The digest of the recorded answer must match the result digest in the receipt.
4. A wrong request, a changed answer, an extra call or a missing call raises REPLAY_DIVERGED. A purged result raises PAYLOAD_PURGED.
5. `finish()` checks that the code made every recorded call.

The environment never calls a model or a tool. A test can pass a reader that changes a stored answer to check the divergence rule.
