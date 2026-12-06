# Module: cli

Status: phase 1. Run it with `python -m agencovery.cli <command>`. The script name `agencovery` needs a line in `pyproject.toml` (request to orch).
The store comes from `--store URL` or from the variable `AGENCOVERY_STORE`. An error prints `error: CODE detail` and gives exit code 2.

## Commands

| Command | Use |
|---|---|
| `runs [--tenant T] [--all] [RUN_ID...]` | One line for each run: state, generation, resumes, code. |
| `inspect --tenant T RUN_ID` | The run, each event (seq, generation, kind, key, attempt) and each effect. |
| `resolve --tenant T --run RUN --key K --decision D --actor A [--result-json J]` | Settle a review with `engine.unknown.resolve_review`. |
| `sweep [--run T:RUN]... [--all-runs] [--blobs DIR] [--grace S] [--complete]` | Expired runs, orphan blobs, projection check. |
| `migrate` | Bring a SQLite file to the latest schema. Print the versions. |
| `demo` | The 60-second demo (see `docs/demo.md`). |

## Rules

1. `inspect` prints no payload text and no event body. It prints the first 12 characters of each key.
2. The `RunStore` port has no list method (orch-031 ruling 1). `runs` and `sweep` take run IDs from the arguments.
   A SQLite store has the extra method `list_run_ids`. The options `--all` and `--all-runs` use it. The engine never calls it.
3. `sweep --complete` needs `--all-runs` and no `--run`. `sweep` builds the blob candidates from `FilesystemBlobStore.list_digests()` and the file time of each blob (orch-031 ruling 2).
   The file time is the modification time. A blob file never changes after it is written.
4. `sweep` deletes no blob unless the caller passes `--complete` (engine rule ENG-5). The flag states that the run list holds all runs of the store.
5. `sweep` with blobs and an empty run list gives BAD_ARGUMENT. The sweep deletes nothing.
6. `sweep` prints each projection difference. It writes no event (orch-031 ruling 4).
7. `migrate` works for `sqlite:///PATH` URLs only. A PostgreSQL store migrates through its own module.

## Tests

| Class | Function | Goal |
|---|---|---|
| module | `test_runs_all_lists_each_run_with_state` | List a run with its state. |
| module | `test_runs_with_run_id_and_no_tenant_is_refused` | Refuse a run ID with no tenant. |
| module | `test_inspect_prints_events_and_effects_and_no_payload_text` | Print no payload text. |
| module | `test_inspect_of_wrong_tenant_gives_exit_2` | Refuse another tenant. |
| module | `test_resolve_settles_a_review_and_the_run_goes_to_pending` | Settle a review from the CLI. |
| module | `test_migrate_new_file_then_again_changes_nothing` | Make migrate repeatable. |
| module | `test_unknown_store_scheme_gives_exit_2` | Refuse an unknown scheme. |
| module | `test_missing_store_argument_gives_exit_2` | Refuse a call with no store. |
| module | `test_sweep_without_complete_deletes_no_blob` | Keep all blobs with no `--complete`. |
| module | `test_sweep_with_complete_deletes_an_old_orphan_blob` | Delete an old orphan blob. |
| module | `test_sweep_keeps_a_young_orphan_blob_even_with_complete` | Keep a blob inside the grace time. |
| module | `test_sweep_blobs_without_run_list_is_refused` | Refuse blobs with no run list. |
| module | `test_sweep_all_runs_reads_the_run_list_from_the_store` | Read the run list from SQLite. |

Sample walkthroughs.

1. `test_runs_all_lists_each_run_with_state`. A file holds R-TRADE-0042, SUCCEEDED. `runs --all` prints one line that starts with the run ID, T-ACME and SUCCEEDED.
2. `test_runs_with_run_id_and_no_tenant_is_refused`. Ask for R-TRADE-0042 with no tenant. Exit code 2.
3. `test_inspect_prints_events_and_effects_and_no_payload_text`. Lot-1 has the memo PRIVATE-MEMO-TEXT. The output has EFFECT_INTENT and one effect line. It has no memo text.
4. `test_inspect_of_wrong_tenant_gives_exit_2`. Inspect as T-BETA. The store says RUN_NOT_FOUND. Exit code 2.
5. `test_resolve_settles_a_review_and_the_run_goes_to_pending`. Email E-9 crashed with no probe. O-7 says HAPPENED. The output is `resolved <run> state=PENDING`.
6. `test_migrate_new_file_then_again_changes_nothing`. A new file goes from 0 to the latest version. The second call goes from latest to latest.
7. `test_unknown_store_scheme_gives_exit_2`. The URL `ftp://host/x` has no adapter. Exit code 2.
8. `test_missing_store_argument_gives_exit_2`. Call `runs` with no store and no variable. Exit code 2.
9. `test_sweep_without_complete_deletes_no_blob`. An orphan blob is 2 hours old. No `--complete`. The blob stays. The report shows `kept=1`.
10. `test_sweep_with_complete_deletes_an_old_orphan_blob`. Same blob with `--complete`. The blob goes. The report shows `deleted=1`.
11. `test_sweep_keeps_a_young_orphan_blob_even_with_complete`. The blob is 5 minutes old. It stays.
12. `test_sweep_blobs_without_run_list_is_refused`. Blob folder, no run. Exit code 2. The blob stays.
13. `test_sweep_all_runs_reads_the_run_list_from_the_store`. A file holds a run of T-ACME and a run of T-BETA. `--all-runs` reports no mismatch.
