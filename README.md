# EdgeWeave · 沿迹

[English](README.en.md) · [快速上手](#quickstart) · [接入 Claude Code](#claude) · [大工程](#scale) · [FSDB 与 Verdi](#waveforms) · [MIT](LICENSE)

[![CI](https://github.com/Vinceduan-Verilog/rtl-lens/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Vinceduan-Verilog/rtl-lens/actions/workflows/ci.yml) · [v0.48.0 正式版](https://github.com/Vinceduan-Verilog/rtl-lens/releases/tag/v0.48.0)

**EdgeWeave 是面向 IC 前端设计与验证的本地 MCP 服务器。** 即使只知道报错现象，也可以先找相关源码，再沿实例追踪信号，最后用一小段波形核对哪一拍真正接收了数据。

沿迹把工程索引到本机 SQLite。你可以直接用命令行查询，也可以让 Claude Code 通过 MCP 获取文件、行号和有限的源码片段。可选的 Skill 提供排障步骤。支持 Verilog、SystemVerilog、SVH、UVM，以及 Ruby 和 Perl 生成脚本的静态检索。

| 手头的线索 | 可以先问什么 | 查询入口 |
|---|---|---|
| 一条仿真报错 | 哪个检查器报错？它比较的两个值来自哪里？ | `debug_start`、`snippet` |
| 陌生 IP 的顶层 | 各种子模块有多少实例？哪些定义没找到？ | `overview`、`hierarchy` |
| 一个准备修改的使能 | 谁驱动它？哪些寄存器会受影响？ | `signal`、`cycle_trace` |
| 一条 UVM 消息 | 谁设置了配置？监视器把数据发给了谁？ | `uvm` |
| 自动生成的 RTL | 哪份脚本可能产生了这份文件？ | `origin`、`scripts` |
| 错包前后的 FSDB | 数据何时写入、何时可见、何时被接收？ | `wave_plan`、`wave_read` |

<a id="quickstart"></a>
## 先跑通一个例子

首次使用推荐 **0.48.0 离线 ZIP**，包含示例、Skill、Claude Code 注册脚本和自检。两个安装包的提交号、大小和 SHA-256 见[发布清单](https://github.com/Vinceduan-Verilog/rtl-lens/releases/download/v0.48.0/release.json)。

| 使用方式 | 下载 | 校验文件 |
|---|---|---|
| 解压运行，适合内网部署 | [rtl-lens-0.48.0-offline.zip](https://github.com/Vinceduan-Verilog/rtl-lens/releases/download/v0.48.0/rtl-lens-0.48.0-offline.zip) | [ZIP SHA-256](https://github.com/Vinceduan-Verilog/rtl-lens/releases/download/v0.48.0/rtl-lens-0.48.0-offline.zip.sha256) |
| 在 Python 环境中安装命令行 | [rtl_lens-0.48.0-py3-none-any.whl](https://github.com/Vinceduan-Verilog/rtl-lens/releases/download/v0.48.0/rtl_lens-0.48.0-py3-none-any.whl) | [wheel SHA-256](https://github.com/Vinceduan-Verilog/rtl-lens/releases/download/v0.48.0/rtl_lens-0.48.0-py3-none-any.whl.sha256) |

把 ZIP 和对应的 `.sha256` 文件放入同一个空目录，在 Linux 上执行以下命令。已有源码的用户可直接进入含 `lens.py` 的目录。

```bash
sha256sum -c rtl-lens-0.48.0-offline.zip.sha256
python3 -m zipfile -e rtl-lens-0.48.0-offline.zip .
cd rtl-lens-0.48.0
```

源码查询只需 **Python 3.8+** 和 `sqlite3` 模块（SQLite 3.8.2+）。运行以下自检无需模型、仿真器或第三方 Python 包。

```bash
python3 -I -B -X utf8 lens.py --version
python3 -I -B -X utf8 selftest.py
```

自检用临时数据库启动两个 MCP 进程，不注册客户端。成功时会看到两条 `PASS`。

```text
PASS  in_ready -> mid_ready -> out_ready | mon.ap -> sb.observed | Ruby + Perl
PASS  lean | same index and identical RTL, UVM and script results
```

<details>
<summary>改用 wheel 离线安装命令行</summary>

激活目标虚拟环境，在 wheel 和校验文件所在目录运行。下文使用仓库中的示例文件，运行示例请下载 ZIP。

```bash
sha256sum -c rtl_lens-0.48.0-py3-none-any.whl.sha256
python3 -m pip install --no-index --no-deps ./rtl_lens-0.48.0-py3-none-any.whl
edgeweave --version
```

</details>

### 只有 `UVM_FATAL [CFG]`，从哪查起？

为[随包示例](example/)建立临时索引。用报错文本查询，不必先知道配置字段名。

```bash
WORK=$(mktemp -d)
DB="$WORK/stream.db"
python3 -I -B -X utf8 lens.py index --root example -f design.f --scripts scripts --mode full --db "$DB"
python3 -I -B -X utf8 lens.py query --db "$DB" debug_start 'symptom=UVM_FATAL [CFG]' excerpts=true
```

| 返回位置 | 可以核对的内容 |
|---|---|
| [第 18 行](example/tb/stream_pkg.sv#L18) | `byte_monitor` 中的 `CFG` 报错点 |
| [第 17 行](example/tb/stream_pkg.sv#L17) | 触发条件是读取 `channel_id` 失败 |
| [第 53 行](example/tb/stream_pkg.sv#L53) | `stream_env` 将 `mon` 的 `channel_id` 设为 `3` |

这是静态导航示例。代码中有 `set`，还需用实际测试的实例路径、类型和执行顺序确认这次 `get` 能否命中。

<details>
<summary>复用同一个索引，追踪反压路径和 UVM 连接</summary>

```bash
python3 -I -B -X utf8 lens.py query --db "$DB" signal module=stream_top signal=in_ready depth=7
python3 -I -B -X utf8 lens.py query --db "$DB" uvm scope=stream_env kind=connect
```

[顶层](example/rtl/stream_top.sv#L15-L25)两次例化 [byte_stage](example/rtl/byte_stage.sv#L15)，每级各有一个占用位。代入端口连接后得到两级反压路径。

```text
in_ready  = !u_first.full_q  || mid_ready
mid_ready = !u_second.full_q || out_ready
```

两级都满时，`out_ready` 决定上游能否接收新数据。第二条查询会找到 [mon.ap → sb.observed](example/tb/stream_pkg.sv#L60)。

</details>

<a id="claude"></a>
## 接入 Claude Code

回到工具根目录，先预览示例工程的本地注册配置。`--dry-run` 不调用 Claude。

```bash
PROJECT="$PWD/example"
CACHE="$HOME/.cache/rtl-lens"
mkdir -p "$CACHE"
python3 -I -B -X utf8 register_claude.py --root "$PROJECT" \
  --db "$CACHE/stream-example.db" -f design.f --scripts scripts --dry-run
```

检查工程路径和数据库位置后，去掉 `--dry-run` 重跑注册命令，然后进入工程。

```bash
cd "$PROJECT"
claude mcp get rtl-lens
claude
```

注册不会建库。在新会话里用 `/mcp` 检查连接，然后可以直接提问。

> 请用 rtl-lens 检查索引，空库就先建库。两级流水线都满时，下游拉低 ready 会怎样影响上游？沿端口连接追到写入条件，标出实例名和源码行号。

**需要 Skill 时**，把完整的 [skills/rtl-lens/](skills/rtl-lens/) 复制到工程的 `.claude/skills/rtl-lens/`，保留子目录。若有本地定制，先备份。重新打开会话后用 `/rtl-lens` 调用。

### 换成自己的工程

- **工程与缓存**　将 `PROJECT` 改为工程根目录。每个工程、每套编译配置分别使用一个本地数据库。没有生成脚本目录就去掉 `--scripts scripts`。
- **有文件清单**　用 `-f` 指向实际清单。清单内的相对路径默认以工程根目录为准，按清单所在目录解析可加 `--paths list`。
- **没有清单**　用 `--source rtl --source tb` 选定源码目录。同时省略 `-f` 和 `--source` 会扫描整个工程根目录。

<a id="scale"></a>
## 百万行 RTL 怎么起步？

先限定文件范围，再按问题选择索引深度。托管模式下用 `index_refresh` 建库，`index_status` 查看进度，`index_focus` 只提升需要的文件。

| 深度 | 何时用 | 下一步 |
|---|---|---|
| `units` | 初次接手工程，先找模块、头文件和原文 | `find` 或 `search_file` |
| `map` | 需要了解大量重复例化 | `hierarchy(grouped=true)` 按类型汇总 |
| `full` | 需要追踪驱动、具名端口或 UVM 关系 | 对涉及的父子文件直接升档，再查 `signal` |

初次索引仍需读取所选文件。升档粒度为整个文件，默认单文件上限 256 MiB，可用 `--focus-mib` 调整。建库期间同库查询返回任务状态。注册默认使用 `lean` 工具集，工具集和索引深度可分别设置。[大文件指南](GUIDE.md#大文件如何控制开销) · [工具配置](GUIDE.md#profiles) · [基准与限制](VALIDATION.md#lean-checks)

<a id="waveforms"></a>
## 用 FSDB 核对消费沿，在 Verdi 复查

在 Linux x86-64 上用已有的 Verdi FsdbReader SDK 和 C++17 编译器[构建读取器](FSDB.md)。用 `--fsdb` 和 `--fsdb-reader` 绑定已关闭的波形文件与读取器后，先从 RTL 找到写入点，再让 `wave_read` 自动选择相关信号和短时间窗。

下面的 MCP 请求对应[寄存器示例](dev/fsdb/capture.sv#L9-L13)。在 25 ps 上升沿前，`en=0`、`data=0x7e`，所以 `q` 应保持 `0x25`。

```json
{"name":"wave_read","arguments":{"module":"capture","signal":"q","auto":true,"at":"25ps"}}
```

- 若只知道报错现象，可用 `--capture` 绑定同次仿真的日志，省略 `at`。工具只采用有明确单位的时间线索。出现多个候选实例或时间冲突时，补充 `scope` 或 `at`。
- 默认最多读取 8 根信号，跨度不超过 1,000,000 tick。判断握手时，先看 `before` 中的 `valid` 和 `ready` 是否同时为高。返回行里的 `at` 是同一时刻的最终值。核对 `widths`、`through_tick` 和 `recovery`，避免把未读到的条件当作已满足。
- [verdi-review](dev/verdi_review.md) 可以复用读取参数或已保存的结果，恢复信号、窗口和标记。只有命令行显式传入 `--launch` 才会启动 Verdi。

[用 VCS 和 Verdi 验收本地环境](dev/fsdb/README.md) · [用 Icarus 比较故障与健康队列](GUIDE.md#pair) · [更多排障案例](DEBUGGING.md)

## 证据边界与内网使用

静态索引会保留条件编译分支。宏、参数和 generate 未完整展开。位置端口、动态下标以及 UVM 运行时覆盖关系需要结合实际构建核实。查询为空时先检查 `overview` 的告警、文件范围和索引深度。

MCP 通过 stdio 工作，只读工程源码，不执行工程脚本，也不主动联网。索引、日志和波形应按源码同级保护。**客户端可能把返回的路径和源码片段发给所选模型**，接入内网前请核实模型部署和数据策略。

[离线部署与 wheel 安装](GUIDE.md#环境客户端和命令行) · [完整指南](GUIDE.md) · [测试与复现](VALIDATION.md#release-048) · [更新记录](CHANGELOG.md) · [CI](https://github.com/Vinceduan-Verilog/rtl-lens/actions/workflows/ci.yml)
