# Benchmark a downstream transaction chain over MCP stdio

From the checkout root, run with Python 3.8 or later. The script uses the standard library and the [transaction benchmark helpers](transaction_bench.py).

```bash
python -I -B dev/chain_bench.py
python -I -B dev/chain_bench.py --lines 2000000
```

The default capture takes 24 MB. Two million lines take 192 MB. Use `--work-dir DIR` to choose an existing parent for the temporary files. The minimum is 174,765 lines. The script generates its own logs, mapping and snapshots, cleans up on exit and prints one JSON object on success. Failed checks exit with an error, including under optimized Python.

## Data and acceptance checks

Each 96-byte row includes one LF. A physical 8 MiB scan segment holds 87,381 rows. Most background traffic uses two interleaved streams with two beats per request. Let **k** be the retirement line at a segment boundary. The default is 87,381.

| Physical line | Sample time in ns | Expected evidence |
| --- | --- | --- |
| k − 4 and k − 3 | k − 4 | Slot 3 passes from stream 2 to stream 1. The new accept appears before the old retire in file order. |
| k − 2 | k − 2 | ID 5 replays 12. |
| k − 1 | k − 1 | Its own response carries 22. |
| k | k | Stream 1 retires slot 3. |
| k + 1 through k + 87,381 | absent | An entire segment of unrelated PAD rows. |
| k + 87,382 | k | TAKE records the active handshake on slot 3 with value 12. |
| k + 87,383 | k + 1 | DECODE records input 12 and key 7. |
| k + 87,384 | k + 2 | REPORT identifies key 7 and address 256. |

The map fixes the TAKE stream to 1 and checks its fire field. Only recorded values and transaction identities support the downstream links. The benchmark cannot establish a physical RAM writer or a causal relationship in RTL.

1. **Cold scan.** Follow each returned `transaction_chain` cursor on one MCP connection. Check segment and line progression, snapshot saves and the absence of premature timelines. Require exactly one early replay and one mismatch, zero overlaps and zero retirements with a survivor. Validate the expected transfer, transform and report with their original lines and times.
2. **Restart.** Close the server and start another on the same capture and snapshot directory. Its first chain query must restore the scan, build the chain again and reproduce the full timeline.
3. **Repeated queries.** Repeat the global query, then query by retirement time and slot 3 twice. Both repeated calls must hit the chain cache and preserve the corresponding response except for the hit flag. The focused timeline must agree with the global one.

Two independent eleven-line controls run first. A legal same-edge release followed by a correct replay must produce `no_match`. Removing TAKE while retaining DECODE and REPORT must leave the mismatch visible with a gap and no downstream stages.

## Example measurements

One Windows run with Python 3.12.10 and RTL Lens 0.17.0 produced the following client-side timings in milliseconds. Cold time sums the segment calls. All calls include stdio and JSON. Log generation, process startup and MCP initialization are excluded. The operating system file cache stays intact. Timings vary with machine load and do not gate success.

| Lines | Segments | Cold | Restored | Repeat | Focused | Focused repeat | Snapshot bytes |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 250,000 | 3 | 2,655.670 | 219.762 | 1.169 | 504.779 | 1.313 | 118,519 |
| 2,000,000 | 23 | 26,694.905 | 229.021 | 1.471 | 503.471 | 2.137 | 1,299,316 |

The JSON report includes the capture SHA-256 digest, byte count, physical boundary lines, individual cold calls, control outcomes and event counts.
