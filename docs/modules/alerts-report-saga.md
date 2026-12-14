# Alerts, batch report and saga helper

## Check command

`agencovery check --store URL --tenant T [--batch PREFIX] [--max-crashed N] [--max-review N] [--format text|json|prom] [--on-alert COMMAND]`

| Exit code | Name | Meaning |
|---|---|---|
| 0 | OK | CRASHED and NEEDS_REVIEW are within the limits |
| 1 | WARNING | NEEDS_REVIEW is over the limit |
| 2 | ALERT | CRASHED is over the limit |

The command reads the store only. It starts no worker. A scheduler runs it each minute.

`--on-alert` starts a command when the level is not OK. Use the words {level}, {batch}, {crashed} and {review} in the command.

`--batch` selects the runs with a code revision that starts with the prefix.

`--agent PRINCIPAL` selects the runs of one agent (the principal that created the run). `status` and `report` have the same option. Use it to set one alert for each agent.

Sample: `agencovery check --store sqlite:////srv/work/agc.db --tenant T-JOBS --on-alert "notify --level {level} --crashed {crashed}"`

## Report command

`agencovery report --store URL --tenant T [--batch PREFIX] [--out FILE]` writes JSON. It has the counts for each health, the number of resumed runs, and one line for each run. Each line has the percent, the number of resumes and the actors who resolved a review.

## Saga helper

`agencovery.engine.saga.Saga(session)` takes steps. Each `SagaStep` has a name, an action and an undo. The action and the undo are effects with the stable names `do-NAME` and `undo-NAME`.

If an action raises an error, the helper stores a checkpoint and runs the undo of each finished step in reverse order. If the worker stops during the undo, the next worker reads the checkpoint and continues. A finished undo does not run again.

Limits:
- Any exception starts the undo.
- A step with an unknown outcome goes to NEEDS_REVIEW. The helper does not undo it.
- The developer writes the undo code.
- No timers, no parallel steps, no nested sagas.
