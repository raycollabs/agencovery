# Module: mcp

Status: phase 2, work package P2-10. Read tools only. No write tool exists.

## Tool layer

1. `ReadTools(store, redactor)` holds five read methods. The methods are plain functions. They need no MCP SDK.
2. The tools are `list_runs`, `get_run`, `read_events`, `get_effects` and `verify_chain`.
3. Each call needs a non-empty `tenant`. An empty tenant raises BAD_ARGUMENT. A run of another tenant raises RUN_NOT_FOUND.
4. Each result is plain JSON data. Enums become text. Each result passes through the configured `Redactor`.
5. `read_events` takes `after_seq` and `limit`. The limit is 1 to 200 and the default is 50. The result has `next_after_seq`. It is None on the last page.
6. `list_runs` needs a store with `list_run_ids`. The SQLite store has it. Another store raises BAD_ARGUMENT.
7. Events hold only digests and the redacted body. No tool returns payload bytes.

## Server wrapper

1. `build_server(tools)` makes an MCP server with the SDK class `FastMCP` and registers the five tools.
2. The SDK import happens inside the call. A missing SDK raises UNKNOWN_ADAPTER with the hint `install agencovery[mcp]`.
3. The optional extra `mcp` needs a pyproject line. The request message i3-p2-003 asks for it.

| Class | Function | Goal |
|---|---|---|
| TestReadTools | `test_read_tool_returns_redacted_events` | Return events with no secret value. |
| TestReadTools | `test_events_are_paged` | Return pages with a next cursor. |
| TestReadTools | `test_tenant_isolation` | Refuse a run of another tenant. |
| TestReadTools | `test_read_results_are_plain_and_complete` | Return plain state, effects and chain result. |
| TestReadTools | `test_no_write_path` | Expose read names only. |
| TestReadTools | `test_missing_sdk_gives_typed_error` | Raise UNKNOWN_ADAPTER with no SDK. |

1. `test_read_tool_returns_redacted_events`. A note of B-77 holds an API key. The page shows `[REDACTED]` and keeps the text "lot 1".
2. `test_events_are_paged`. The run has 5 or more events. Limit 2 gives seq 1 and 2. Following the cursor reads all events once. Limit 0 raises BAD_ARGUMENT.
3. `test_tenant_isolation`. T-ACME lists one run. T-ACME asks for B-81 of T-BETA and gets RUN_NOT_FOUND on each tool.
4. `test_read_results_are_plain_and_complete`. State is "RUNNING". Lot 1 has outcome "OK". The chain check returns ok.
5. `test_no_write_path`. The class has exactly the five read names. Its source has no store write call.
6. `test_missing_sdk_gives_typed_error`. The SDK import fails. `build_server` raises UNKNOWN_ADAPTER.
