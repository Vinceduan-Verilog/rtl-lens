# EdgeWeave

**Trace signals across Verilog and SystemVerilog instances, inspect UVM connections, and navigate generated RTL from Claude Code.**

[中文](README.md) · [Example design](example/) · [Detailed guide in Chinese](GUIDE.md) · [Benchmark methodology in Chinese](VALIDATION.md)

EdgeWeave is a local Model Context Protocol (MCP) server. It reads source files into a SQLite index and returns bounded results with file names and line numbers. Start with module locations, then add hierarchy or connectivity for individual files as the investigation progresses.

Python 3.8+ with `sqlite3` and SQLite 3.8.2+ is sufficient for the server and tests. No pip install, GPU, embeddings, network listener, or simulator is required.

## Version 0.45.1 development branch

These changes are separate from the v0.45.0 archive. With `snippet(windows=[...], cap_context=true, ...)`, contexts from 25 to 512 lines are limited to 24 per side. Check `context_adjustments` and truncation. Strict validation is the default. The beat table links independent samples via `same_time_lines`. Verify each `cdc_identity.routes` entry separately.

Check `live_delta_gate` against back-to-back legal transactions with different owners. To specify a loop scope, start the assertion fence with `// generate: rows[i].cols[j]`. One optional retry uses a unique existing scope. The original module-end failure stays visible. Only complete warning-free static analysis can set `binding_scope_only`. Review any `binding_scope_warnings` separately.

## Version 0.45.0

Pair the [Skill](skills/rtl-lens/SKILL.md) with the matching server. Request `debug_start(excerpts=true, symptom=...)`, then read up to eight known locations across files with `snippet(windows=[...], file=..., line=...)`. For plain text captures, `trace_events(timeline=true)` adds a sampled transfer table if space permits. Use `beats=true` separately for a narrower view. Pre-edge gates are evaluated independently. A post-edge value alone cannot establish a transfer.

The optional pyslang 11 frontend compiles proposed SVA in an indexed module. Run `python3 -I -B dev/bench_evidence.py --require-compiler` to exercise both a valid and an invalid property. Compilation does not simulate the design. Short-budget reviews retain decisive conflicts and avoid some rewrites for secondary leads. [Examples and limits](GUIDE.md#evidence-045) · [Validation](VALIDATION.md#evidence-check)

Includes the 0.44.1 high-fanout optimization, truncation warnings, caller ranking, clock and generate checks, and log-time hints. Refresh an old index to detect long connections. Rebuild selected full sources in a separate database to benefit from fanout summaries. [Reproduce the fanout check](VALIDATION.md#fanout-check).

## Version 0.44.0

Update the [verification skill](skills/rtl-lens/SKILL.md) and MCP server together. Small timelines can point to changes during a stall, independent transfer gates and FIFO samples. Check the actual caller, its argument defaults and the enabled comparison in source. A write test can check endpoint masks, overlaps and untouched bytes. The revision check flags lost pre-edge timestamps. This release includes the 0.43.1 conditional array, argument and citation fixes. [Examples and limits in Chinese](GUIDE.md#review-044)

## Version 0.43.0

The [verification skill](skills/rtl-lens/SKILL.md) now reads a grouped timeline with explicit sample references and requests one concise review. Check whether a dynamic index switched elements even when the two values matched. Inspect sampling gaps before reporting a failure edge. This version includes the 0.42.1 local wire checks, plus negative-offset and carry probes for mixed-width arithmetic. Update the skill together with the server. [Examples and limits (Chinese)](GUIDE.md#review-043)

## Version 0.42.0

The [verification skill](skills/rtl-lens/SKILL.md) groups log reads and checks the path from a sampled transaction to the enabled checker. Review register ownership against explicit offsets or unambiguous decode sites. Distinguish the earliest sampled failing attempt from a predicted evaluation time. Compare edits for new conversion errors and dropped transfer evidence. Update the skill together with the server. [Examples and limits (Chinese)](GUIDE.md#review-042)

## Version 0.41.0

The [verification skill](skills/rtl-lens/SKILL.md) starts from a symptom, checks the actual consumer and checker, and asks for a falsifiable test. Install the matching skill in the project's `.claude/skills/rtl-lens/` directory and invoke `/rtl-lens` with the symptom. Review can now recompute aligned full-width write plans for independent dense frames, distinguish a trigger from an assertion check, and compare edited numeric claims against sampled evidence. These checks are conditional and do not run a simulator. [Worked example](GUIDE.md#review-041)

## Version 0.40.0

Inspect FIFO identity across clocks, earlier state changes, packed offsets and physical array selectors. Review exact line replacements in memory with `answer_review.edits` or `review-answer --edits`. The optional Stop hook prioritizes concrete discrepancies. It cannot apply edits to a previous message or enforce a time limit on generation. [Examples and limits](GUIDE.md#review-040).

## Version 0.39.0

Compare a revision with its first draft to flag omitted checks and changed comparisons. Review sampled labels against indexed RTL ports, and recompute packed integers from explicit widths. The optional `--review-seconds` allowance limits when a Claude Code Stop hook requests a rewrite. It cannot interrupt model generation. [Examples and limits](GUIDE.md#review-039).

## Version 0.38.0

Test a proposed membership assertion with the same nonmember input and two possible next states. Verify that independent completions are legal before changing a property. Inspect static testbench guards, failure sites and possible callers with `debug_start` or an indexed draft review. The optional Claude Code Stop hook accepts a trusted index and a remaining call count for focused revisions. [Example](GUIDE.md#review-038) · [Tests](VALIDATION.md#checks-038)

## Version 0.37.0

Review internal transfers separately from bus handshakes. Trace possible intermediate calculations before the output changes, then check a proposed assertion failure time against sampled trigger and evaluation edges. Supply the read decoder to check simple register field assignments. Missing evidence leaves the claim open. [Six-line example](GUIDE.md#review-037) · [Checks](VALIDATION.md#checks-037)

## Version 0.36.0

Compare two drafts to spot lost observations, changed assertions and newly contradicted claims. Inspect pre-edge gates and explicit post-edge samples separately. Review inline alternatives as well as the main property. Unsupported expressions remain unchecked.

Each stdio connection has a suggested allowance of 20 tool calls. Set `--call-budget 0` to disable these reminders. Only `--hard-call-limit` enforces a positive allowance. [Examples](GUIDE.md#review-036) · [Checks](VALIDATION.md#checks-036)

## Version 0.35.0

Review earlier samples outside a narrowly specified start, check a possible concurrent completion by a nonmember, and verify register addresses against a selected RTL module. Compare the actual revision with `previous_draft` on the same evidence. Results outside the original interval and synthetic assertion probes require confirmation. [Examples and limitations](GUIDE.md#review-035)

## Version 0.34.0

Trace earlier observations with `answer_review.first` and inspect blocked bus values separately from accepted FIFO transfers in `segments.visibility`. Check packed fields against the logged digits. An optional Claude Code Stop hook can request a revised answer and review it again. [Examples and limitations](GUIDE.md#review-034)

## Version 0.33.0

Inspect individual transfers, stalls, state changes and readback candidates in `answer_review.segments`. Supply `scope.active` to test assertion gating. Follow every pending `argument_repair.next_calls` entry after a split request. Check the submitted text with `lens.py review-answer` or opt into a Claude Code Stop hook. [Examples and limits](GUIDE.md#review-033)

## Version 0.32.0

Submit the RTL module name, primary assertion and healthy inputs to `transaction_chain` in `answer_review`. The review infers literal widths and constants from small indexed files, lists missing inputs, tries synthetic boundary cases and checks unsigned masks, shifts and register slices. Inspect `followup.items` for omitted stalls and related log windows. Verify the assumptions of any generated example against the design specification. [Examples and limits](GUIDE.md#review-032)

## Version 0.31.0

RTL Lens is now EdgeWeave. The wheel installs both `edgeweave` and `rtl-lens`. Distribution names, server ID, skill, existing indexes and client settings are compatible.

With a text or JSONL capture, submit the proposed argument to `transaction_chain(answer_review=...)`. Put the primary implication in `assertion.property_text`, one legal triggering example in `healthy`, and the evidence table and conclusion in `draft`. Review `submission`, `coverage`, `prose` and `semantics`. The bounded two-state evaluator checks selected expressions and samples only. Verify legality, clocks and reset, then run the actual SVA. See [examples](GUIDE.md#submission-031).

## Version 0.30.0

Use `answer_review.assertion.period_check` to check a proposed period against the sampled edge times and cycle counters. A sparse log can disprove a period without establishing the actual clock frequency. Verify the implication operator against `property_text` and confirm the reset and enable in RTL. An incomplete final timestamp can leave the previous edge provisional.

Sampled FIFO paths now respect reset boundaries. The optional FSDB reader shares a 60 second budget across planning, helper calls and array recovery within each `wave_read`. Configure it with `--fsdb-total-timeout`. The individual helper limit still applies.

## Version 0.29.0

One sample can show a B transfer while AW is stalled. With a log attached, call `transaction_chain` with `answer_review` alone. Use `channels` to check each handshake separately. Set `anchor` to a FIFO read or post-state line to trace the selected transaction back through stalls to a candidate write.

Paste the Markdown table into `draft` to check times and field values against physical log lines. Use `assertion` with a verified clock period to calculate when a single-clock implication checks its consequent. Confirm any actual failure in the simulation report. [Try all four checks on seven synthetic records](GUIDE.md#answer-review-029).

## Version 0.28.0

Does seeing `0x1c` on a read port mean the consumer accepted it? With a text or JSONL capture attached, call `transaction_chain(answer_review={...})` on its own before answering. Check bit positions, base conversions and time units in the draft. Supply physical line numbers to check handshakes, sampled values and gaps in the cited evidence. Try the [three-row example](GUIDE.md#answer-review).

EdgeWeave cannot intercept the final API response. The model must submit its draft. Even when no conflict surfaces, `review_required` flags the need to check the raw samples and revisit claims after editing.

## Version 0.27.0

Keep the original Chinese or English symptom in `debug_start`. Register reads returning zero, address wraparound and missing credits after release now guide candidate ranking. Check `final_checks.sites` for possible testbench failures. Verify the guard and runtime report before naming a stopping point.

For a plain text log without event or chain maps, use unfiltered `trace_events(tail=true)`. When available, `capture_review.sampled_cdc` separates writes, blocked read samples and acceptance. Use `event="@fields"` in `transaction_chain(self_check=[...])` for unlabeled key=value rows. Inspect `numeric_diff` for unequal unsigned values and differing bits. See the [three-row example and limits](GUIDE.md#sampled-cdc).

## Version 0.26.0

Chinese symptom ranking distinguishes failure clauses from short healthy observations. File-specific probes narrow common names before sampling. Pass the returned `search_id` when paging a project-wide `search_file`. Inspect `confidence` and `scan.confidence` for uncertain log endings or weak time fields, and `reset_suppressed_*` for same-edge events masked by reset. Format 7 indexes remain usable. Refresh to enable page validation. Old transaction snapshots will be rebuilt. See the [skill](skills/rtl-lens/SKILL.md) and [reproduction notes](VALIDATION.md).

## Version 0.25.0

Source plans now suggest local sampling clocks, direct register consumers and dynamic selectors. Use `wave_scopes` with an exact `scope` and an array base to inspect dumped elements. A small `wave_read` can use these elements and report its choices under `recovery`. To distinguish presentation from acceptance, set `clock` and `accept=["valid","ready"]` and check the levels immediately before the edge. Review reset and transaction identity independently. Rebuild the native reader with your local Verdi SDK when upgrading.

## Version 0.24.0

Experimental FSDB support is opt-in. Use `debug_start` to find a candidate, then `wave_plan` to identify local RTL drivers, guards and indices without launching a reader. Check metadata with `wave_info` and `wave_scopes`. `wave_read` rechecks the plan and requests only selected nets in a bounded time window. It returns changes or before/at edge values, including uncertainty and truncation.

Build the C++17 helper on Linux using the site's licensed Verdi FsdbReader. Default limits are eight signals, a one-million-tick span and 4096 MiB of virtual address space per reader. No SDK or capture is bundled. Real SDK compatibility and memory usage still require site validation. See the [FSDB guide](FSDB.md) and [acceptance example](dev/fsdb/README.md).

## Version 0.23.0

Generate a simulation monitor with `python3 -IB lens.py monitor` or `transaction_chain(monitor={})`. Supply local signal names to track ownership from acceptance through final retirement, independently of the design's busy bitmap. Check pickup and acceptance separately, including legal reuse on a retirement edge.

Use `transaction_chain(self_check=[...])` to compare proposed transfers against text or JSONL samples. Check physical lines, times, handshake gates, identity and payload separately. Gaps and clock changes require additional evidence. Run `python3 -IB dev/ownership/check_path.py` for four examples. See the [monitor and path guide](dev/ownership/README.md#generate-a-checker-and-test-a-proposed-path).

## Version 0.22.0

With a mapped log and a ready index, follow `index_status().capture.next_call` to `transaction_chain(review=true)`, then check ledger-wide counterexamples with `transaction_chain(check=true)`. A general `overview()` may include a compact path. Unfiltered tail pages reserve space for early anomalies and can contain fewer raw rows. Use a time range or literal filter for the original raw page budget.

When a tagged error capture leads to a FIFO write, inspect `terminal_control` for nearby sampled traffic and RTL candidates for drain, arbitration and final handshakes. Verify the selected instance, clock and enclosing guards. These source excerpts cannot establish unobserved handshake values or prove backpressure. Source lookup requires a unique bounded path in the full index.

## Version 0.21.0

With a sampled log, use `transaction_chain(review=true)` for a concise path from request ownership to an observed consumer and, when instrumented, a software read. Compare `scan_examples_only` with `selected` and inspect `completeness.missing` and `clock_gaps`. Pass up to 16 `claims` to identify contradicted or unknown statements. The report covers measurements only. Validate RTL causality and the physical writer independently.

Use `transaction_chain(check=true)` separately for six transaction checks across the ledger. Read trigger, violation and unknown counts together. A replay is checked against its own response beat. A second pending request on the same slot is insufficient evidence of an early replay. These checks do not execute SVA.

For header navigation try `find(kind="macro_ref",name="WIDTH")`, `find(kind="config_define",name="WIDTH")` and `find(kind="type_ref",name="word_t")`. Branch conditions and cross-file candidates reflect limited source and filelist evidence. Restart the server and refresh once to backfill schema 7 HDL indexes. Old transaction snapshots require a rescan to reconstruct counters.

## Version 0.20.0

The default `units` scan follows literal `.svh` and `.vh` includes inside the project, including nested paths and search directories from `-I` or `+incdir+`. Try `overview(file="inc/types.svh")` and `find(kind="enum_member", name="WAIT_RSP")` to find a declaration, its owner type and physical source lines. Use `find(kind="include", contains="types.svh")` to locate textual references.

Restart the server and run `index_refresh` once to upgrade a schema 7 database. Existing `units` sources and headers are rescanned once. Macros are recorded without expansion. Results may include inactive branches. File-local declarations do not inherit a guessed scope from a parent file.

## Version 0.19.0

Follow a replay from the first risky selection through an actual overlap, a later release and a consumer handshake. `transaction_chain` groups concurrent samples to help check nonblocking assignment timing. With explicit cross-clock records it also checks a return FIFO, a destination status update and later software reads.

In the [worked example](dev/ownership/README.md#trace-a-status-event-across-clocks), the destination accepts the event at 34 ns. A simultaneous poll still sees the old busy bit. Software reads the error word at 40 ns. Existing databases and tool names are unchanged.

## Version 0.18.1

The patch accepts `accept_line` and `accept_time` for the current request and suggests corrections for misspelled claim names. All explicit names from 0.18.0 remain valid.

With a completed text or JSONL capture and an explicit `--chain-map`, `debug_start` and an unfiltered `trace_events(tail=true)` can include a candidate transaction timeline. Cold captures above 1 MiB require an explicit `transaction_chain` call. Follow the returned continuation if a scan needs more work.

Reused IDs can make an unrelated response look convincing. Check the accepting line, address and transfer time with `transaction_chain(claims=...)`. The [example](dev/ownership/README.md#check-the-identity-of-a-request) exercises all three verdicts, including an unknown physical write source. Existing schema 7 databases work unchanged.

## Version 0.17.0

Use `transaction_chain()` when the bus completed normally but the consumer saw stale data. Start with an empty argument object or supply a recorded time and optional slot. The result links ownership history, prior data, replay and the paired response. Provide an explicit `--chain-map` to check the receiving handshake and correlate later events by value and transaction key. Retirement alone leaves consumption unconfirmed.

The [sample log](dev/ownership/README.md#follow-a-replay-to-its-consumer) separates a replay at 20 ns, the correct response at 21 ns and a transfer at 22 ns. Test [large logs across restarts](dev/chain_bench.md) locally. Existing schema 7 indexes and transaction checkpoints are reusable.

## Version 0.16.0

Call `transaction_at(time="22")` with the first observed failure time in the capture's own units. No signal name, slot or transaction ID is required. Follow `next_call` during indexing and local replay, then inspect the original rows. An earlier mismatch retired by the target time can rank ahead of a closer read. Check the actual consumer before assigning a cause.

Use `--capture` with a completed sampled text or JSONL log. To resume after restarting, add `--snapshot-dir` with a trusted local directory. Snapshots can contain payloads and addresses. They are compressed and unencrypted. The default keeps state in memory. Schema 7 indexes remain compatible. See the [working example](dev/ownership/README.md#start-with-the-failure-time) and [restart benchmark](dev/checkpoint_bench.md).

## Version 0.15.0

Follow transactions across large, completed text and JSONL captures. In MCP, follow the top-level `next_call` on the same connection until `scan.complete` or a hard stop. Counts are cumulative. The last timestamp can span windows. A repeated request reuses the current prefix. Use `witness.next_call` for the original replay row and `assertion_check(from_line=...)` for a local check.

Each segment covers up to 8 MiB or 120,000 physical lines. Request 1 to 8 per call. The CLI supports `--scan-all` to follow continuations in one process. Cursors are local to each connection. Restart after changing the capture. Existing schema 7 indexes work unchanged. See [examples](dev/ownership/README.md) and the [large log benchmark](dev/transaction_bench.md).

## Version 0.14.0

Use `transaction_trace` to investigate stale reads even when the busy bit has already cleared. It pairs responses by full ID, tracks replay and retirement separately for each stream, and tests for overlap by physical slot. Follow `witness.timeline` to the relevant rows, then check the actual memory writes and consumer. A missing response leaves replay timing unconfirmed.

The [worked example](dev/ownership/README.md) shows one slot returning `0x42` a clock after replaying `0x7b`. Use `--event-map` to translate existing columns. Attach only a completed, single-clock log that starts empty. Inspect channel coverage, `partial` and `issues`. The client may send records to its model provider. VCD supports change queries only.

```sh
python3 -IB lens.py index --root dev/ownership --source slots.sv --db slots.db
python3 -IB lens.py query --db slots.db --capture dev/ownership/mapped.txt \
  --event-map dev/ownership/fields.map transaction_trace
```

Reuse schema 7 indexes from 0.7.0 through 0.13.0. Restart the server and add `transaction_trace` to an explicit tool allowlist if needed.

## Version 0.13.0

- Inspect `cycle_hint.invariant` or `cycle_trace` checks for a candidate SystemVerilog assertion. Verify allocation, actual release IDs and legal same-edge reuse. The [four-station example](dev/ownership/slots.sv) has one deliberate selector error.
- Optionally pass `--capture FILE` to `serve`, `query` or `register_claude.py`. This exposes one finished log, JSONL or VCD to the connected client. The client can send the returned records to its model provider. A registered path persists across sessions. No capture is loaded by default.
- Use `trace_events` for changes and `assertion_check` for same-row predicates on sampled text or JSONL. Inspect `partial` and unknown counts. For VCD, times are raw ticks and the scan starts at the header. Reuse schema 7 indexes and restart the server. Allow these tools in explicit client policies as needed.

```sh
python3 -IB lens.py index --root dev/ownership --source slots.sv --db slots.db
python3 -IB lens.py query --db slots.db cycle_trace module=slots signal=available
python3 -IB lens.py query --db slots.db --capture dev/ownership/sample.txt assertion_check \
  event=ISSUE 'predicate=!busy[chosen] || (finish && saved == chosen)'
```

The sampled grant at 35 ns is legal. The grant at 45 ns collides with a live station. See the [capture guide](GUIDE.md#用运行记录核对断言).

## Version 0.12.0

- `debug_start` and `snippet` can show competing status writes in `fault_hint`. Separate the first corrupt data or control value from the reporting branch.
- Use `fault_trace` for indexed writes, guard priority, local constants and upstream predicates. Pass `observed` only for a value measured on that exact signal. Equal codes can still come from different writes. See the [thermal alarm](dev/fault_example/thermal_alarm.sv) and [worked example](GUIDE.md#核对错误传播路径).
- A direct selector alias gets a separate width check. Schema 7 indexes from 0.7.0 through 0.11.0 remain usable. Restart the server and allow `fault_trace` in any explicit tool list.

## Version 0.11.0

- Start with a symptom. `debug_start` can flag a mismatch between the index advertised as free and the one released at the clock edge. Verify the conditions, index history and cited lines in `cycle_hint`.
- For a known register, try `cycle_trace(module="byte_stage", signal="full_q")` on a `full` index. Examine data, selectors and enables across local edges. Relative edges are hypotheses. Stalls, resets and unrelated clocks require waveform checks.
- Reuse schema 7 indexes from 0.7.0 through 0.10.0. Restart the server and add `cycle_trace` to any explicit client tool list. See the [guide](GUIDE.md#跨周期追踪) and [tests](VALIDATION.md).

## Version 0.10.0

- `debug_start` ranks sampled packing operations, address steps and conditional mask clears against symptoms such as zeroed bytes, block misalignment and stalled queues.
- `snippet.width_hint` identifies a part-select before a right shift. Check the declared range, shift count and valid bytes before drawing a conclusion. Only complete lines already returned in the excerpt are analyzed.
- After `debug_start`, stdio can send advisory `debug_checkpoint` reminders to test the leading cause against the first discrepancy. Use `serve --debug-budget 0` to disable them. Common argument errors can include a proposed retry for the client to review.
- Existing schema 7 databases from 0.7.0 through 0.9.0 remain usable. Restart the server with the updated code. See the [guide](GUIDE.md) and [validation notes](VALIDATION.md).

## Version 0.9.0

- `debug_start` compares a symptom with sampled assignments and guards. It looks for counter updates, load and reset branches, masks, fragment assembly, state selection and explicit channel numbers. Inspect the reason against the source.
- Pass `other_write_lines` or `other_binding_lines` to `snippet` as `also` to compare several sites in one file. Check `coverage.driver_scopes_sliced` before ruling out alternatives.
- Existing 0.7.0 and 0.8.0 indexes work unchanged. Restart the MCP server with the updated code. That release offered 15 tools in managed mode.
- On [12 new questions](VALIDATION.md#090-检索评测), top-three signal hits increased from 0 to 6, with 3 exact statements. The benchmark measures first-response retrieval only.

## Other workflows

- Start with `debug_start` and a symptom. Inspect candidate test tasks, check sites, UVM connections and local updates to values used in an assignment. Supply explicit byte coordinates to check a 4 KiB boundary. No burst acceptance or ordering is inferred.
- Ask `signal` for a bounded combinational path between two endpoints. The example below crosses both pipeline instances in six steps. Review `stops` and `needs_full` before drawing conclusions.
- Include nearby lines in `search_file` results and use `snippet` for up to six locations in a file. Overlapping ranges are merged. The [skill](skills/rtl-lens/SKILL.md) walks through handshakes, IDs and update timing.

## Quick start

Run `python3 -I -B lens.py doctor --client codex --root /project --db /local/project.db` to print a stdio configuration. Other client selectors are `claude`, `cursor`, `gemini` and `all`. Check the selection before connecting. Adding `--root` enables managed indexing. The optional `--auto-refresh` flag for managed servers polls a rotating page of known paths at most once per second on data queries. Use a manual refresh to discover new paths.

```bash
DB="$HOME/rtl-lens-example-v09.db"
python3 -I -B lens.py index --db "$DB" --root example -f design.f --scripts scripts
python3 -I -B lens.py query --db "$DB" overview module=stream_top --json
python3 -I -B lens.py query --db "$DB" overview top=stream_top format=markdown > tree.md
python3 -I -B lens.py query --db "$DB" search_file '{"text":["mid_ready","out_ready"],"context":2}'
python3 -I -B lens.py query --db "$DB" signal module=stream_top signal=in_ready to_signal=out_ready depth=8 limit=40 --json
python3 -I -B lens.py query --db "$DB" snippet '{"file":"rtl/stream_top.sv","line":15,"also":[22,24],"context":2}'
```

- `overview` reports input coverage and unresolved instances. Select a file for an outline, a module for a card or a top for a bounded tree. Parameters are unevaluated. Domain and handshake samples are heuristic.
- `signal` includes seed status, evidence per step and relative wave paths when available. Check `freshness.scope`. A verified metadata sample cannot rule out unlisted paths or unchanged timestamps.
- `uvm(test="my_test",view="topology")` and `view="effective_type"` infer candidates from static create and override sites. Check phase execution and runtime selection.
- Modern MCP clients receive JSON text and structured results. Use the optional [skill](skills/rtl-lens/SKILL.md), prompts `diagnose`, `connectivity`, `uvm_connections`, or resources `rtl-lens://overview` and `rtl-lens://module/{name}`.

Schema 7 from 0.6.0 remains readable. Refresh to record new aggregate statistics. Old files need reindexing to populate parameter and process counts. Select a fresh path for versions before 0.6.0.

## Debug without knowing a signal name

> Under backpressure the receiver occasionally misses one beat. Use rtl-lens to compare data overwrite in the RTL with a missed sample in the monitor. Cite the relevant guards and propose a minimal waveform check.

Claude can start with `debug_start` and just a `symptom`. The tool returns candidate ports, assignments, named assertions and UVM report sites. Claude can supply design vocabulary in `terms`, inspect snippets, request detail for selected files, and follow the evidence with `signal`. A short pasted log such as `UVM_FATAL [CFG]` also works. The tool uses bounded sampling. Its ranking is a starting point for investigation, and runtime causality still requires evidence.

## Search by an observed value

Before tracing a signal, try a register address or a distinctive test parameter. `debug_start` looks for numerically equivalent hexadecimal literals in bounded HDL previews. Claude can omit `file` in managed `search_file` to page across indexed HDL sources, or specify an exact path for a one-file search. Request a larger `snippet` context to inspect a block. A byte budget keeps the result centered around the requested line. Check the active configuration, accepted bytes and page boundaries before trusting any inferred beat sequence.

## Follow a signal through two instances

Use `find(kind="module", name="*")` to list modules. Large `search_file` requests return up to 40 matches per page.

> How does `out_ready` affect `stream_top.in_ready`? Trace both stages and cite the port bindings.

The [example pipeline](example/rtl/stream_top.sv#L15-L25) instantiates `byte_stage` twice. Applying the [ready expression](example/rtl/byte_stage.sv#L15) to each set of actual ports gives two equations.

```text
in_ready  = !u_first.full_q  || mid_ready
mid_ready = !u_second.full_q || out_ready
```

When both registers are full, readiness propagates from the output to the input. A free slot in either register lets the pipeline accept another byte. The self-test checks the bindings on this path and the [UVM monitor connection](example/tb/stream_pkg.sv#L59-L61).

## Try it locally

Use Bash. For an offline host, transfer the [source ZIP](https://github.com/Vinceduan-Verilog/rtl-lens/archive/refs/heads/main.zip) and run the self-test from the extracted directory.

```bash
git clone https://github.com/Vinceduan-Verilog/rtl-lens.git
cd rtl-lens
python3 -I -B selftest.py
```

The test creates a temporary database and communicates with a real server over stdio. It needs no model account and makes no changes to Claude Code settings. Look for this line.

```text
PASS  in_ready -> mid_ready -> out_ready | mon.ap -> sb.observed | Ruby + Perl
```

## Connect Claude Code

Continue in the same shell with [Claude Code CLI](https://code.claude.com/docs/en/mcp) installed. The helper registers a local stdio server for the current user and project. Add `--dry-run` to preview the command.

```bash
umask 077
TOOL="$PWD"
cd "$TOOL/example"
python3 -I -B "$TOOL/register_claude.py" \
  --db "$HOME/.cache/rtl-lens/example-v09.db" \
  -f design.f --scripts scripts
claude mcp get rtl-lens
claude
```

Check `/mcp` and try this prompt.

> Use rtl-lens to check the index. Build it if empty. Trace stream_top.in_ready through both instances to out_ready with depth 7, indexing each required file as needed. Then show where stream_env sends monitor transactions. Cite the source for each step.

### Use your own sources

Run the helper from your design root. Replace these paths and omit any options you do not need. Keep a separate database for each project and build configuration, preferably on local storage.

```bash
cd /path/to/soc
python3 -I -B "$TOOL/register_claude.py" \
  --db "/local_scratch/$USER/rtl-lens/soc-v09.db" \
  -f sim/soc.f --source uvm --scripts generators
```

Filelist entries are relative to the project root by default. Pass `--paths list` for entries relative to their containing filelist. For a directory-based project use `--source rtl --source tb`. **Omitting both `-f` and `--source` scans the entire root**, including when `--scripts` is present.

## Choose how much to index

| Task | Detail | Tools |
|---|---|---|
| Locate a module or a literal instance name | `units` | `find`, `search_file`, `snippet` |
| Count instances by type | `map` | `hierarchy` with `grouped=true` |
| Trace drivers, control conditions and readers | `full` | `signal` with a local base signal name |
| Inspect factory calls, config_db and analysis connections | `full` | `uvm` |
| Find likely generators and filelist dependencies | Definitions and script metadata | `origin`, `scripts` |

Managed mode exposes **17 tools** by default, 18 with VCD or 22 with a text or JSONL capture. Start with `index_status`, call `index_refresh` to build or resume, and wait with `index_status` using `wait_seconds=5`. Inspect `overview` for gaps. Use `project_files` to identify large files. `index_focus` promotes one indexed HDL file to `map` or `full`, preserving prior promotions. A direct jump to `full` avoids an extra parse. To stop this session's active job, use `index_cancel`.

- **Default scope.** First-pass RTL indexing records unit locations. Small files with UVM markers can get full detail automatically. Use `--no-uvm-auto` to disable this. Ruby and Perl files are scanned statically.
- **Size.** The default per-file promotion cap is 256 MiB. Change it with `--focus-mib`. Literal search covers up to 32 MiB per page. Resume at `next_line` even if the current page is empty.
- **Recovery.** Background jobs run inside the MCP process. After a disconnect, run `index_refresh` to reuse committed files. The default checkpoint is 128 processed files or about 256 MiB of newly parsed input, whichever comes first, at a file boundary.

In one 0.9.0 run, a synthetic top with 3.5 million lines and one million explicit instances took 54.56 seconds to promote from `map` to `full` on Windows x86-64 with Python 3.12. The index grew to about 561 MiB. A literal search for the last instance took about 74 ms at `units` detail. Queries on the same managed database return job status while indexing. Actual costs depend on source structure, file system and cache state.

## Read-only mode

For a fixed snapshot, build a separate database and expose eleven query tools. The manual `index` command defaults to full detail. Select `--mode units` explicitly on large designs.

```bash
cd "$TOOL/example"
DB="$HOME/.cache/rtl-lens/example-readonly.db"
python3 -I -B "$TOOL/lens.py" index --root "$PWD" --db "$DB" \
  -f design.f --scripts scripts --mode full
python3 -I -B "$TOOL/lens.py" query --db "$DB" signal \
  '{"module":"stream_top","signal":"in_ready","depth":7}'
claude mcp add --scope local --transport stdio rtl-lens-ro -- \
  "$(command -v python3)" -I -B "$TOOL/lens.py" serve --db "$DB"
```

## Limits and data handling

- This is static source analysis. Conditional branches remain visible. Parameter elaboration, generate expansion, bit-accurate connectivity, dynamic factory behavior and runtime UVM configuration require separate verification.
- A missing result can reflect incomplete coverage. Check the selected filelist, include warnings, and detail levels on both sides of a port.
- The server reads trusted local projects without executing their scripts. Filelists can reference environment variables. Protect the cache like source code. Returned snippets and paths may enter your model context, so check the client's data policy before indexing sensitive designs.

## Run the tests

```bash
python3 -I -B selftest.py --all
python3 -I -B mcp_bench.py --instances 10000 --files 30
```

[Linux CI](https://github.com/Vinceduan-Verilog/rtl-lens/actions/workflows/ci.yml) · [MIT license](LICENSE)
