# Benchmark a large transaction capture

Run the following from the checkout root with Python 3.8 or newer. The benchmark uses only the standard library and the repository's stdio client. Each invocation generates two synthetic logs in sequence and starts a fresh MCP server for each one.

```bash
python -I -B dev/transaction_bench.py
python -I -B dev/transaction_bench.py --lines 2000000
```

The default is 250,000 lines per case. Use `--work-dir DIR` to put temporary files under an existing directory. Allow space for one log at a time, about 23 MiB by default or 184 MiB for two million lines. The temporary directory is removed on exit. The command writes one JSON report to stdout and fails on a verification error.

## What the log exercises

Each ASCII line occupies 96 bytes including LF. An 8 MiB segment holds 87,381 complete lines. The benchmark needs at least 174,773 lines and can add up to 14 lines to keep the test sequence intact. The report gives the actual size and a SHA-256 digest per case.

Most rows are interleaved two-beat transfers on two streams with responses arriving in reverse ID order. Each 12-row block contributes two accepts, two retirements, four responses and four replays. A 27-row sequence adds five accepts, five retirements, eight responses, eight replays and one pick. Short gaps between complete blocks contain `IDLE` rows. These totals and the positions below supply the expected results independently of the transaction decoder.

Let **k** be the last physical line of the penultimate segment. In both cases line **k** accepts slot 9. Lines **k+1** and **k+2** retire its previous owner and pick the slot at the same timestamp. This legal reuse must yield one `pick_released` and no extra overlap.

| Observation | Clean capture | Fault capture |
| --- | --- | --- |
| Accepts at k−7 and k+7 | The old owner retires on the same edge | The old owner retires one edge later, giving one other-ID and one same-ID overlap |
| Slot 3, second beat | Response 22 at k−3, replay 22 at k+3 | Replay 12 at k−3, response 22 at k+3 |
| Before the last continuation | No pending replay | One unconfirmed replay, no early verdict |
| At EOF | No overlap, early replay or mismatch | Two overlaps, one confirmed early replay and one payload mismatch |

The fault replay matches the previous owner's second response at **k−9**. The benchmark checks the witness timeline and follows its supplied `trace_events` call unchanged, verifying the replay's absolute line, byte position, timestamp and text. This checks navigation and observed values. A matching payload alone cannot establish a physical data source.

## Reading the timings

All times measure client-side MCP calls in milliseconds, including stdio and JSON processing. Generation, server startup and initialization are outside the timed calls. The host file cache stays intact.

- `cold_first_ms` covers the first default `transaction_trace` in the new server. `cursor_ms` lists each continuation until EOF. `scan_total_ms` sums those calls, with no cache lookups or raw event queries added.
- `repeat_ms` measures the original query after completion. Its response must equal the completed result except for `scan.cache_hit`. `overlap_pages_ms` covers one empty page in the clean case or two single-record pages in the fault case. Each page must reuse the completed scan and preserve its progress and counts. Both overlap records are checked against the ID-specific examples from the cold scan.
- `witness.trace_events_ms` measures the separate raw lookup in the fault case. `peak_rss_MiB` is the child process's cumulative peak working set on Windows or high-water resident memory on Linux. It is `null` when unavailable.

The cases keep at most three owners live. They measure the effect of log length with a small active set. Runs on different hosts or under different loads can vary. There is no wall-clock performance threshold.
