# Demo: trade booking with a worker kill

Status: phase 1. Run it from a source checkout: `python -m agencovery.cli demo`.
The script name `agencovery demo` needs a line in `pyproject.toml` (request to orch).
The demo needs the folders `examples` and `bench` of the checkout. A wheel has no demo.

## What the demo does

1. The demo checks the environment. It refuses to start when a provider key variable is set, for example `OPENAI_API_KEY`. It returns exit code 2.
2. It makes a temporary folder with a SQLite file, a blob folder, a broker ledger and one workspace for each worker. The lease is 3 s.
3. It starts W1 in a new process. W1 accepts DESIGN and PLAN for S-TRADE-CASH, reads DR-7 and checkpoints turn 1.
4. W1 books `lot-1` of 100 shares at the broker. The broker stores the effect key as idempotency key.
5. W1 writes a marker file. The demo sees it and kills W1 with a real process kill. W1 never writes the receipt.
6. The demo starts W2. W2 waits for the lease to end (3 s). It claims, restores the snapshot and resolves the open intent of `lot-1` as NOT_HAPPENED.
7. W2 books `lot-1` again with the same key. The broker returns the first booking. W2 then books `lot-2`, writes `booking.md` and ends the run SUCCEEDED.
8. The demo prints the timeline and the ledger. It checks 2 bookings and the state SUCCEEDED. Then it deletes the folder.

## Limits

1. The scripted model and the fake broker come from `bench/`. The demo makes no model call. USD 0.
2. Each worker process blocks network connections in Python (`forbid_network`). The demo makes no network call after install.
3. A kill leaves the SQLite file in WAL mode. W2 opens it with no repair step.
4. Demo time on Windows 11 with Python 3.13: about 3.5 s. Linux is a CI check.

## Tests

| Class | Function | Goal |
|---|---|---|
| module | `test_demo_finishes_in_60_seconds_without_model_call` | End in 60 s or less with 2 bookings. |
| module | `test_demo_timeline_shows_restore_and_one_retry_of_lot_1` | Show the restore of W2 in the timeline. |
| module | `test_demo_leaves_no_folder_behind` | Delete the temporary folder. |
| module | `test_demo_refuses_to_start_when_a_provider_key_is_set` | Refuse to start with a provider key. |
| module | `test_worker_refuses_a_network_connection` | Block a network connect in a worker. |
| module | `test_agent_books_two_lots_and_ends_succeeded` | Run the agent with no crash. |
| module | `test_crash_after_booking_and_before_receipt_books_each_lot_once` | Book each lot once after a crash. |
| module | `test_second_worker_restores_the_workspace_of_the_checkpoint` | Restore `booking.md` for W2. |
| module | `test_retry_of_lot_1_uses_the_same_effect_key` | Retry lot-1 as attempt 2 with one key. |

Sample walkthroughs.

1. `test_demo_finishes_in_60_seconds_without_model_call`. Run the demo. W1 is killed after lot-1. W2 ends the run. The ledger has 2 bookings. The time is 60 s or less.
2. `test_demo_timeline_shows_restore_and_one_retry_of_lot_1`. The timeline has CLAIMED, RESTORED, EFFECT_RESOLVED and RESUMED for generation 2. The run shows 1 resume.
3. `test_demo_leaves_no_folder_behind`. After the demo the test folder holds no entry.
4. `test_demo_refuses_to_start_when_a_provider_key_is_set`. Set `OPENAI_API_KEY`. The demo returns 2 and makes no folder.
5. `test_worker_refuses_a_network_connection`. Turn the network off. A connect to demo.invalid port 80 raises OSError.
6. `test_agent_books_two_lots_and_ends_succeeded`. One worker runs the agent. The ledger has lot-1 and lot-2. The run is SUCCEEDED.
7. `test_crash_after_booking_and_before_receipt_books_each_lot_once`. W1 dies after the broker booking of lot-1. W2 runs. The ledger has lot-1 and lot-2 once each.
8. `test_second_worker_restores_the_workspace_of_the_checkpoint`. W2 has `booking.md` with the line DESIGN accepted.
9. `test_retry_of_lot_1_uses_the_same_effect_key`. The log has attempt 2 for lot-1. The ledger holds one row for lot-1.
