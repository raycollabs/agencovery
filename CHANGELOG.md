# Changelog

All dates are in 2026. The project is pre-alpha. The API can change in any release.

## Unreleased

### Added

- `agencovery.export.send_spans` sends a run to an OpenTelemetry exporter. It needs the new extra `otel`.
- `async_effect_node` and `arun_graph` in `agencovery.adapters.langgraph` run async graphs.
- `trajectory_spans` gives the attribute `agencovery.attempt`.
- Tests open logs that 0.3.0, 0.4.0 and 0.5.0 wrote.
- Scheduled jobs: `kill-watch` kills 400 new seeds each night on two stores and two systems. `release-check` installs the PyPI release each week and runs the demo.
- CI runs the adapter tests with the extras installed.
- `agencovery.engine.group.send_group` sends a group of rows as one effect with a result for each row. See `docs/modules/group.md`.
- `examples/build_steps` continues a build with 6 steps after a kill at each step.

### Fixed

- `run_external` returns the result that an operator gives with HAPPENED. Before this change, the operation stayed unknown.
- An answer for a group needs a result for each row. `resolve_review`, a probe and the dashboard cannot save an incomplete answer.

## 0.5.0 (2026-12-26)

### Added

- `agencovery.adapters.async_effect` wraps a coroutine tool. Steps can run at the same time with `asyncio.gather`. A cancel waits for the tool to stop. A cancelled unsafe call stays open for review.
- `agencovery demo` works after `pip install agencovery`. The demo code is in `agencovery.demo`.
- `bench/tau_replay.py` reads 1980 recorded tau-bench agent runs and simulates a crash after each write. See `docs/modules/tau-replay.md`.
- `SECURITY.md` and `CONTRIBUTING.md`.
- `docs/comparison.md` has facts for LangGraph, Pydantic AI with DBOS, and Absurd.

### Changed

- `Session` records decimal numbers in requests, results and checkpoint states. The log holds `{"$float": "23.45"}`. The caller gets `23.45`. Before this version, a decimal number raised FLOAT_IN_HASHED_BODY, also after a call was sent. NaN, infinity and a dict with the key `$float` raise BAD_ARGUMENT.
- Deep Agents tools accept decimal numbers in arguments. `run_graph` accepts them in the state.
- A second call of a step that runs now raises OPERATION_CONFLICT. This includes read steps. Give each parallel call its own step name.
- A checkpoint raises OPEN_INTENT while a step runs in another thread. A step that starts during a checkpoint waits for its end.
- A direct call of `EffectRunner` still refuses decimal numbers.

### Fixed

- Two threads of one worker that called the same unsafe step at the same time could send two times. This applies to 0.4.0 with SQLite. Now one call is sent.
- A checkpoint in one thread could change the key of a step that started in another thread. A later call of the step could then send again.
- The kill test harness reported a false failure when a last heartbeat crossed a jump of the test clock. The library did not change.

## 0.4.0 (2026-12-25)

This version breaks the API of 0.3.0. Read "Upgrade from 0.3.0" first.

### Upgrade from 0.3.0

1. Pass `tenant` to each `RunStore.claim` call. A custom store must select only runs of that tenant.
2. Pass `tenant` or `global_maintenance=True` to `RunStore.sweep` and `agencovery.engine.sweep.sweep`. A call with neither raises `TENANT_SCOPE_REQUIRED`.
3. Return `definitive: True` in the `NOT_FOUND` result of a reconciler only when the provider proves that the effect did not occur. Without it, the run goes to `NEEDS_REVIEW`.
4. Inspect or purge old model cache entries. An entry of 0.3.0 can hold text that the new policy masks.

### Changed

- `RunStore.claim` requires `tenant`. The store selects and claims the run of that tenant in one operation.
- `recover` claims only a run of the `tenant` argument. In 0.3.0 it could claim a run of a different tenant. A store that returns a different tenant causes `TENANT_MISMATCH`.
- `sweep` deletes blobs only with `global_maintenance=True`, no tenant and `complete=True`.
- `EffectRunner` and `ModelCache` apply a `PayloadPolicy` to requests and results before storage. `EffectRunner` returns the masked result, not the raw result.
- `UnknownPolicy.require_definitive_not_found` is `True` by default. A `NOT_FOUND` probe with no definitive proof is inconclusive.
- The engine checks the lease, the generation and the cancel signal immediately before an external dispatch.
- A repeated `EXTERNAL_UNSAFE` or `A2A_CALL` effect returns its recorded result. A changed request with the same key raises `OPERATION_CONFLICT`.
- `ClaimRequest` has a `tenant` field.

### Added

- `EffectRunner.run_external` sends an external operation with a stable operation ID, a deadline and a cancel signal. See `docs/dispatch.md`.
- `agencovery.engine.payload_policy.PayloadPolicy` masks payloads and keeps the identity digest separate from the stored body.
- `agencovery.engine.sqlite_anchor.SqliteAnchorSink` and `AnchorCoordinator` write signed checkpoints to a separate audit database. See `docs/audit-anchoring.md`.
- `agencovery.engine.outcome_view.assess_effect` returns a `RecoveryAssessment` without raw requests. See `docs/outcomes.md`.
- `LeaseKeeper` has `cancel`, `is_cancelled`, `wait_cancel`, `remaining_seconds` and a `deadline_monotonic` argument.
- `agencovery.model` exports the recovery contract types and new error codes.
- Tests cover the crash boundaries, competing claims and the lease cancel paths.

### Fixed

- `agencovery.__version__` and the store descriptors reported `0.3.0rc8` in release 0.3.0. They now report the package version.
- A receipt that commits before the connection fails is loaded again. The effect does not repeat.
- The PostgreSQL store adds the tenant to the run update condition.

## 0.3.0 (2026-12-16)

### Added

- `.github/workflows/publish.yml` publishes tagged releases to PyPI using OIDC Trusted Publishing (`pypa/gh-action-pypi-publish`).

### Changed

- Promoted release candidate `0.3.0rc11` to `0.3.0` (`pyproject.toml` mypy `psycopg` override for dev-only CI checks).

## 0.3.0rc11 (2026-12-16)

### Fixed

- `bench/kill_matrix.py` raises `WAIT` from `60.0` to `120.0` seconds so busy CI runners do not hit `W1: timeout` during quick matrix runs.
- `infra/requirements-dev.lock` is regenerated on Linux Python 3.13 (`pip-tools==7.7.0`) without Windows-only `colorama`, unblocking `supply-chain.yml` `git diff --exit-code` on `ubuntu-latest`.
- `infra/mutation_job.py` and `infra/mutation_targets.txt` are updated for `mutmut==2.5.1` (`--CI --simple-output`, per-target `.mutmut-cache` reset, `tests/engine` runner, and valid targets `fold.py`, `recovery.py`, `unknown.py`, `lease.py`).
- `infra/ACTIONS_PINS.md` marks verified `actions/checkout` and `actions/setup-python` SHAs (`VERIFIED (2026-12-15)`).

### Added

- `tests/infra/test_ci_scripts.py` tests CI helper scripts (`coverage_gate`, `mutation_job`, `postgres_ci`, `validate_workflows`).
- Expanded engine tests in `tests/engine/test_lease.py`, `tests/engine/test_unknown.py`, and `tests/engine/test_recovery.py`, raising all four mutation targets above 75%.

## 0.3.0rc10 (2026-12-15)

### Fixed

- `bench/kill_matrix.py` (`wait_pg_unlocked`) waits for `pg_locks` in the case schema to clear after `kill_process` on PostgreSQL before advancing the clock and spawning the next worker, preventing `FOR UPDATE SKIP LOCKED` from skipping a row whose killed backend transaction is still aborting (found by WSL `seed 479` on `v0.3.0rc9`).
- `examples/batch_jobs/scenario.py` sets `LEASE_SECONDS = 30` (matching the default lease) so concurrent Windows test runs do not expire mid-batch under CPU load.

### Added

- `tests/kill/test_kill_matrix.py` (`TestPostgresKillWait`) tests `wait_pg_unlocked` polling and recovery after a killed worker leaves an active PostgreSQL backend lock.

## 0.3.0rc9 (2026-12-14)

### Changed

- The kill matrix row records include `db_time` (the store clock) and `deadline` (`lease_until` of the claim), and `bench/kill_matrix.py` fixes the remaining stale `Clock +3 s` sample comment to `+31 s`.
- `docs/api.md` lists `DefiniteFailure` under `agencovery.model`.
- `docs/threat-model.md` updates the implemented controls sections to `v0.3.0` and aligns the redaction requirement with direct `EffectRunner` and `ModelCache` boundaries.
- `docs/comparison.md` records `VERIFIED` status for all 18 external facts after the 2026-12-14 URL check and user review.
- `examples/batch_jobs/scenario.py` uses a 10 s lease across concurrent SQLite workers and fails fast if a worker exits early before writing its marker.
- `bench/results/` holds refreshed measurements on `memory`, `sqlite` and `postgres` with `lease_seconds: 30`.

### Added

- Tests for direct `EffectRunner` and `ModelCache` non-redaction (`tests/adapters/test_generic_adapter.py`) and kill-row `db_time`/`deadline` fields (`tests/kill/test_kill_matrix.py`).

## 0.3.0rc8 (2026-12-14)

### Changed

- A call of class EXTERNAL_UNSAFE, A2A_CALL or MODEL_CALL that raises no longer writes an ERROR receipt. The intent stays open, the reserve of a model call stays held, and a new attempt on the same key raises EFFECT_OUTCOME_UNKNOWN. This is a behavior change. Before this release a timeout allowed a second, blind call.

- The kill matrix harness uses a lease of 30 s (it was 2 s). At 2 s under CPU load, real time can pass the lease and the zombie check then reports a valid-lease claim that is a timing effect. `bench/benchmark.py` now reads the lease from the harness. Older result files in `bench/results` show 2 s.
- The kill harness confirms each kill. `kill_process` returns a text when the child is still alive or has exit status 0. The batch then fails and names the child. Each row keeps `lease`, `generation` and `kill_exits`.
- The zombie check separates a worker error from a valid-lease claim and keeps the last line of the error trace.
- `docs/threat-model.md` lists two more limits: direct `EffectRunner` and `ModelCache` calls do not redact, and `claim` and `sweep` work on the whole store.
- `docs/versioning.md`, `docs/guarantees.md`, `docs/demo.md` and `docs/comparison.md` are corrected (stale text, fact count).

### Added

- `DefiniteFailure` (in `agencovery.model`). A call raises it when it knows that the effect did not happen. The runner then writes an ERROR receipt and allows a retry.

## 0.3.0rc7

### Changed

- The checker of the kill matrix is now called Polaris. The module `bench/kill_oracle.py` is `bench/kill_polaris.py`, the result key `oracle_failures` is `polaris_failures`, and the failure tags `oracle1` to `oracle9` are `polaris1` to `polaris9`. Old result files keep the old names.

### Fixed

- `tests/examples/test_trade_flows.py` skips when `psycopg` is not installed.
- The CI jobs for PostgreSQL and coverage install the PostgreSQL extra and set `AGENCOVERY_TEST_PG_DSN`. The coverage job has a PostgreSQL service.
- The mutation job pins `mutmut==2.5.1`.

### Added

- The principal of a run (the agent) appears in `RunStatus`, in `status`, `check` and `report` (option `--agent`), and in the dashboard (Agent column and filter).

## 0.3.0rc6 (2026-12-12)

### Added

- The model cache has a documented rule for secrets (`docs/modules/engine.md`).

### Fixed

- `demo --dir` makes the folder when it does not exist.
- No migration. Contract tag stays `agc-contract-v2`.

## 0.3.0rc5 (2026-12-12)

### Added

- Command `check` (exit codes 0, 1, 2, alert command, JSON and Prometheus output) and command `report` (batch report).
- `agencovery.engine.saga`: steps with undo steps that resume after a crash.
- No migration. Contract tag stays `agc-contract-v2`.

## 0.3.0rc4 (2026-12-12)

### Added

- The overhead benchmark measures PostgreSQL when `AGENCOVERY_TEST_PG_DSN` is set.
- The dashboard has a Resolve button for runs in NEEDS_REVIEW (NOT_HAPPENED, HAPPENED or STOP).
- No migration. Contract tag stays `agc-contract-v2`.

## 0.3.0rc3 (2026-12-10)

### Added

- Progress notes (`record_progress`, `progress_of`) and run status with a health value (DONE, WORKING, CRASHED, NOT_STARTED, NEEDS_REVIEW, STOPPED).
- CLI commands `status`, `recover` and `dashboard`. The dashboard is a local page on 127.0.0.1 with a Recover button for crashed runs.
- Error code RUN_NOT_RECOVERABLE.
- Example `examples/batch_jobs`: 10 runs, 5 kills at 20, 30, 50, 80 and 90 percent, recovery, ledger check.
- No migration. Contract tag stays `agc-contract-v2`.

### Changed

- `run_checks.py` now fails when no test is collected.

## 0.3.0rc2 (2026-12-09)

### Added

- Effect class A2A_CALL for a call to another agent. After a crash with no receipt the engine asks the Reconciler. With no answer the run goes to NEEDS_REVIEW (the rule of EXTERNAL_UNSAFE). PostgreSQL migration 0009.
- Contract tag `agc-contract-v2`. The change is the new effect class. Logs of v1 stay readable.

## 0.3.0rc1 (2026-12-09)

### Added

- Phase 3 core: decision lineage with event time and record time, lazy invalidation of decisions after a rule update (event DERIVED_INVALIDATED, PostgreSQL migration 0008) and offline replay of a recorded run.
- Trajectory export with OpenTelemetry GenAI attribute names. The default export has no text. Text export needs a redactor.
- A failure taxonomy as data and a retry decision function.
- Nightly kill matrix runner (`bench/nightly.py`) with a time window.
- The failure message of a kill-matrix worker shows the last line of its trace.

### Not done in phase 3 (roadmap)

- Removal of archived event rows after compaction (needs contract tag v2).
- A2A effect class (needs contract tag v2).
- RAG over run history, frame protocol for untrusted workers, hill climb on forks.

## 0.2.0rc1 (2026-12-09)

### Added

- Keyed payload addresses (HMAC-SHA-256 with a tenant key) and a payload retention sweep.
- Gates bound to a proposal digest, durable timers, and the states WAITING, SUSPENDED and EXPIRED.
- Progress liveness: a run with no receipt in the hang window is marked, and a PostgreSQL NOTIFY hint.
- Fork of a run (`fork_run`) and a model-call cache with the event CACHE_HIT.
- S3-compatible blob store with an injected client.
- Admission hooks before claim and before effect.
- Read-only MCP tool layer. The server wrapper needs the extra `mcp`.
- LangGraph adapter and Deep Agents adapter. Each has real-kill tests.
- Contract tag `agc-contract-v1` for the changed `RunStore` port.
- Segment compaction, first slice: an archive of a closed segment and a SEGMENT_COMPACTED link event with a verifier. No event row is removed. PostgreSQL migration 0007.

### Changed

- The export gate no longer needs git 2.28 or newer.
- The README states the real status of the project.

### Fixed

- The PostgreSQL cache write no longer lets a second first-writer replace a live entry.

## 0.1.0rc1 (internal, 2026-12-06)

### Added

- Run model, six ports, registry and an in-memory store.
- SQLite store and PostgreSQL store.
- Engine: fold, lease, effects, checkpoint, recovery, unknown outcome and sweep.
- Snapshot, filesystem blob store, redaction, generic adapter, command line tool and the `trade_booking` demo.
- Seven repository checks and the kill matrix tests.
