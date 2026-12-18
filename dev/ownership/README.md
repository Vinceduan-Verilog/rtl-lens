# Track ownership across clock edges

Use `assertion_check` when one sampled row contains everything needed to test a condition. Use `transaction_trace` when a decision depends on earlier accepts, outstanding returns or later retirement. Both tools read a completed text or JSONL capture. A VCD contains changes and supports `trace_events` only.

Run the Bash commands below in the same shell from the repository or unpacked ZIP root. The examples use Python 3 and a temporary index. They require no simulator or model connection.

## Generate a checker and test a proposed path

Run `python3 -IB lens.py monitor` to see the SystemVerilog module-body template. For an explicit binding, use the command below with local names from your design. Check the assumptions printed with `--json`, then omit that flag to print only source.

```bash
python3 -IB lens.py monitor --json - <<'EOF'
{"slots":16,"clock":"clk","reset_n":"rst_n","pick":"pick_fire","pick_slot":"pick_slot",
 "accept":"req_fire","accept_slot":"req_slot","busy":"busy",
 "retire":[{"fire":"take[0]","slot":"saved[0]"},{"fire":"take[1]","slot":"saved[1]"}]}
EOF
```

Insert the source once after the local declarations in a simulation copy. Assert active-low reset on a rising edge before traffic. The checker samples before nonblocking updates. Each retirement pulse must describe the final release of the saved slot. A response alone need not release an owner. Use `pause` only if all monitored traffic freezes. `flush` discards every owner. An invalid history needs another reset or flush. The monitor checks counts. Verify the identity of retiring requests separately. The default branch emits concurrent assertions and covers. Icarus uses immediate assertions on the same predicates. Define `RTL_LENS_TRACE` for pick and accept samples.

For log review, compare [three samples](path.txt) with the [proposed transfers](path.json). The `link` entries compare ownership identifiers between adjacent rows. The `value` entries compare payload fields on those rows. The middle sample must transfer. Run `python3 -IB dev/ownership/check_path.py` to repeat the check under backpressure, a data mismatch and a missing terminal event. No external tools are needed.

## Check a single edge

[slots.sv](slots.sv) selects a station using `available[current]` but releases `busy[saved]`. [tb.sv](tb.sv) prints the values sampled before the clocked updates. [sample.txt](sample.txt) contains four issue events.

```bash
umask 077
W="$(mktemp -d)"
DB="$W/slots.db"
DEMO=dev/ownership
python3 -IB lens.py index --root "$DEMO" --source slots.sv --db "$DB"
python3 -IB lens.py query --db "$DB" --capture "$DEMO/sample.txt" trace_events tail=true limit=2
python3 -IB lens.py query --db "$DB" --capture "$DEMO/sample.txt" assertion_check \
  event=ISSUE 'predicate=!busy[chosen] || (finish && saved == chosen)'
```

Three checks pass. At 35 ns station 0 is busy and is being released, so selecting 0 is legal. At 45 ns the design selects 0 while releasing 1. This is the only counterexample. See the [guide](../../GUIDE.md#先看一条合法复用和一条反例) for optional simulation steps. Changing RTL leaves existing captures unchanged.

## Follow one transaction

[transactions.txt](transactions.txt) is a separate, synthetic log with single-beat transactions. It provides the acceptance and retirement records missing from the issue-only sample.

```bash
LOG="$DEMO/transactions.txt"
python3 -IB lens.py query --db "$DB" --capture "$LOG" transaction_trace slot=2
```

| Time (ns) | What the records establish |
| --- | --- |
| 11, 13 | Streams 0 and 1 accept IDs 4 and 5 into physical slot 2. Both owners are live. |
| 16 | The first owner retires. ID 5 still owns slot 2. |
| 17, 18 | The selected busy bit reads zero. ID 5 returns `0x7b`. Stream 0 accepts a new ID 4 request into slot 2. |
| 20 | Stream 1 retires. Stream 0 replays `0x7b` for the new ID 4 request. |
| 21, 22 | The new request returns `0x42`, then retires. |

Expect `overlap=2`, `pick_busy=1`, `pick_clear=1`, `replay_early=1` and `replay_mismatch=1`. The last two counts describe the same beat. Both `live_end` and `bus_end` are zero. When space permits, `witness.timeline` shows a confirmed early replay with its source lines. Equal times are simultaneous. The match with the previous payload suggests a possible source. Check actual memory enables, address, beat lanes and the downstream consumer before assigning a cause.

## Record the right events

Start from empty state or a recorded reset. Use one clock domain, a consistent time unit and nondecreasing timestamps. Log accepted handshakes using pre-update values. A stalled valid signal alone does not constitute another transfer. Use a separate event per line or map one sampled row to multiple events.

Text accepts whitespace-separated `key=value` fields with a bare event label or `event=ACCEPT`. A `.jsonl` or `.ndjson` file uses one flat object per line, for example `{"ns":11,"event":"ACCEPT","id":4,"stream":0,"slot":2,"addr":"0x100"}`. Use `ns=11` or `time=11ns` in text. Canonical labels ignore case. Field names and mapped labels are case-sensitive.

| Event | Required fields besides time | Optional fields | Effect |
| --- | --- | --- | --- |
| `PICK` | `slot` | `busy` | Records a selection. Supply the selected bit. Accepts consume pending picks in FIFO order per slot. |
| `ACCEPT` | `slot stream id` | `addr` | Creates a request, indexed by physical slot, full ID and stream. |
| `RETURN` | `id` | `slot data last` | Matches the oldest outstanding request with that ID. A supplied slot checks the match. |
| `REPLAY` | `stream slot` | `data last` | Matches the stream's next replay in acceptance order. |
| `RETIRE` | `stream slot` | — | Releases the stream's oldest live request. A return alone leaves local ownership intact. |
| `FLUSH` | — | — | Clears local ownership and picks. Only bus accepts and returns continue until reset. |
| `RESET` | — | — | Takes priority on that edge and clears active queues and history. Earlier counts remain. |

Use unsigned decimal, `0x` or `0b` values up to 256 bits. Quote hex and binary values in JSON. IDs, streams and slots are limited to `0..9007199254740991`. Both `busy` and `last` are single bits. Missing `last` defaults to 1. An unknown optional `busy`, `addr` or `data` is counted in `unknown` and omitted from comparisons. An unknown required identifier or explicit unknown `last` prevents reliable pairing.

Different IDs can return out of order. Each ID preserves FIFO order. Replay and retirement advance independently in acceptance order per stream. The model assumes a shared physical slot namespace. Flatten separate banks into unique slot numbers before logging if needed.

Equal timestamps form one edge. Successful retirements release old owners before checks on new selections and accepts. A same-edge return and replay of one beat counts as `replay_same_edge`. An ambiguous edge suspends accounting until `RESET`. Within each event type, avoid repeated pick slots, repeated accept slots, streams or IDs, repeated return IDs, and repeated replay or retirement streams on one edge.

## Check a multi-beat transfer

Use `last=0` on every nonfinal beat of both channels. Beats are numbered from 1 and paired by position within the request.

```bash
cat >"$W/beats.txt" <<'EOF'
ns=1 ACCEPT id=9 stream=0 slot=3
ns=2 RETURN id=9 data=0x10 last=0
ns=3 REPLAY stream=0 slot=3 data=0x10 last=0
ns=4 REPLAY stream=0 slot=3 data=0xab last=1
ns=5 RETURN id=9 data=0xcd last=1
ns=6 RETIRE stream=0 slot=3
EOF
python3 -IB lens.py query --db "$DB" --capture "$W/beats.txt" transaction_trace category=replay_early
```

Beat 1 matches. Beat 2 replays one edge early with different data. The later return confirms both findings. A replay with no recorded matching return stays in `replay_unconfirmed` even if the log ends cleanly. This can also happen when the trace omits a channel.

## Map existing labels

[mapped.txt](mapped.txt) contains the same events as [transactions.txt](transactions.txt) in a different format. [fields.map](fields.map) translates them. The counts should agree.

```bash
python3 -IB lens.py query --db "$DB" --capture "$DEMO/mapped.txt" \
  --event-map "$DEMO/fields.map" transaction_trace slot=2
```

A rule starts with one label or comma-separated aliases, then an event kind and assignments. Use a field, decimal constant or single packed bit such as `used[grant]`. `has=tag` tests field presence. `if=valid[0]` requires a known enable and skips the rule when zero. The two `DONE` rules decode independent retirement lanes, so unused slot columns can contain X. Include all relevant channels, including reset and flush when present.

Separate rules with newlines or semicolons. `#` starts a comment. A map replaces the canonical label set. `query`, `serve` and `register_claude.py` accept the operator-selected `--event-map` with `--capture`. The optional tool argument `mapping` replaces the configured rules for one call and accepts literal rule text only. Rules cannot run code or select a file. Use at most 32 distinct label/rule combinations, 4,096 characters and a 16 KiB UTF-8 file.

## Page through evidence

```bash
python3 -IB lens.py query --db "$DB" --capture "$LOG" transaction_trace category=overlap limit=1
python3 -IB lens.py query --db "$DB" --capture "$LOG" transaction_trace category=overlap limit=1 offset=1
```

The first page reports `next_offset=1`. The second gives the other overlap. `limit` defaults to 1 per category and accepts 1 through 6. For a summary, inspect `more` for the next offset by category. Use `category` with any nonzero `offset`. The response byte budget may shorten a page. `truncated` refers to omitted examples. The counts still cover the processed events. `slot` focuses counts and examples while keeping the full input for matching. Issues, resets and flushes remain global.

- `pick_risk` counts selections with surviving owners. `pick_busy`, `pick_clear` and `pick_unknown` split these by the sampled bit. `pick_released` means all old owners retired on the edge. `pick_pending` tracks a previously selected slot awaiting acceptance.
- `overlap` counts new accepts with surviving owners. `overlap_same_id`, `overlap_other_id` and `overlap_mixed_id` distinguish whether all, none or some surviving owners share the new ID. `retire_with_survivor` counts retirements that leave another owner.
- `peak_live` is the largest local owner count. `live_end` and `bus_end` describe local owners and outstanding bus requests at the end of accounting.

Conflicting event labels or duplicate event fields stop the scan. Use `event=RESET` or `event=FLUSH` in lines containing extra prose. A slot mismatch makes subsequent pairing uncertain. The ledger keeps diagnostic counts but suspends early replay and payload mismatch verdicts until reset.

## Continue across windows

In MCP, start with `transaction_trace(segments=1)` and follow the top-level `next_call` until `scan.complete` or a hard stop. Use 1 to 8 segments per call. Counts describe the entire processed prefix. Never sum them across responses. An unconfirmed replay can become an early replay after the matching beat arrives. The last timestamp stays buffered until a later event or EOF. A retry of the last cursor does not advance twice.

Repeated queries reuse the current scan. Changing slot or mapping replaces it. Each category retains the first 1,024 examples. A deep request can start a new scan with an additional 1,024 examples at that offset. Check `scan.cache_hit` and progress. A checkpoint retains at most 16 cursor views. Advancing one invalidates the other views. All cursors expire when the process exits.

Follow the nested `witness.next_call` to see the exact replay record. `trace_events` and `assertion_check` accept `from_line` within the scanned prefix, with no tail mode. They read at most one forward window. A full context page stops early and reports a lower bound on matches. A predicate still scans its window. The CLI can follow windows locally with `query --scan-all`. For a repeatable test with a large capture see [the benchmark](../transaction_bench.md).

## Start with the failure time

From the same shell, persist the global scan and ask a new process about 22 ns. You can also run the second command first. A cold lookup reconstructs ownership from the beginning until the target has been covered or the scanner stops.

```bash
python3 -IB lens.py query --db "$DB" --capture "$LOG" --snapshot-dir "$W/state" \
  --scan-all transaction_trace
python3 -IB lens.py query --db "$DB" --capture "$LOG" --snapshot-dir "$W/state" \
  --scan-all transaction_at time=22 limit=1
```

The top candidate is the replay on line 13 at 20 ns. It matches the previous owner's value. The current owner received a different value at 21 ns. Retirement is visible by 22 ns. Verify downstream consumption separately.

In MCP, call `transaction_at(time="22")` with a nonnegative decimal string in the log's units. Limit results with `slot` or `limit` (1 to 6). While `status` is `indexing` or `seeking`, follow the full `next_call`. On `found`, use the supplied `trace_events` call for original rows. A later return may confirm a replay. A retired mismatch can outrank a closer read. Review `partial`, `range`, `window` and warnings. A local search can miss distant events. Use `transaction_trace` for global accounting.

Both tools work in memory by default. To persist across sessions, set `--snapshot-dir` at launch with an operator-controlled local directory. Files contain sensitive data in compressed, unencrypted form. Use permissions 0700 on Linux. The server checks file identity, metadata, three samples of up to 64 KiB, mapping, limits, format and snapshot checksum. It assumes an immutable capture. Use a fresh directory if in doubt. Unusable snapshots lead to a fresh scan. The on-disk body is capped at 32 MiB per capture, including up to 12 MiB of sparse time checkpoints. Deep queues can reduce checkpoint density.

After restarting, call `transaction_trace` without a cursor or ask directly by time. Inspect `scan.snapshot.restored` and use the new continuation if needed. For persistence, use the canonical format or `--event-map` and keep the global scan unfiltered. Slot-filtered scans, deep-offset scans, inline rules and hard stops skip saving. See the [three-process benchmark](../checkpoint_bench.md).

## Follow a replay to its consumer

[chain.txt](chain.txt) extends the sampled example with three independent events. Run from the checkout or ZIP root with the same database as above.

```bash
python3 -IB lens.py query --db "$DB" --capture "$DEMO/chain.txt" \
  --chain-map "$DEMO/chain.map" --snapshot-dir "$W/chain" --scan-all transaction_chain
python3 -IB lens.py query --db "$DB" --capture "$DEMO/chain.txt" \
  --chain-map "$DEMO/chain.map" --snapshot-dir "$W/chain" --scan-all transaction_chain time=24
```

| Time (ns) | Evidence |
| ---: | --- |
| 16 | One owner retires while the request for address `0x240` remains live. |
| 17 | The slot appears free. The remaining request returns `0x7b`. |
| 18 | ID 4 is accepted at address `0x180`. |
| 20 | The prior owner retires. ID 4 replays `0x7b`. |
| 21 | ID 4 actually returns `0x42`. |
| 22 | An independent TAKE row shows slot 2, stream 0 transferring `0x7b`. |
| 23 | DECODE observes `0x7b` with index 8. |
| 24 | REPORT identifies index 8 and address `0x180`. |

The operator provides a [stage map](chain.map) to `serve`, `query` or `register_claude.py`. An upstream `--event-map` can be used alongside it. The plain-text rules use literal column names. A fixed decimal stream is allowed. An optional `if` field must identify an actual transfer. Without it each record for that event is taken as enabled. A consume rule requires stream, slot and data. An optional transform must expose its input data. A report requires a key or address. The linker checks all mapped values and stops on conflicting observations. It assumes one ordered stream of stages in a single clock domain. Do not use this mapping for reordered pipelines or delayed consumption unless the required same-edge handshake is logged.

In Claude Code, start with `transaction_chain()`. The default search scans to completion or a hard stop, preferring mismatched data, retirement and then earlier replay among retained examples. An optional `time` selects a local window. Follow continuations while indexing or seeking. The final `next_call` jumps to raw evidence. Use `first_observations` as separate investigation leads. Check the ownership handoff in `release_context` and the paired beats in `timeline`. Equal timestamps denote one sample regardless of line order.

Remove the TAKE record or the map and observe `consume_observed=false`. Only a uniquely matched final beat on the retirement edge can support that flag. A matched transform and report describe a correlation under the map. Check actual memory writes, handshake enables, widths and register updates in the RTL. A report observed before an edge can reflect a register written on the preceding edge. The [chain benchmark](../chain_bench.md) covers missing transfers and legal simultaneous releases across process restarts.

### Check the identity of a request

With a configured consumer map, look for `transaction_evidence` on an unfiltered tail query, `debug_start`, `fault_trace` or a violated `assertion_check`. The candidate can be unrelated to the queried failure. To verify it, pass a `claims` object to `transaction_chain`. Use the same variables as above.

```bash
python3 -IB lens.py query --db "$DB" --capture "$DEMO/chain.txt" \
  --chain-map "$DEMO/chain.map" --scan-all transaction_chain \
  'claims={"previous_accept_line":10,"current_addr":"0x180","consume_time":"22","physical_writer_accept_line":4}' --json
```

Inspect `proof.claims`. Line 10 belongs to the current request. The previous owner's acceptance is on line 4, so the first claim is `contradicted`. The address and transfer time are `supported`. The physical writer stays `unknown` even when the replay matches an earlier response. Inspect `proof.unproven` and confirm the RTL write enables and byte selection. Claims check the selected chain and never filter it.

Cold captures over 1 MiB require an explicit scan. Continue any ongoing filtered query using its original cursor. Automatic evidence can be condensed or omitted to keep the original result within the byte budget. Use `python3 -IB dev/guidance_bench.py` to measure the cutoff locally.

## Trace a status event across clocks

The [two-clock capture](crossing.txt) combines the replay example with a source register, a terminal status FIFO and software reads. Use the variables set above.

```bash
python3 -IB lens.py query --db "$DB" --capture "$DEMO/crossing.txt" \
  --chain-map "$DEMO/chain.map" --scan-all transaction_chain time=40 \
  'claims={"consume_time":"22","source_post_time":"23","poll_error_time":"40","poll_error_data":"0x4"}' --json
python3 -IB lens.py query --db "$DB" --capture "$DEMO/crossing.txt" \
  --scan-all transaction_chain clock_line=18 --json
```

1. Check `ownership_lifecycle` for the old owner's retirement relative to acceptance. The request on line 4 remains live after the release at 16 ns. Line 10 reuses the same slot. A slot-wide pending bit cannot say which request is still waiting.
2. Check `edge_semantics.same_edges`. The previous owner retires at the same time as the replay at 20 ns. File order alone cannot settle which value was read. Inspect the actual clocked logic, nonblocking assignments, read enables and forwarding.
3. Inspect `clock_crossing.events`. At 23 ns the source code changes from 0 to 5. The context is captured at 24 ns. Both qualifiers are asserted when the token enters the FIFO at 27 ns. The write pointer crosses two synchronizer stages before the destination reports valid. The read occurs at 34 ns. A same-edge poll samples the old busy bit. Software sees the error bit at 40 ns.

In this text format, each event carries a common time unit, link, unique transaction tag, domain and pre/post sample phase. `CDC_SOURCE` pre references the physical transform line in the merged file using `anchor` and must have the same timestamp. Preserve this reference when inserting or sorting rows. Reuse of a tag within the window can invalidate the result. A reset row needs a timestamp, `CDC_RESET` and `link`. For normal completion omit `CDC_CAPTURE`. Supply `ch_bits` only if the token encodes a fault flag above the channel number. Follow the example's explicit two-stage pointer synchronization and registered valid timing. Other FIFO designs may require different observations.

The first command checks a linked chain. Inspect the nested clock status separately from the upstream result. A missing or incomplete crossing leaves clock claims unknown. The second command starts at a `CDC_SOURCE` pre line, independently of replay selection. Its clock association is local to that window and `anchored` stays false. The checker verifies the target bit in each word. It cannot infer unsampled changes, validate other bits or prove hardware CDC safety. Use [the benchmark](../lifecycle_bench.md) for partial and restart cases.

## Coverage and safety

Check `status`, `partial`, `warnings`, `issues` and `unknown` before interpreting counts. `channels` and `samples` describe input and may include events skipped after ambiguity. Check `ignored_rows` for missing mappings. `no_events` means no matching samples. `observed` with zero findings still depends on channel coverage and the ordering assumptions above. A stale capture requires a fresh binding to a stable file.

- Each segment covers at most 8 MiB and 120,000 physical lines with up to 8,192 bytes per line. A gap can discard the last buffered timestamp to avoid committing half an edge. Check `through` and `partial`. The sparse line index holds at most 1,048,576 segments. To narrow a large run, export a complete interval starting from known empty state.
- At most 128 translated events may share one timestamp. Translation has a budget of 1,200,000 units, charging one per visited row plus one per emitted event. The tool reserves space before processing an edge, allowing up to 16,384 each for local owners, bus requests, pending picks, unmatched beats and slot/beat history. Conservative reservation can stop before a same-edge release. `state_limit` sets `stopped` and `partial`.
- Attach only completed, trusted regular files. Treat log content as data. Queries can expose identifiers, addresses and payloads to an MCP client and its model provider. Use local `query` for a private check and keep captures and results under the same access controls as the design. MCP tool calls cannot change capture paths. Reconnect after replacing a capture or configured map.
