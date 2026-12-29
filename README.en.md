# EdgeWeave · RTL Lens

**Local 0.48.0 build.** Use the matching archive and checksums. The public link is for the previous release. See the [waveform setup](LAB.md).

[![CI](https://github.com/Vinceduan-Verilog/rtl-lens/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Vinceduan-Verilog/rtl-lens/actions/workflows/ci.yml) · [简体中文](README.md) · [Previous release 0.47.0](https://github.com/Vinceduan-Verilog/rtl-lens/releases/tag/v0.47.0) · [Guide](GUIDE.md) · [Validation](VALIDATION.md) · [MIT](LICENSE)

**Trace a failing check to the RTL that writes the value, then inspect the clock edge that consumes it.** EdgeWeave provides a local MCP server, a CLI and an optional Claude Code Skill for Verilog, SystemVerilog, SVH, UVM and Ruby/Perl generators.

It reads project files into a local SQLite index and returns bounded results with instance names, source locations and excerpts. The core runs over stdio with **Python 3.8+ and sqlite3**. Source navigation works offline without a GPU, simulator or extra Python packages.

| Engineering task | Start with | What to check |
|---|---|---|
| Get oriented in an unfamiliar IP | `overview`, then `hierarchy(grouped=true)` | Instance paths, counts and unresolved definitions |
| Change an enable | `signal` and `readers=true` | Drivers, guards and consumers. Use `cycle_trace` for state |
| Investigate a UVM failure from a log line | `debug_start`, then `uvm` | Reports, configuration paths, factory calls and connections |
| Find the generator behind a module | `origin`, then `scripts` | File lists and candidate script reads or writes |
| Investigate reordering after backpressure | `wave_plan`, then `wave_read` | Separate prefetch, first error and actual consumption |

## Install offline

Place `rtl-lens-0.48.0-offline.zip` and its `.sha256` file together. The archive includes the example, Skill, registration script and tests. From this directory on Linux run

```bash
sha256sum -c rtl-lens-0.48.0-offline.zip.sha256
python3 -m zipfile -e rtl-lens-0.48.0-offline.zip .
cd rtl-lens-0.48.0
python3 -I -B -X utf8 lens.py --version
python3 -I -B -X utf8 selftest.py
```

For a Git checkout, run the last two commands from the repository root. The self-test starts two MCP processes and checks backpressure, UVM and generator evidence in a temporary directory. Expect two `PASS` lines. It does not register a client or call a model.

<details>
<summary>Install CLI entry points in an existing virtual environment</summary>

Activate your environment and verify the matching wheel before installing it.

```bash
sha256sum -c rtl_lens-0.48.0-py3-none-any.whl.sha256
python3 -m pip install --no-index --no-deps ./rtl_lens-0.48.0-py3-none-any.whl
edgeweave --version
```

Both `edgeweave` and `rtl-lens` invoke the same CLI. The examples below use the source layout. Use the ZIP for the repository-level `example/` directory and the complete test and benchmark suites.

</details>

## Trace a signal without a model

From the tool root, build a temporary index of the bundled two-stage pipeline.

```bash
WORK=$(mktemp -d)
DB="$WORK/example.db"
python3 -I -B -X utf8 lens.py index --root example -f design.f --scripts scripts --mode full --db "$DB"
python3 -I -B -X utf8 lens.py query --db "$DB" signal module=stream_top signal=in_ready depth=7
python3 -I -B -X utf8 lens.py query --db "$DB" uvm scope=stream_env kind=connect
```

[The top module](example/rtl/stream_top.sv#L15-L25) instantiates [byte_stage](example/rtl/byte_stage.sv#L15) twice. Each instance owns a separate occupancy register. Following the port bindings gives two equations.

```text
in_ready  = !u_first.full_q  || mid_ready
mid_ready = !u_second.full_q || out_ready
```

When both stages are full, the downstream `out_ready` controls upstream `in_ready`. An empty stage can accept a new item. The UVM query should find [mon.ap → sb.observed](example/tb/stream_pkg.sv#L60).

## Connect Claude Code

Run this from the tool root to register the included example. Append `--dry-run` to the registration command to preview it without changing client settings.

```bash
TOOL="$PWD"
cd "$TOOL/example"
mkdir -p "$HOME/.cache/rtl-lens"
python3 -I -B -X utf8 "$TOOL/register_claude.py" \
  --db "$HOME/.cache/rtl-lens/example.db" -f design.f --scripts scripts
claude mcp get rtl-lens
claude
```

Use `/mcp` in a new session to check the connection. Registration leaves indexing to the client. Try a symptom without supplying a signal name.

> Use rtl-lens to check the index and build it if empty. The simulation reports UVM_FATAL [CFG]. Find the failing check and the assignment that should supply its configuration. Show file and line numbers, and identify what still needs runtime evidence.

The example leads to [the channel_id lookup](example/tb/stream_pkg.sv#L17-L18). For a real project, run registration in its root and replace the database and file list. Paths in lists are relative to the project root by default. Use `--paths list` for list-relative paths. You can also pass `--source rtl --source tb`. Omitting both `-f` and `--source` scans the project root. Use separate databases for distinct projects and build configurations.

**Optional Skill.** Copy the entire [skills/rtl-lens](skills/rtl-lens/) directory into `.claude/skills/rtl-lens/` in the project. Back up local edits first. Open a new session and invoke `/rtl-lens`. The Skill provides investigation guidance. You can use the MCP server independently.

## Large generated designs

| Index tier | Use it for |
|---|---|
| `units` | Locate definitions and headers, then search raw text for a particular instance |
| `map` | Add hierarchy for the relevant top file and group repeated instances |
| `full` | Expand drivers, named ports and UVM facts for the files along the path |

In managed mode, use `index_refresh`, `index_status` and `index_focus` to build, inspect and promote files. Queries on a busy index return job status. The default promotion limit is 256 MiB per file, configurable with `--focus-mib`. Batch up to eight literals in `search_file` or eight locations in `snippet`.

**Tool profile and index tier are independent.** New registrations select `lean`. The managed baseline has 14 tools, a prebuilt read-only index has eight. Scripts, logs and waveforms affect the available tools. A bare `lens.py serve` retains the existing `full` interface. Keep the same project and database arguments when switching profiles. [Profile selection](GUIDE.md#profiles) · [Benchmark methods and limits](VALIDATION.md#lean-checks)

## Waveform triage in 0.48.0

Use `debug_start` with the symptom to locate a writer. In an indexed project with FSDB attached, `wave_read(module, signal, auto=true)` can resolve a unique instance, choose a few local nets and find a short window. Add `at="120ns"` for an exact time. Verify the path, the clock and the values before each edge. Multiple instances or competing log times require an explicit choice.

Use [verdi-review](dev/verdi_review.md) on the waveform host to reopen those signals with markers. Only an explicit CLI `--launch` opens Verdi. Neither a viewer nor a simulator starts from an MCP query.

## Optional verification

**Paired regression.** Run these commands in the tool root with trusted `iverilog` and `vvp` on PATH. Only the [included five-slot queue](skills/rtl-lens/examples/ring/queue.sv) is compiled. Each variant gets the same payload, with a dequeue request issued during the pause or after release. All logs, reports and waveforms are generated locally.

```bash
WORK=$(mktemp -d)
python3 -I -B -X utf8 lens.py pair demo --mcp --out "$WORK/fault"
python3 -I -B -X utf8 lens.py pair ring --healthy --mcp --plan "$WORK/fault/plan" --out "$WORK/control"
```

Open both `report.html` files. The first run expects `FAIL_HEAD` only for `before-P`. The healthy control expects four passes. A `verified` verdict means the observations match the declared expectation. Use `pair check` to inspect saved example runs. [Evidence checks](skills/rtl-lens/references/evidence.md)

**Windowed FSDB reads.** On Linux x86-64, build the C++17 reader against your site's Verdi FsdbReader SDK. Bind a closed physical FSDB, select the instance and relevant control signals, then inspect a short time window. Strict selection is the default. A separate bounded build supports some inputs with delayed port mapping. No vendor SDK, proprietary executable or experiment capture is distributed. [Setup and resource limits](FSDB.md) · [VCS and Verdi site check](dev/fsdb/README.md)

## Scope and data handling

- Static analysis keeps conditional branches. Macro, parameter and generate expansion is incomplete. Confirm positional ports, dynamic indexing, runtime overrides and configuration precedence in the actual build or simulation.
- If a driver is missing, check `overview`, file selection and index depth. Report ambiguity, truncated evidence and unexpanded paths.
- The local server does not run project scripts or initiate network connections. Use trusted projects. Protect indexes, logs and waveforms. Source excerpts and paths returned over MCP may enter your model's context. Check your client and model data policies.

[Debugging examples](DEBUGGING.md) · [Validation](VALIDATION.md#release-048) · [Change history](CHANGELOG.en.md) · [CI](https://github.com/Vinceduan-Verilog/rtl-lens/actions/workflows/ci.yml)
