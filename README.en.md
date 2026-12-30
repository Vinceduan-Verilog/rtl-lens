# EdgeWeave · RTL Lens

[简体中文](README.md) · [Quick start](#quickstart) · [Claude Code](#claude) · [Large designs](#scale) · [FSDB and Verdi](#waveforms) · [MIT](LICENSE)

[![CI](https://github.com/Vinceduan-Verilog/rtl-lens/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Vinceduan-Verilog/rtl-lens/actions/workflows/ci.yml) · [v0.48.0 release](https://github.com/Vinceduan-Verilog/rtl-lens/releases/tag/v0.48.0)

**EdgeWeave is a local MCP server for RTL design and verification.** Start with a failure report, follow a signal across instances, then inspect a short waveform window to see when the receiver accepted the data.

A local SQLite index backs both the CLI and MCP. Claude Code can request file names, line numbers and bounded source excerpts. An optional Skill guides the investigation. The index covers Verilog, SystemVerilog, SVH, UVM and static references in Ruby and Perl generators.

| Starting point | Engineering question | Tools |
|---|---|---|
| Simulation error | Which check fired, and where do the two values come from? | `debug_start`, `snippet` |
| Unfamiliar IP | Which module types repeat? Are any definitions missing? | `overview`, `hierarchy` |
| An enable you plan to change | What drives it, and which registers depend on it? | `signal`, `cycle_trace` |
| UVM report | Where is the setting written? Where does the monitor send data? | `uvm` |
| Generated RTL | Which script may have produced this file? | `origin`, `scripts` |
| FSDB from a failing run | When was the value written, visible and accepted? | `wave_plan`, `wave_read` |

<a id="quickstart"></a>
## Run the example

Start with the **0.48.0 offline ZIP** for the examples, Skill, Claude Code registration script and self-test. The [release manifest](https://github.com/Vinceduan-Verilog/rtl-lens/releases/download/v0.48.0/release.json) lists the commit, sizes and SHA-256 digests for both packages.

| Use case | Download | Checksum |
|---|---|---|
| Extract and run offline | [rtl-lens-0.48.0-offline.zip](https://github.com/Vinceduan-Verilog/rtl-lens/releases/download/v0.48.0/rtl-lens-0.48.0-offline.zip) | [ZIP SHA-256](https://github.com/Vinceduan-Verilog/rtl-lens/releases/download/v0.48.0/rtl-lens-0.48.0-offline.zip.sha256) |
| Install the CLI in a Python environment | [rtl_lens-0.48.0-py3-none-any.whl](https://github.com/Vinceduan-Verilog/rtl-lens/releases/download/v0.48.0/rtl_lens-0.48.0-py3-none-any.whl) | [wheel SHA-256](https://github.com/Vinceduan-Verilog/rtl-lens/releases/download/v0.48.0/rtl_lens-0.48.0-py3-none-any.whl.sha256) |

Put the ZIP and its `.sha256` file together in an empty directory and run these commands on Linux. If you already have a checkout, go directly to the directory containing `lens.py`.

```bash
sha256sum -c rtl-lens-0.48.0-offline.zip.sha256
python3 -m zipfile -e rtl-lens-0.48.0-offline.zip .
cd rtl-lens-0.48.0
```

Source queries require **Python 3.8+** with the `sqlite3` module (SQLite 3.8.2+). The self-test needs no model, simulator or third-party Python package.

```bash
python3 -I -B -X utf8 lens.py --version
python3 -I -B -X utf8 selftest.py
```

The self-test starts two MCP processes against a temporary database. It leaves client settings untouched. Look for both lines.

```text
PASS  in_ready -> mid_ready -> out_ready | mon.ap -> sb.observed | Ruby + Perl
PASS  lean | same index and identical RTL, UVM and script results
```

<details>
<summary>Install the CLI offline from the wheel</summary>

Activate the target virtual environment and run these commands in the directory containing the wheel and checksum. Use the ZIP for the example files referenced below.

```bash
sha256sum -c rtl_lens-0.48.0-py3-none-any.whl.sha256
python3 -m pip install --no-index --no-deps ./rtl_lens-0.48.0-py3-none-any.whl
edgeweave --version
```

</details>

### Where do you start with just `UVM_FATAL [CFG]`?

Build a temporary index of the [example project](example/). Use the report text even if you don't know the configuration key yet.

```bash
WORK=$(mktemp -d)
DB="$WORK/stream.db"
python3 -I -B -X utf8 lens.py index --root example -f design.f --scripts scripts --mode full --db "$DB"
python3 -I -B -X utf8 lens.py query --db "$DB" debug_start 'symptom=UVM_FATAL [CFG]' excerpts=true
```

| Source location | What the query finds |
|---|---|
| [Line 18](example/tb/stream_pkg.sv#L18) | The `CFG` report in `byte_monitor` |
| [Line 17](example/tb/stream_pkg.sv#L17) | A failed lookup of `channel_id` triggers that report |
| [Line 53](example/tb/stream_pkg.sv#L53) | `stream_env` sets the value to `3` for the relative path `mon` |

This example shows static navigation. To establish whether the lookup succeeds in a particular run, check the actual instance path, type and execution order.

<details>
<summary>Reuse the index to trace backpressure and a UVM connection</summary>

```bash
python3 -I -B -X utf8 lens.py query --db "$DB" signal module=stream_top signal=in_ready depth=7
python3 -I -B -X utf8 lens.py query --db "$DB" uvm scope=stream_env kind=connect
```

The [top module](example/rtl/stream_top.sv#L15-L25) instantiates [byte_stage](example/rtl/byte_stage.sv#L15) twice. Each stage has its own occupancy bit. Substituting the port connections gives the following path.

```text
in_ready  = !u_first.full_q  || mid_ready
mid_ready = !u_second.full_q || out_ready
```

When both stages are full, `out_ready` determines whether the pipeline can accept new data. The second query finds [mon.ap → sb.observed](example/tb/stream_pkg.sv#L60).

</details>

<a id="claude"></a>
## Connect Claude Code

From the tool root, preview a local registration for the example project. The `--dry-run` flag prints the command without invoking Claude.

```bash
PROJECT="$PWD/example"
CACHE="$HOME/.cache/rtl-lens"
mkdir -p "$CACHE"
python3 -I -B -X utf8 register_claude.py --root "$PROJECT" \
  --db "$CACHE/stream-example.db" -f design.f --scripts scripts --dry-run
```

Check the project and database paths. Rerun the registration command without `--dry-run`, then open the project.

```bash
cd "$PROJECT"
claude mcp get rtl-lens
claude
```

Registration leaves indexing to the client. Check the connection with `/mcp` in a new session and try this prompt.

> Use rtl-lens to check the index and build it if empty. When both pipeline stages are full, what happens upstream if the downstream receiver drops ready? Follow the port bindings to the write conditions and cite each instance and source line.

**Optional Skill.** Copy the entire [skills/rtl-lens/](skills/rtl-lens/) directory to `.claude/skills/rtl-lens/` in the project. Preserve its subdirectories and back up any local customizations first. Open a new session and invoke `/rtl-lens`.

### Use your own design

- **Project and cache** Set `PROJECT` to the project root. Use a separate local database for each project and build configuration. Omit `--scripts scripts` if that directory doesn't exist.
- **With a file list** Pass it with `-f`. By default, paths in the list are relative to the project root. Use `--paths list` for list-relative paths.
- **Without a file list** Select source directories with `--source rtl --source tb`. Omitting both `-f` and `--source` scans the entire project root.

<a id="scale"></a>
## Start small on large generated designs

Limit the input files first. In managed mode, `index_refresh` builds the index, `index_status` reports progress and `index_focus` promotes just the file you need.

| Tier | When to use it | Next step |
|---|---|---|
| `units` | Find definitions, headers and raw source text | `find` or `search_file` |
| `map` | Explore repeated instances | Group by module type with `hierarchy(grouped=true)` |
| `full` | Trace drivers, named ports and UVM relationships | Promote the relevant parent and child files directly, then call `signal` |

The first pass still reads the selected files. Promotion operates on whole files with a default limit of 256 MiB per file. Adjust it with `--focus-mib`. Queries on a busy index return job status. New registrations use the `lean` tool profile. Choose the tool profile and index depth independently. [Large files](GUIDE.md#大文件如何控制开销) · [Tool profiles](GUIDE.md#profiles) · [Benchmark methods and limits](VALIDATION.md#lean-checks)

<a id="waveforms"></a>
## Check a transfer in FSDB and reopen it in Verdi

On Linux x86-64, [build the reader](FSDB.md) with a C++17 compiler and your site's Verdi FsdbReader SDK. Bind a closed waveform and its reader with `--fsdb` and `--fsdb-reader`. Identify a candidate assignment in RTL, then use `wave_read` to select related signals and a short interval.

This MCP request uses the [register example](dev/fsdb/capture.sv#L9-L13). Immediately before the 25 ps rising edge, `en=0` and `data=0x7e`. The register `q` should hold `0x25`.

```json
{"name":"wave_read","arguments":{"module":"capture","signal":"q","auto":true,"at":"25ps"}}
```

- If you only know the symptom, attach the same run's log with `--capture` and omit `at`. Log timestamps need explicit units. Supply `scope` or `at` to resolve competing instances or times.
- Defaults allow up to eight signals across 1,000,000 ticks. For a handshake, check that `valid` and `ready` were both high in `before`. The returned `at` field holds the final value in that tick. Check `widths`, `through_tick` and `recovery` before drawing conclusions about missing signals.
- [verdi-review](dev/verdi_review.md) uses either read parameters or saved observations to restore signals, the window and markers. Only the explicit CLI flag `--launch` starts Verdi.

[Check a VCS and Verdi installation](dev/fsdb/README.md) · [Compare faulty and healthy queues with Icarus](GUIDE.md#pair) · [More debugging examples](DEBUGGING.md)

## Evidence and data handling

Static analysis retains conditional branches. Macro, parameter and generate expansion is incomplete. Confirm positional ports, dynamic indices and UVM runtime overrides against the actual build and simulation. For empty results, check `overview` warnings, file selection and indexing depth.

The MCP server uses stdio, reads project sources without modifying them, and does not execute project scripts or initiate network connections. Protect the index, logs and waveforms like source code. **Your client may send returned paths and source excerpts to its model provider.** Check the deployment and data policy before using internal designs.

[Offline installation and wheels](GUIDE.md#环境客户端和命令行) · [Guide](GUIDE.md) · [Validation](VALIDATION.md#release-048) · [Change history](CHANGELOG.en.md) · [CI](https://github.com/Vinceduan-Verilog/rtl-lens/actions/workflows/ci.yml)
