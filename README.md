# EdgeWeave · 沿迹

[![CI](https://github.com/Vinceduan-Verilog/rtl-lens/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Vinceduan-Verilog/rtl-lens/actions/workflows/ci.yml) · [English](README.en.md) · [下载 0.47.0](https://github.com/Vinceduan-Verilog/rtl-lens/releases/tag/v0.47.0) · [使用指南](GUIDE.md) · [测试与性能](VALIDATION.md) · [MIT](LICENSE)

**从一条仿真报错追到 RTL 的写入条件，再看真正消费数据的时钟沿。** 沿迹是面向 IC 前端设计和验证的本地 MCP 服务器，配有命令行和可选的 Claude Code Skill。支持 Verilog、SystemVerilog、SVH、UVM 和 Ruby / Perl 生成脚本。

只读工程文件，在本机 SQLite 库里建立索引。查询返回相关实例、文件、行号和有限的源码片段。核心只需要 **Python 3.8+ 和 sqlite3**，通过 stdio 工作。读代码无需仿真器、GPU 或联网服务。

| 工程问题 | 建议入口 | 核对什么 |
|---|---|---|
| 陌生 IP 的数据从哪里来 | `overview` → `hierarchy(grouped=true)` | 实例层级、数量和缺失定义 |
| 改一个使能会影响谁 | `signal`，再加 `readers=true` | 驱动、读者、写条件，涉及时序再用 `cycle_trace` |
| UVM 配置丢了，只有报错文本 | `debug_start` → `uvm` | 报告点、配置路径、工厂调用和连接 |
| 生成的 RTL 应该改哪份模板 | `origin` → `scripts` | 文件清单、脚本中的读写线索 |
| 反压结束后数据错序 | `wave_plan` → `wave_read` | 按实例取少量信号，区分预取、首报和实际消费 |

## 下载与离线安装

首次使用推荐 **[离线 ZIP](https://github.com/Vinceduan-Verilog/rtl-lens/releases/download/v0.47.0/rtl-lens-0.47.0-offline.zip)** 和 [SHA-256](https://github.com/Vinceduan-Verilog/rtl-lens/releases/download/v0.47.0/rtl-lens-0.47.0-offline.zip.sha256)。它包含完整示例、注册脚本、Skill 和自检。把两个文件放在同一目录后，在 Linux 运行以下命令。

```bash
sha256sum -c rtl-lens-0.47.0-offline.zip.sha256
python3 -m zipfile -e rtl-lens-0.47.0-offline.zip .
cd rtl-lens-0.47.0
python3 -I -B -X utf8 lens.py --version
python3 -I -B -X utf8 selftest.py
```

已在仓库根目录时直接运行最后两行。自检会在临时目录启动两个真实 MCP 进程，核对反压信号、UVM 连接和脚本索引。看到两条 `PASS` 即可。自检不注册客户端，不调用模型。

<details>
<summary>将命令行安装到已有的 Python 虚拟环境</summary>

下载 [wheel](https://github.com/Vinceduan-Verilog/rtl-lens/releases/download/v0.47.0/rtl_lens-0.47.0-py3-none-any.whl) 和 [SHA-256](https://github.com/Vinceduan-Verilog/rtl-lens/releases/download/v0.47.0/rtl_lens-0.47.0-py3-none-any.whl.sha256)。激活目标环境后执行下列命令。

```bash
sha256sum -c rtl_lens-0.47.0-py3-none-any.whl.sha256
python3 -m pip install --no-index --no-deps ./rtl_lens-0.47.0-py3-none-any.whl
edgeweave --version
```

`edgeweave` 与 `rtl-lens` 是同一命令的两个入口。以下示例按 ZIP 或仓库布局编写。需要仓库级的 `example/`、完整测试和基准套件时，请使用 ZIP。

</details>

## 自己验证一条跨模块路径

在工具根目录建立临时索引。先用随包的两级流水线试一次，无需 Claude Code。

```bash
WORK=$(mktemp -d)
DB="$WORK/example.db"
python3 -I -B -X utf8 lens.py index --root example -f design.f --scripts scripts --mode full --db "$DB"
python3 -I -B -X utf8 lens.py query --db "$DB" signal module=stream_top signal=in_ready depth=7
python3 -I -B -X utf8 lens.py query --db "$DB" uvm scope=stream_env kind=connect
```

[顶层的两个实例](example/rtl/stream_top.sv#L15-L25)使用同一个 [byte_stage](example/rtl/byte_stage.sv#L15)，各自有独立的寄存器。把端口连接代入就能解释反压路径。

```text
in_ready  = !u_first.full_q  || mid_ready
mid_ready = !u_second.full_q || out_ready
```

两级都满时，下游 `out_ready` 会影响上游 `in_ready`。任一级为空时，该级就能接收新数据。第二个查询应找到 [mon.ap → sb.observed](example/tb/stream_pkg.sv#L60)。

## 接入 Claude Code

在工具根目录记住路径，然后进入要注册的工程。下面使用示例工程。第一次可在注册命令末尾加 `--dry-run`，仅预览将执行的命令。

```bash
TOOL="$PWD"
cd "$TOOL/example"
mkdir -p "$HOME/.cache/rtl-lens"
python3 -I -B -X utf8 "$TOOL/register_claude.py" \
  --db "$HOME/.cache/rtl-lens/example.db" -f design.f --scripts scripts
claude mcp get rtl-lens
claude
```

在新会话里用 `/mcp` 检查连接。注册本身不会建库。即使不知道信号名，也可以直接描述症状。

> 请用 rtl-lens 核对索引，空库就建库。仿真报 UVM_FATAL [CFG]，先定位检查点和配置写入处，给我文件、行号和还需要核实的运行时条件。

示例应能找到 [channel_id 读取失败的位置](example/tb/stream_pkg.sv#L17-L18)。定位真实工程时请使用项目的 filelist。相对路径默认按工程根目录解释，按各清单所在目录解析可加 `--paths list`。没有清单可指定 `--source rtl --source tb`。同时省略 `-f` 和 `--source` 会遍历整个工程根目录。不同工程和编译配置分开建库。

**可选 Skill**　把完整的 [skills/rtl-lens](skills/rtl-lens/) 复制到工程的 `.claude/skills/rtl-lens/`，保留子目录，已有定制请先备份。重开会话后用 `/rtl-lens`。Skill 提供排障步骤，MCP 负责查询，两者可分开使用。

## 百万例化工程如何起步

| 索引深度 | 适合的操作 |
|---|---|
| `units` | 先查定义、头文件和原文，确定异常属于哪一小片 RTL |
| `map` | 只把相关顶层升档，按模块分组查看例化，避免展开上百万条结果 |
| `full` | 对目标模块和相关父子模块补全驱动、端口及 UVM 事实 |

托管模式用 `index_refresh` 建库、`index_status` 看进度、`index_focus` 单文件升档。任务运行时同库查询返回任务状态。升档默认单文件上限为 256 MiB，可通过 `--focus-mib` 调整。用 `search_file` 合查最多 8 个字面量，用 `snippet` 一次读最多 8 处源码。

**工具配置和索引深度分别控制。** 新注册使用 `lean`，托管基础 14 个工具，预建只读库基础 8 个。选择脚本、日志或波形会改变工具数。已有 `lens.py serve` 未指定配置时保留 `full`。切换时保留原工程和数据库参数，重连即可。[配置和升级](GUIDE.md#profiles) · [基准方法及适用范围](VALIDATION.md#lean-checks)

## 0.47.0 可选验证功能

**成对回归。** 在工具根目录运行。需要可信的 `iverilog` 和 `vvp`。只编译[随包的五槽环形队列](skills/rtl-lens/examples/ring/queue.sv)。同一组数据分别在暂停时和恢复后请求出队，比较变异版和健康版。报告、日志和波形只在本机生成。

```bash
WORK=$(mktemp -d)
python3 -I -B -X utf8 lens.py pair demo --mcp --out "$WORK/fault"
python3 -I -B -X utf8 lens.py pair ring --healthy --mcp --plan "$WORK/fault/plan" --out "$WORK/control"
```

打开两份 `report.html`。第一组应只有 `before-P` 触发预期的 `FAIL_HEAD`，健康组四格全部通过。`verified` 表示符合预先声明的判据。已有随包示例的记录可用 `pair check` 离线复核。[判据和执行沿](skills/rtl-lens/references/evidence.md)

**FSDB 小窗读取。** Linux x86-64 站点可用自己的 Verdi FsdbReader SDK 编译 C++17 助手。指定一份仿真已结束的物理 FSDB，先选实例、驱动和门控，再取故障附近的时间窗。默认严格选择，延后映射的输入端口另有受限构建。SDK、商业工具和实验波形均不随包分发。[FSDB 配置与资源上限](FSDB.md) · [用 VCS 和 Verdi 独立验收](dev/fsdb/README.md)

## 适用边界

- 静态分析保留条件编译分支。宏、参数和 generate 未完整展开。位置连接、动态下标、运行时 override 与配置优先级需另行确认。
- 查不到驱动时先看 `overview` 的告警及相关文件的深度。索引不完整、同名实例和日志截断都可能影响结论。给出证据所在的位置，注明未知。
- 本地服务不会执行工程脚本或主动联网。只使用可信工程，保护索引、日志和波形。MCP 返回的源码和路径可能进入所选模型的上下文，内网使用时应核对客户端和模型的数据策略。

[更多排障示例](DEBUGGING.md) · [完整测试](VALIDATION.md#release-047) · [版本变化](CHANGELOG.md) · [CI 记录](https://github.com/Vinceduan-Verilog/rtl-lens/actions/workflows/ci.yml)
