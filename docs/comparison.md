# Comparison

This page compares design choices. Each external fact has a source URL. Status: UNVERIFIED. The sections below list 18 numbered facts: 7 for Temporal, 7 for DBOS Transact and 4 for Restate. On 2026-12-06 a Gemini session opened the URLs. Its report counts 17 facts: 17 CONFIRMED, 0 CHANGED, 0 NOT FOUND and 0 UNCLEAR. A person must find the one fact that the report does not count. The report is a private file outside this repository (gemini-001-comparison-check.md). A person has not read that report. A person must check each fact before launch (plan 8.6). Agencovery rows come from the v0.1 plan. They are the contract. They are not measurements of a released build.

This page does not publish timings. The v0.1 plan, section 8.3, says a number comparison needs the same harness on each product.

## Design choices

| System | Replay | Shape | Store | Licence | Step record |
|---|---|---|---|---|---|
| Agencovery | One open segment. Closed history is not replayed as workflow code. | A library in the worker process. | The plan names memory, PostgreSQL and SQLite. | Apache-2.0. See `LICENSE` in this repository. | An effect can run again. One effect key has one accepted receipt. |
| Temporal | A worker replays workflow code against the Event History. | A server. A small deployment can group four services in one process. | The persistence page lists tested Cassandra, PostgreSQL and MySQL versions. SQLite is for development and testing. | MIT. | An Activity can run more than once. A completed Activity is not run again during replay. |
| DBOS Transact | Recovery resumes from the last completed step. | A Python library. It checkpoints workflows and steps to a system database. | SQLite by default. The guide recommends PostgreSQL for production. | MIT. | A step is tried at least once. A completed step is not run again. A transaction commits once (fact 7). |
| Restate | The server starts a new attempt with the journal so far. A step that has reached quorum is not run again. | One server binary. One node or a cluster. | Its own log and an embedded RocksDB cache. On a single node, the durability of the disk sets the durability. | Business Source License 1.1. The licence text says it is not an open source licence. The change licence is Apache-2.0, four years after a release. | A step is durable when the log record reaches a quorum. |

## Temporal facts

Status: UNVERIFIED by a person. A Gemini session confirmed each fact against its URL on 2026-12-06.

1. The Event History is a durable log. After a worker crash, the worker replays the code from that log. Source: https://docs.temporal.io/encyclopedia/event-history
2. Workflow code must be deterministic. A command that does not match the history returns a non-deterministic error. Source: https://docs.temporal.io/workflow-definition
3. An Activity may execute more than once. Completed Activities do not re-execute during replay. If the Activity does not report, it is retried. The activity page also says a completed Activity is observed once. Source: https://docs.temporal.io/activity-definition
4. The server page names four services: Frontend, History, Matching and Worker. A small deployment can run all four in one process. Source: https://docs.temporal.io/temporal-service/temporal-server
5. Tested database versions on the persistence page include Cassandra 3.11, 4.0 and 5.0.4 and later, PostgreSQL 13.18, 14.15, 15.10 and 16.6, and MySQL 5.7 and 8.0. SQLite is for development and testing, not production. Source: https://docs.temporal.io/temporal-service/persistence
6. Event History is limited to 51,200 events or 50 MB. The page warns after 10,240 events or 10 MB. Source: https://docs.temporal.io/workflow-execution/limits
7. The server licence file starts with the MIT licence. Source: https://github.com/temporalio/temporal/blob/main/LICENSE

## DBOS Transact facts

Status: UNVERIFIED by a person. A Gemini session confirmed each fact against its URL on 2026-12-06.

1. The Python guide says the library checkpoints workflows and steps. After a crash it recovers each workflow from the last completed step. SQLite is the default. The guide recommends PostgreSQL for production. Source: https://docs.dbos.dev/python/programming-guide
2. A workflow must be deterministic. A non-deterministic call belongs in a step. A recorded step result that changes raises `DBOSStepNondeterminismError`. Source: https://docs.dbos.dev/python/tutorials/workflow-tutorial
3. The same page says a step is tried at least once and is not re-executed after it completes. An uncaught workflow exception sets status ERROR and is not recovered.
4. A workflow ID can act as an idempotency key. The same page says a repeated call with that ID does not start a second execution.
5. An executor that starts again recovers its own PENDING workflows. Another executor can call `recover_workflows`. Recovery of an executor that is still running can run a step again. The outcome is recorded once. Source: https://docs.dbos.dev/production/workflow-recovery
6. The Python library licence file is the MIT licence. Source: https://github.com/dbos-inc/dbos-transact-py/blob/main/LICENSE
7. The workflow page says transactions commit exactly once. The Gemini session quoted this sentence on 2026-12-06. It did not list it as a checked row. A person must check it. Source: https://docs.dbos.dev/python/tutorials/workflow-tutorial

## Restate facts

Status: UNVERIFIED by a person. A Gemini session confirmed each fact against its URL on 2026-12-06.

1. The server licence is Business Source License 1.1. The file says this licence is not an open source licence. The change licence is Apache License 2.0. The change date is four years after the release. Source: https://github.com/restatedev/restate/blob/main/LICENSE
2. The overview page says one binary can run one node or a cluster. A single node has no high availability. Disk durability sets the durability. Source: https://docs.restate.dev/server/overview
3. The architecture page says the log (Bifrost) commits when a quorum acknowledges the append. Partition state is cached in embedded RocksDB. A new attempt carries the journal so far. Events from an older epoch are rejected. A step that has reached quorum is not re-executed. Source: https://docs.restate.dev/references/architecture
4. The overview page lists AWS S3 and MinIO as snapshot stores. It says Google Cloud Storage and Azure Blob Storage are coming soon. The architecture page describes S3 snapshots as part of the current recovery path. The Gemini session found both statements on 2026-12-06: the overview page shows the two coming-soon stores, and the architecture page says state is snapshotted to S3. This page does not pick one of those two statements.

## When the plan points elsewhere

These lines are advice from the v0.1 plan, section 8.4. They are not measurements.

1. Use Temporal for a long workflow that has many workers and needs a server.
2. Use Restate when a server and its log are acceptable.
3. Use DBOS for a general workflow that stores its steps in PostgreSQL.

Agencovery is a library for one agent run. It records an intent before the effect, a receipt after it, a generation fence, a budget reserve and a workspace snapshot digest. The v0.1 plan, section 1.2, says it is not a replacement for the three products above.

## Not in this page

Star counts, release numbers and years are not here. They change, and this check did not record them. Conductor licence terms are not here. The SDK licences for Restate are not here. Nobody has checked those items.
