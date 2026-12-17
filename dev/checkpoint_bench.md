# Benchmark transaction checkpoints across process restarts

Run from the checkout root with Python 3.8 or newer. The script uses the standard library, the [synthetic transaction generator](transaction_bench.md) and three successive MCP servers over stdio.

```bash
python -I -B dev/checkpoint_bench.py
python -I -B dev/checkpoint_bench.py --lines 2000000
```

The default capture has 250,000 rows (24 MB). Two million rows take 192 MB. Use `--work-dir DIR` to select an existing parent for the temporary directory. Every run creates a fresh log, database path and private snapshot directory. The servers share the same `--capture` and `--snapshot-dir`. The script cleans up on exit, prints one JSON report on success and exits with an error if a check fails.

## What the benchmark verifies

Each row takes 96 bytes. An 8 MiB segment holds 87,381 complete rows. Let **k** be the last line of the penultimate segment. The generator requires at least 174,773 rows and can add up to 14 rows to keep the crossing sequence intact. The report records the exact line count, byte count, boundary and SHA-256 digest.

1. The first server scans through **k** and closes normally between calls. The edge at time **k** is still buffered. One replay at **k−3** awaits its matching response. A confirmed early replay here would be premature.
2. The second server opens the same log and calls `transaction_trace` without a cursor. The restored scan must have exactly the same position, counts, examples, channels and committed time. A fresh cursor continues to EOF. The second response at **k+3** confirms the early replay and a mismatch. The accept at **k** and the retire and pick at **k+1** and **k+2** share a timestamp and must produce one `pick_released`.
3. The third server's first tool call supplies only the measured time, `transaction_at(time="174762")` for the default capture. It must restore the completed scan and use a local checkpoint. The top candidate is the second beat of slot 3 at **k−3**. It replayed 12, which matches the previous owner's second response at **k−9**. The matching response carried 22. The benchmark follows the supplied `trace_events` call and verifies the original line, byte offset, timestamp and text. A repeat lookup must agree. A final `transaction_trace` checks all global totals against the generated sequence, including two overlaps, one early replay, one mismatch and zero pending replays.

The default replay is at line 174,759, byte offset 16,776,768. Matching data is a diagnostic clue. Determining the physical source still requires inspecting the design and its sampled control signals.

## Reading the report

All timings are client-side MCP call durations in milliseconds, including stdio and JSON. Generation, process startup and initialization are outside those calls. The operating system file cache stays intact.

| Field | Measured work |
| --- | --- |
| `prefix_segments_ms`, `prefix_total_ms` | Initial segment calls, including checkpoint writes, and their sum |
| `restored_prefix_ms` | Restore and return the existing prefix in the second server |
| `resume_ms` | Scan the final segment and save the completed snapshot |
| `restored_transaction_at_ms` | Restore the completed snapshot and search the local time window in the third server |
| `repeat_transaction_at_ms` | Read the same lookup from the server's time-query cache, with only `window.cache_hit` changed |
| `raw_event.trace_events_ms` | Retrieve raw rows for the witness |
| `global_ms` | Read the global result after the local searches |

`prefix_snapshot_bytes` and `completed_snapshot_bytes` are checked against the on-disk snapshot file. The `window` object shows the portion replayed for the time query. The generated traffic keeps at most three owners live. Timings and sizes depend on workload and host, and there is no speed threshold.
