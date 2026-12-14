# Progress, status, recover command and dashboard

## What each part does

| Part | Where | Use |
|---|---|---|
| Progress note | `engine/progress.py` | The workload writes "step N of M". `progress_of` reads the last note. |
| Run status | `engine/status.py` | Gives a health value for each run: DONE, WORKING, CRASHED, NOT_STARTED, NEEDS_REVIEW, STOPPED. |
| CLI | `agencovery status`, `agencovery recover` | Shows health and percent. Starts a worker for one crashed run. |
| Dashboard | `agencovery dashboard` | One local page. Table, progress bar, timeline, Recover button. |

## How a run stores its progress

A run keeps three things. The event log holds every intent and receipt. A checkpoint holds the state of the workload, for example `{"done": 5}`. A progress note holds "5 of 10". After a crash the new worker restores the last checkpoint. It does not repeat a step that has a receipt.

The library does not know the total number of steps. The workload must write the progress note. A run with no note shows "unknown" and not 0 percent.

## Health values

| Health | Rule |
|---|---|
| DONE | State SUCCEEDED. |
| WORKING | State RUNNING or RECOVERING, and the lease is alive. |
| CRASHED | State RUNNING or RECOVERING, and the lease ended. |
| NOT_STARTED | State PENDING. |
| NEEDS_REVIEW | An effect has an unknown outcome. A person must decide. Use `agencovery resolve`. |
| STOPPED | FAILED, CANCELLED, LOST or EXPIRED. |

A killed worker still shows WORKING until its lease ends. With a lease of 3 s the delay is 3 s. With a lease of 30 s it is 30 s.

## Recover

`agencovery recover --store URL --tenant T --run R --worker-cmd "TEMPLATE"` checks the run. A run that is not CRASHED or NOT_STARTED raises RUN_NOT_RECOVERABLE. Then it starts the worker from the template. The placeholders are `{run_id}`, `{tenant}`, `{revision}`, `{generation}` and `{worker}`.

The library cannot run your workload. The template is the command that starts your worker. The worker calls `open_session`. The claim filter is the code revision. Give each run its own revision tag when you need to recover one run and no other. A general selector in `claim` needs a contract change and is not in this release.

## Dashboard

`agencovery dashboard --store URL --tenant T --worker-cmd "TEMPLATE" --port 8765`

- The server binds to 127.0.0.1 only. Another address raises BAD_ARGUMENT.
- A request with a Host header other than 127.0.0.1, localhost or ::1 gets 403.
- A POST needs the header `X-Agencovery: 1`.
- The page has no login. Do not expose it to a network.
- The page polls every 1.5 s. The Recover button shows for CRASHED runs only.
- Resolve for NEEDS_REVIEW stays in the CLI in this release.

## Try it

1. `python -m examples.batch_jobs.scenario` runs 10 jobs, kills 5 at 20, 30, 50, 80 and 90 percent, recovers them, and checks 100 bookings.
2. `python -m examples.batch_jobs.scenario --hold` stops after the kills and prints the dashboard command. Open the page. Select a crashed run. Press Recover.

## Resolve a run that needs review

A run with health NEEDS_REVIEW has a Resolve button. The button asks for one decision: NOT_HAPPENED, HAPPENED or STOP. HAPPENED also asks for the result digest. The dashboard sends the decision as the operator `O-DASH`. The operator must differ from the requester and the principal of the run.

After NOT_HAPPENED or HAPPENED, the run goes to PENDING. Then press Recover. After STOP, the run ends as FAILED.

The endpoints are `GET /api/review?id=` and `POST /api/resolve`. The POST needs the `X-Agencovery: 1` header.

## Many agents in one view

The table has an Agent column. It shows the principal of each run. The Agent list above the table filters the rows by one agent. The endpoint `GET /api/runs?agent=A-PX` returns only the runs of that agent. All agents write to one shared store, and the dashboard reads that store.
