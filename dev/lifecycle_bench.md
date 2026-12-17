# Replay, clock and software observations over MCP stdio

Run from the checkout root with Python 3.8 or later.

```sh
python -IB dev/lifecycle_bench.py
python -IB dev/lifecycle_bench.py --case sparse --rounds 1
```

The [script](lifecycle_bench.py) uses the standard library, the existing benchmark
helpers, [crossing.txt](ownership/crossing.txt) and [chain.map](ownership/chain.map).
Each round creates a temporary capture and snapshot directory. Two successive
servers share them. Each case prints a JSON line with median round-trip times
and the largest UTF-8 tool text observed. Checks run even with Python optimization.

## What the checks establish

* The first server reads six tail rows, follows the supplied transaction-chain
  call and reads the tail again. The selected request replays before its own
  response on the same edge as the previous owner's retirement.
* The second server restores the scan from disk. The timeline, lifecycle,
  clock samples and edge observations must agree with the first server.
  The next call must hit the chain cache.
* A query for slot 2 at 40 ns tests seven claims. On the linked capture the
  source post sample is at 23 ns, the captured code is visible at 24 ns,
  the destination updates at 34 ns, and the error poll returns 4 at 40 ns.
  The proposed 24 ns source post time is contradicted. Physical writer
  identity stays unknown. A repeated query omits claims and must return no
  stale verdicts. A final query starts at the physical source line alone.
* Changing the captured code from 5 to 6 or moving the anchor by one line
  keeps the upstream replay available. The linked clock path must be partial
  with no outcome, the clock claims unknown, and 40 ns outside the confirmed
  range. A standalone window can still confirm the separate clock samples
  in the wrong-anchor case without attributing them to the upstream replay.
* The sparse capture inserts 120,000 untimed padding rows before the consumer.
  Its first tail starts indexing and the next call finishes the second segment.
  Both dense captures prepend 16,320 rows of regular transactions and one
  padding row. At exactly 1 MiB the tail builds evidence automatically.
  One extra padding byte defers the scan to the explicit chain call.

## Local measurements

RTL Lens 0.19.0, Windows, CPython 3.12.10. Three sequential rounds per case,
36 server processes and 144 tool calls. Times are median milliseconds including
stdio and JSON decoding. Setup and MCP initialization are excluded.
The chain column measures the call immediately after the first tail, so it may
be a cache hit, a continuation or a deferred scan depending on the case.

| Case | First tail | Chain | Repeat tail | Restored | Cached | 40 ns | Repeat 40 ns | Standalone | Max text bytes |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| public | 38.690 | 2.166 | 3.354 | 34.863 | 2.191 | 7.716 | 2.125 | 3.487 | 10509 |
| mismatch | 41.884 | 2.132 | 3.734 | 35.497 | 1.941 | 7.640 | 2.000 | 3.897 | 9493 |
| mislinked | 39.492 | 2.214 | 3.694 | 36.278 | 2.164 | 7.554 | 2.265 | 4.486 | 9072 |
| sparse | 415.534 | 198.748 | 152.860 | 214.602 | 2.212 | 416.779 | 2.100 | 3.770 | 10617 |
| 1MiB | 307.332 | 2.119 | 45.028 | 38.165 | 2.086 | 42.094 | 2.161 | 5.758 | 10787 |
| 1MiB+1 | 57.595 | 246.391 | 46.219 | 37.751 | 2.436 | 44.213 | 2.298 | 5.644 | 10787 |

The dense pair illustrates where the scanning cost falls. The sparse case
shows that restoring a scan can still require a long walk through the file
to reconstruct downstream observations. Timings depend on the machine and
filesystem cache. Only functional checks and the 14,500-byte text budget
are pass criteria.
