# EdgeWeave（沿迹）使用指南 · 0.48.0

[快速接入](#linux-快速开始) · [按现象排障](#从故障现象进入源码) · [控制大文件开销](#大文件如何控制开销) · [命令行与环境](#环境客户端和命令行) · [成对回归](#pair) · [离线验收](VALIDATION.md#release-048)

## 从报错找到第一段波形

先定位最有区分力的赋值。在完整索引上，`wave_read` 的 `auto=true` 可以从该写者挑信号，按模块和实例挑选声明，再从 `at`、带单位的症状或同次仿真日志挑时间窗。确认实例、条件和采样沿后才判断一次事务。多实例、冲突时刻和不充分的采样会保留在结果中。参阅[选线与时间窗](FSDB.md)和[在 Verdi 复查](dev/verdi_review.md)。

<a id="pair"></a>
## 暂停错序与成对回归

当双出队 FIFO 在恢复后偶发错序时，先从源码及引脚核实暂停期间请求是否允许变化。仅在接口允许时，把同一笔请求分别安排在暂停拍和恢复拍，对照故障前后两个版本。固定输入内容，避免把提前请求与载荷变化混在一起。

在解压目录运行以下命令。前两行分别编译包内变异和双健康对照，第三行只重判第一组的原始记录。需要可信 Icarus，输出目录不可重用。

```sh
WORK=$(mktemp -d)
python3 -I -B -X utf8 lens.py pair demo --mcp --out "$WORK/fault"
python3 -I -B -X utf8 lens.py pair demo --healthy --mcp --out "$WORK/healthy"
python3 -I -B -X utf8 lens.py pair check --profile ring --expected fault \
  --contract skills/rtl-lens/examples/ring/contract.json \
  --plan "$WORK/fault/plan" --runs "$WORK/fault/runs" --out "$WORK/review"
```

先看 `report.html` 的四格判定，再查 `evidence.json` 的实际执行沿和对应行号。默认示例在 35 ns 写入第二项，暂停拍没有出队。变异版提前请求的输出此刻已错，42 ns 检查器终止仿真，45 ns 无消费沿。健康版实际在 45 ns 取走两项。两组均可返回 `verified`，含义是与预期相符。

只有 `demo`、`ring` 运行包内样例。其他命令只读指定输入，按需写新目录。MCP 不暴露仿真、文件写入或外部命令工具。`--mcp` 启动同包本地服务，`--lens` 可显式指向另一套可信工具。切勿取工程数据中的目录用于运行工具。

- [选择或补齐一对激励，复核四格结果](skills/rtl-lens/references/transfer.md) 说明如何使用 `gate`、`plan` 和 `check`。只支持明确的单时钟双出队协议。
- [四组证据复核](skills/rtl-lens/references/evidence.md) 说明如何检查执行沿和终止条件。回放接口仅支持随包环形队列的记录格式。
- [实时读取小窗 FSDB](FSDB.md) 说明如何在 Linux 选定物理文件与匹配的读取器。普通大库导航跳过这些步骤。

<a id="profiles"></a>
## 选择连接时要用的工具

**先用工程里的问题选入口。** 有坐标用 `snippet`，查影响范围用 `signal(readers=true)`，已知报告 ID 用 `uvm`，只知道异常现象用 `debug_start(symptom=原话,excerpts=true)`。检查返回的范围、源码位置和缺口。已有的证据足够就停。

要在 Claude Code 使用 Skill，先备份已有定制，再把同一份包的 **整个** `skills/rtl-lens/` 复制为工程的 `.claude/skills/rtl-lens/`，保留 `references/`、`scripts/`、`examples/`。注册 MCP 与加载 Skill 分开进行。新开会话后检查 `/mcp` 和 `/rtl-lens`。手动 CLI 不需要模型。

新注册时 `register_claude.py` 默认显式传 `--profile lean`。已有 `lens.py serve` 命令若没带配置仍为 `full`。`doctor --profile lean` 可预览精简的客户端配置，省略参数则保留旧模板。以下命令只预览，在有 `design.f` 的示例根目录执行，`TOOL` 为解压目录。

```bash
python3 -I -B "$TOOL/register_claude.py" --profile lean --dry-run \
  --db "$HOME/.cache/rtl-lens/example.db" -f design.f --scripts scripts
```

工具清单在连接时固定。托管模式有 9 个基础查询和 5 个管理入口。预建只读库去掉 `search_file` 和管理入口，保留 8 个。`--profile` 只选 MCP 工具，`--mode` 和 `index_focus` 控制索引深度。切换配置时保留原编译范围和数据库路径，重连即可。改变文件清单或工程范围要按原有索引规则处理。

| 需要的能力 | 精简配置中怎样打开 | 对应工具或参数 |
|---|---|---|
| 追踪生成代码 | 选入 `--scripts`、显式选脚本文件或已建库含 Ruby / Perl | `origin`、`scripts`。只用目录或文件清单首次发现脚本时，建库后重连，或事先加 `--enable scripts` |
| 共享首错码 | `--enable fault` | `fault_trace`，普通场景可先用 `signal` 查写入条件 |
| 采样或波形 | `--capture` 指定一份已结束的文本、JSONL 或 VCD | `trace_events`。以 `tools/list` 中该格式的参数为准 |
| 从异常时间找事务 | 附文本或 JSONL，再配 `--event-map` 或 `--snapshot-dir` | `transaction_at`、`transaction_trace` |
| 查消费者和传播路径 | 附文本或 JSONL，再配 `--chain-map` 或 `--enable transactions` | 包含上面的两项和 `transaction_chain`，使用实测时间和同一槽位，沿当前连接续查 |
| 专项断言和身份检查 | 附文本或 JSONL，再加 `--enable verification` | 包含事务工具、`assertion_check`、链上的 `check`、`self_check`、`monitor`。`clock_line` 仅限普通文本 |
| 原生 FSDB | 指定波形和受信任的读取器，见 [FSDB 指南](FSDB.md) | `wave_info`、`wave_scopes`、`wave_plan`、`wave_read` |

`--enable` 可重复，仅用于 `lean`，不扩大源文件范围，也不会生成缺失的映射或观测。只读查询遇到缺索引时说明范围。托管 `uvm` 空页若有 `coverage_note`，先区分路径不匹配与文件未展开。命中 `next_call` 可先定位报告原文，再决定是否需要升档。

无映射文本超过 8 MiB 时，按字节取尾部无法确定绝对行号，精简配置收起 `lines`、`beats`、`before_line`。优先按时间或关键字缩小范围。指定行号的页若因预算遗漏了可读样本，可使用 `next_call` 补回 `omitted_lines`。`missing_lines` 和 `unavailable_lines` 保留为证据缺口。时间相同、跨域可见或沿后更新均不足以证明消费。

### 兼容与专项复核

多处源码统一用 `snippet.windows`。`also` 和 `transaction_chain.answer_review` 仍由 `--profile full` 与独立 CLI 支持。明确需要核对报告时也可以离线调用 `review-answer`。下文旧版章节中的答稿、Stop、断言编译、快照和预算示例只在对应专项场景使用。无需为一个定义、一个驱动或一个 UVM 连接执行整套检查。

启动托管服务可用 `python3 -I -B lens.py serve --profile lean --root example -f design.f --db "$DB"`。使用预建只读库时去掉 `--root` 和 `-f`。新注册要保留完整接口时选 `--profile full`，不加 `--enable`。上述新旧两种配置同用格式 7。

<a id="evidence-045"></a>
## 0.45.0 把源码、逐沿观测和验证断言放在一起核实

### 已有坐标就合并读取

先向已建库的 MCP 传 `debug_start(symptom="反压解除后输出数据错位",excerpts=true)`。首选线索、候选检查器或调用点的邻近源码会利用返回余量，最多约 2,200 字节。超大文件、截断行、过期索引或预算不足可能没有摘录。先读已有证据，再补缺口。下例是对示例工程的 `snippet` 参数。

```json
{"file":"rtl/byte_stage.sv","line":14,"context":2,"windows":[{"file":"rtl/stream_top.sv","line":20},{"line":28,"context":3}]}
```

一次最多七个附加位置。省略文件名始终指首个文件，所以第 28 行来自 byte_stage.sv。上下文继承顶层设置，范围为 0 至 24。跨文件读顶层 `text` 和 `sources` 内各个文件的 `text`。同一文件的重叠行只返回一次。按文件检查 `missing_lines`、`clipped_ranges` 和 `omitted_ranges`，预算不足时只补查相应区间。旧参数 `also` 仅用于完整配置或 CLI，不能与 `windows` 混用。

### 区分实际采样、同时出现和沿后更新

对已用 `--capture` 指定的未映射文本，先查一次 `trace_events(timeline=true)`。若有余量，`landmarks.beats` 附带少量有代表性的行。该表有自己的摘选范围，核对 `omitted` 和完整时间线。需要细看时单独传 `{"beats":true,"start":"10","end":"20"}` 或 `{"beats":true,"lines":[1,2,3]}`。前者按日志原单位，允许用 `terms` 传最多 16 个空格分开的子串，任一匹配即可。后者最多 48 个物理行，不能同时指定筛选条件。检查返回的 `partial`、`truncated` 和 `next_call`，按原参数向更早的页继续。时间范围包含两端，`before_line` 不含指定行。单独取表与 `compact`、`timeline` 互斥，超大日志仍受尾窗和可用行号限制。

```text
L1@10 pre clk q BUS wait:aw go:w data=42
L2@20 pre clk q BUS go:aw off:w data=42
L3@20 post clk q BUS data=43
```

这个合成例子里，时刻 10 的 W 通道先握手，AW 一直等到 20 才握手。20 的 post 行只说明更新后的采样值。表中 go 表示该行所见门控开放，wait 为阻塞，off 为未请求，? 和 check 要求回看原始行。重复样本、同刻复位或撤销、超出同刻记录上限等会降低证据等级。独立接口不会自动配对。用实例、ID、槽、复位和 RTL 的使能核实实际消费者。表只挑选部分字段，不能用相邻日志行填补没采到的周期。按行回查原文时只传 `lines`。

### 把断言放进目标模块静态编译

可选功能需要同一个 Python 解释器能在 `-I` 下导入 pyslang 11。离线环境可事先在兼容的机器上准备匹配操作系统、CPU 和 Python 的 wheel，在专用虚拟环境用 `python3 -m pip install --no-index --find-links /path/to/wheels 'pyslang>=11,<12'` 安装。主程序不会自行下载。依赖缺失仍能建库、分析和做静态提示。以下示例在项目根目录运行，编译的是模块内的属性片段。

```bash
D=$(mktemp -d)
python3 -I -B lens.py index --root example -f design.f --mode full --db "$D/design.db"
python3 -I -B lens.py compile-sva --db "$D/design.db" --module byte_stage - <<'SV'
assert property (@(posedge clk) disable iff (!rst_n)
    out_valid && !out_ready |=> out_valid && $stable(out_data));
SV
```

将 `out_data` 改为 `wrong_data` 可检验未声明标识符诊断。也能传文件路径。独立完整模块请同时省略 `--db` 和 `--module`。退出码 0 为 passed，1 为 failed，2 表示未能确认或参数不合法。只有 `mode=indexed` 加 `status=passed` 才表示针对目标的静态检查通过。检查 `diagnostics`、`checked`、`omitted`、`analyzed` 和 `conditional`。

- 在 `transaction_chain` 中只传 `answer_review`。其中设置 `brief=true`、`module="byte_stage"`，把带日志行号的要点和独立 sv 代码围栏放进 `draft`。看 `compilation`。用 Stop 或 `review-answer --checker-db` 时在答卷里另写一行 `断言模块 byte_stage`。有多处冲突的目标时不会猜测。
- 最多分析四个候选块，共 16 KiB。索引上下文最多 32 个模块名、13 份文件、共 256 KiB。使用默认参数和有限的条件编译环境，不读任意 include，不展开用户宏。过期、缺依赖、超限、非活动生成块等都可能导致 inconclusive。缺少指定前端返回 unavailable。独立编译子进程限时 3 秒，Linux 与 Windows 设置 512 MiB 内存限制。
- 编译仅检查语法、绑定和静态分析，`simulated=false`。仍需检查前件有实际命中、合法并发不误报、故障实际首报沿正确。带 `--claude-stop --close-loop --review-seconds 120` 时，长稿如已覆盖关键阶段且只缺少控制类候选线索，可以仅提示补查坐标。编译错误、时间矛盾等保留修订路径。预算控制追加请求，不能中止正在进行的模型推理。

<a id="after-044"></a>
## 从 0.44.1 合入的修复

### 排查信号中断

先看 `status`、`truncated`、`notes` 和定点查询的 `stops`。`clipped_expression` 表示驱动或控制表达式可能缺尾部，`clipped_binding` 表示端口实参达到 500 字符存储上限。为兼容旧索引，恰好 500 字符也保守提示。检查同时覆盖同模块的其他连接，触发提醒的语句未必与目标有关。沿返回的文件行号读取 `snippet`，再对特异名称做 `search_file`。无法从缺失片段判定断线。普通递归每个驱动最多追前八个名字，父层实参最多追前六个。已知禁用的条件分支被跳过，未确定的分支仍是候选。文件清单、宏和参数改变后重新核实配置。

兼容 schema 7。首次刷新旧库会为长度触顶的绑定建立稀疏索引，耗时受已有事实总数影响。高扇出摘要只在重新解析文件时生成，旧文件可继续逐项查。若需要消除旧绑定中由截断产生的半个标识符，或立即启用大扇出摘要，请使用新的数据库并按需提升到 full。保留旧库，避免多版本同时写入。

### 合并调用与复核

1. 保留原始症状。`debug_start` 可用通道、槽、间距、期望值或地址字面量对同一检查任务的候选调用排序。简单中文整数限零至九十九。优先直接参数，辅助线索限已采样文件的相邻赋值或能按声明绑定的配置调用。只检查至多 768 字节的前文、八个语句和四个辅助声明名。最多列两处调用。排名不证明该调用已执行。
2. 同名词一次最多合查八项。多处坐标用 `snippet.windows`，最多七个附加位置，每处 context 最大 24。需要专项复核时，完整配置可把关键观测和一条时钟断言合为一次 `answer_review`。若表格时刻有明确冲突，Stop 反馈最多给出四组物理行号和原始时刻。核实引用的事件，再修正对应行。
3. `assertion_preflight` 只提示生成块 begin/end 和直接蕴含断言的采样疑点。它可查完整模块、成对 generate 区域，或单独 SV 代码块中带失败动作的完整断言。时钟检查会跳过过程块、间接声明或预处理等不确定上下文。警告不算数值冲突，不能代替编译、非空触发和回归。
4. 短时复核不以另一个静态候选替换长稿已引用的检查器。相邻周期的重复控制样本需要原始字段、事务和门控全部吻合，且没有明确冲突等更强证据，才保留为提示。时间预算只控制是否请求再作答。不能从未触发重写推断验证已通过。

<a id="review-044"></a>
## 0.44.0 从首次偏离到实际报错

升级时同步替换 MCP 和 完整的 `skills/rtl-lens/` 目录，重启客户端。索引格式不变。0.43.1 分支的数组条件表达式、参数位置和日志引文修复已包含在内。

### 不知道信号名时

1. 将原始异常交给 `debug_start`。先看失败条件和 `final_checks.sites`，保留正常对照。调度次序、故障记录字段和字节选通可用于中文检索。静态排序仍需对照实际日志。
2. 对未映射的采样文本一次调用 `trace_events(timeline=true)`，不传过滤条件和 limit。完整、可解析的小窗口在空间允许时附加 `landmarks`，不挤掉实测行。`pre_high` 和 `pre_gate_samples` 只列选取的行号，同名门控可能来自不同实例。两项表示两个样本，不能展开为区间。`inspect` 提示阻塞前后变化或预期列差异。`cdc_candidates` 提示有限的写、读和等待记录，`blocked_samples` 是采样条数，不能直接当周期数。缺少提示时仍按原始样本排查。
3. 查 RTL 时把“内部接纳”“各通道握手”“从队列取出并比较”分别定位。一行一条记录，先确认 scope、事务、代次、时钟、沿前值和使能。稀疏日志里最早看见的变化可能晚于真实写入。核对复位、并发写和重选条件。
4. 在 `transaction_chain` 的 `answer_review` 中提交关键证据。`early_state.items[].turns` 提示同一停顿段内选择相同、改选、指针下降和单候选转多候选等观测。不同段保留代表性记录。`handoffs.corrections` 检查明确引用单行作消费证据的说法，区分门控受阻、沿后样本和同刻其他接口。前后各至多 16 个邻近位置，只有可区分时才给 `candidate_line`。仍需查原文和 RTL。候选不能证明事务所有权。
5. 回到比较器。首个静态候选若在 task 中，可用 `task_line` 找声明，`callers[].arguments` 和 `defaulted` 对应实参表达式与缺省项。只检查已采样源码中的直接调用和简单 ANSI 输入声明，最多 12 项、参数窗口 1024 字节。遇到重名、分支冲突、复杂语法或预算不足会省略映射。没有展开宏、执行任务或求值。即使参数表完整，也须确认调用路径和比较使能。

若有多个停顿段，`wait_samples` 只列实际观察到的阻塞请求，至多保留前四条和后四条。`omitted_waits` 是省略的记录数，`next_accept` 是后续采到的接纳行。比较时核对停顿期间选择是否改变，原候选未必获得接纳。FIFO 中同一指针和数据也可能再次出现。出现显式取消、实例切换或代次变化时，要重新建立写入与取出关系。

### 合成写入方案示例

两帧各 4 字节，负间隔 2 字节。逻辑首址分别为 `0x19` 和 `0x1b`。若使用相互独立、16 字节全宽、对齐地址的 INCR 写入，两帧都落在总线字 `0x10`。首帧覆盖 lane 9–12，次帧覆盖 lane 11–14。两帧重叠的 `0x1b`、`0x1c` 应按实际提交顺序验证最终内容。不要把它们当作保护字节。

```json
{"answer_review":{"brief":true,"verification_plan":{"address":"0x19","length_bytes":4,"beat_bytes":16,"frames":2,"gap_bytes":-2,"frame_address":["0x19","0x1b"],"awaddr":["0x10","0x10"],"last_word":["0x10","0x10"],"last_byte":["0x1c","0x1e"],"guard_bytes":["0x18","0x1f"],"last_wstrb":["0x1e00","0x7800"],"adjacent_overlap_bytes":2}}}
```

改把 `0x1e` 列入保护字节，应报冲突。也可传每帧 `first_wstrb` 或按拍展开的 `wstrb`。步距为帧长加有符号间隔。允许最多 16 帧，逐拍掩码清单最多 32 项，长帧可只验端点。实际有合并、窄传输、非对齐起始 AW、跨页或分段时，要查本设计的拆包规则。该计算不模拟实际总线。

### 修订前后

`revision.missing_pre_times` 列出首稿表格中时刻与沿前采样相符、在新表中未重新匹配的日志行。支持单行引用，或同时列出相邻 pre/post 且时间明确属于 pre 的引文。等价单位换算和拆开写可以保留匹配。改成散文也可能触发提示。核实旧表中何时接纳、何时才看到后态，避免修正一个数值时丢失原有证据。提示本身不构成实测错误，Stop 不自动替换答卷。

若首稿使用同一行的 `验证方案 address=8 length_bytes=4 beat_bytes=8 awaddr=[8] guard_bytes=[7,12]` 并通过核算，`revision.changed_test` 可提示修订稿是否换了配置、去掉原有检查项或保护字节，或已无法识别同一试验。改过参数的新方案即使单独算对，也应复核原场景。

## 从 0.43.1 合入的检查

### 有条件更新的数组元素

带括号的后件可使用二态条件表达式。以下合成例中，上一拍请求有效时，下一拍核对原槽。接纳则更新，阻塞则保持。先核实该协议是否允许其他写者在此时更新同一槽。

```systemverilog
assert property (@(posedge clk) disable iff (!rst_n)
    req |=> slots[$past(bank)][$past(idx)] ==
            ($past(take) ? ($past(pos) + 4'd1) : $past(slots[bank][idx])));
```

用 `healthy.pre` 给出 `req`、`take`、`pos`、`bank`、`idx` 和本拍所选元素。用 `healthy.next` 给出下一拍**原槽**元素，两个采样沿都给出复位状态。对数据给出定宽值或无歧义的模块声明。两臂都参与位宽和符号推导。若 `pos` 为 4 位且值为 15，两臂和比较对象都是 4 位时，接纳后预期为 0。将未选的保持臂扩成 5 位，求和也会扩成 5 位，预期变为 16。

选择条件用自身位宽。只有选中的分支参与槽位变化检查。两次在同一数组的直接元素间选择时，即使值相同也会核对下标。不会推断任意复合表达式的事务身份。缺少分支样本、未知位宽或历史不足时，保留未定结果。前件、复位表达式、局部参考线及动作块的支持范围保持不变。平面日志缺少数组布局时不会给出确定首报。

### 复核参数和引用

在 `transaction_chain` 复核请求中，`module` 与 `assertion` 同级。未映射文本日志使用 MCP 时，若把同一模块名误放在 `answer_review.assertion.module`，服务可移回 `answer_review.module` 后照常校验，在 `argument_repair.reason` 说明。模块名冲突、字段类型错误、其他未知字段仍报错。已映射的日志与直接调用仍使用严格参数。客户端若先校验 schema，请直接传规范位置。

复核采样表时可把日志行和时间分列，也可用表头 `日志行@时刻(ps)` 与单条 `L7@1000 READ`。可选事件名须与该行一致。分开写修后预测。复核不把等式的结果记在末项操作数上。若本地 Stop 已要求修订，可提示保留核对过的 pre 时刻，并单列相邻 post 的实际时间。两个时刻本身不能证明因果。

[项目首页](README.md) · [English](README.en.md) · [测试方法与结果](VALIDATION.md) · [跨周期事务示例（英文）](dev/ownership/README.md)

在项目目录注册一次，之后直接在 Claude Code 中提问。服务器使用本地 stdio 和 SQLite，托管模式下空库也能连接。当前默认配置见[工具选择](#profiles)。

旧的 `full` 接口在托管模式下有 17 个工具，附加 VCD 后 18 个，附加文本或 JSONL 后 22 个。只读预建库对应 11、12、16 个。旧事务快照可能需要重扫日志。升级后重启服务，检查客户端的工具许可范围。

<a id="review-043"></a>

### 0.43.0 跨沿数组、采样缺口和短答卷

索引已就绪且只有原始现象时，用 `debug_start` 查检查器。根据证据缺口决定是否继续。工具预算只能约束调用次数，无法限定模型生成长度、费用或实际用时。

**一次读取更多物理行。** 对没有映射的普通文本日志，先向 `trace_events` 传 `{"timeline":true}`。省略 limit 最多看尾部 512 条匹配采样，实际返回仍受 14,500 字节限制。事件、实例、时钟、边沿、采样相位和字段列表必须能一致分组。每组 fixed 是共有字段，columns 是其余字段名。例中两次观测都看到 valid=1、ready=0，第三次才看到 ready=1。

```json
{"fixed":"REQ scope=top.u clock=clk sample=pre","columns":"valid ready","samples":["L2@100 L4@110 | 1 0","L8@140 | 1 1"]}
```

按 L 后的物理行号还原各组顺序，@ 后的时刻以顶层 time_unit 为准。每个列值只适用于竖线前明确列出的采样。两次相等不能证明中间状态不变。无法可靠分组的记录保留原文。returned 统计采样数，rows 长度是组数加未分组行数。遇到 partial、truncated、混合单位或没有绝对行号的字节尾窗，不能推断最早异常。需要原文时，用 `{"lines":[2,4,8]}` 单独查有物理行号的记录。原来的 compact 和常规 trace_events 视图继续可用。

**会换槽的断言。** 将下列合成输入交给已附加采样日志的 `transaction_chain`。两个采样沿之间，选择器从 bank=0、idx=1 切换为 bank=1、idx=2。样本只需列出实际相关元素。

```json
{"answer_review":{"brief":true,"draft":"~~~sv\nassert property (@(posedge clk) fire |=> $stable(cells[bank][idx]));\n~~~","healthy":{"pre":{"fire":1,"bank":0,"idx":1,"cells[0][1]":5},"next":{"bank":1,"idx":2,"cells[0][1]":7,"cells[1][2]":5}}}}
```

`semantics.healthy=satisfied` 表示附带的样本上表达式求值为真。这里新槽值 5 恰好等于旧值 5，但原槽内已变成 7。因此 `index_check.status=changed` 会和求值结果同时出现。若协议要求原槽保持，可把后件改成 `cells[$past(bank)][$past(idx)] == $past(cells[bank][idx])`，再用同一样本回放。这个例子没有证明哪种事务行为合法。same 只适用于给定的取值，unverified 需要补充证据。

可复核一至两个动态下标、有限的历史选择及定宽元素的位选和切片。优先提供目标 module 与明确位宽。只按已支持的静态声明或样本展开的元素做二态检查，无法推断 `new[]` 的分配长度、队列生命周期或越界读取值。未知布局、历史不足、混用整字和矛盾元素都应检查 inputs 的 missing、unused_packed 和 warnings。不会从故障日志自动生成健康测试的结论。

**首报和观测缺口。** `assertion_edge.first_sampled` 只说明当前观测窗口内、给定假设下可证的失败尝试。不能据此断言模拟器已报警。若缺连续周期、同一实例、明确边沿、使能、复位、历史或实际数组元素，先看 `observation_gaps` 的 codes、action 及可用的 fields、lines。trigger_line 只指已知的触发位置。earlier_change 只定位更早的状态变化。用原始信号名逐沿补采后再查。分别保留更新前采样、NBA 后打印与后件所需的下一采样。失效或不明确的复位段不用于证明一次跨沿失败。

**控制重复输出。** `answer_review.brief=true` 合并普通检查计数，保留未查数量、关键冲突、观测缺口和下标风险。比较时检查 summaries、submission、window 和 reduced。太大的请求仍应按独立结论拆分。draft 仅放关键 L 行取值、结论、检查点和一条完整的 sv 围栏属性。若属性和所在模块可明确识别，无需在 assertion.property_text 再抄一遍。需要核对时钟时仍给出 assertion.line 和 operator。仅有下标重选的可能性时提供提示。样本已显示换槽或出现合成算术反例时，闭环可请求一次局部复核。运行 `review-answer --claude-stop` 时仍需显式启用 `--close-loop` 才能要求模型修订。

### 0.42.1 分支合入的局部参考式

同一 sv 代码块内的定宽 wire，以及定宽 logic 和唯一连续赋值可参与后件复核。工具只展开一层，并按声明位宽和有符号性处理赋值。修改被引用的参考公式会触发修订差异。条件赋值、多驱动、引用环、跨块绑定和复杂动作块仍需单独核实。

下面是独立的合成例子。若计数值为 40，8 位偏移为 0xff，数学预期是 39。把无符号计数直接与 8 位 $signed 偏移相加可能先发生零扩展。先将偏移明确扩为 16 位，再参与加法。

```systemverilog
wire [15:0] expected = count + {{8{delta[7]}},delta};
assert property (@(posedge clk) disable iff (!rst_n)
    enabled |-> result == expected);
```

把 wire 和断言原文一起放入 draft。为 healthy.pre 提供 count、delta、enabled、rst_n 和 result 的独立取值，省略 expected。负偏移合成样本只用于排查风险。需要核对输入约束、位宽及采样域，确认触发是否真实可达。

<a id="review-042"></a>

### 0.42.0 从原始采样追到检查沿

配套更新 [Skill](skills/rtl-lens/SKILL.md) 与服务。遇到验证失败，先用 `debug_start` 查对应任务和检查器。无映射的文本日志可直接调用 `trace_events`，下面三行分别是独立调用的参数。最后一行用于完整配置的 `transaction_chain`。

```jsonl
{"compact":true}
{"lines":[8,11,27]}
{"answer_review":{"register_module":"regs","draft":"base=0x200，base+16/+20 对应 0x208/0x20c。"}}
```

- 第一次读尾窗，省略 limit 最多取 192 行，仍受响应字节上限约束。带 group 的行将 `shared[group]` 与 text 合读，共同项在返回组内逐行相同。检查 scope、采样相位和时钟，不能跨缺行推断相邻周期。第二次按物理行号合查至多 48 行。missing_lines 表示窗口中未找到，omitted_lines 表示命中但响应放不下。对没有绝对行号的字节尾窗、JSONL、已映射日志或 VCD，改用常规查询。
- 示例里十进制偏移 16 和 20 应对应 0x210 和 0x214。查看 `field_ownership`。同一行的明确基址可直接复算。需要依据源码时，指定译码模块、完整字段名和地址。遇到条件常量、不唯一译码或只有两个相同的读值，不能据此认定字段归属。
- 交卷前把主断言和实际证据一起交给 answer_review。对支持的单时钟表达式，`assertion_edge.first_sampled` 表示已回放的采样中最早可证的条件性失败。它不保证覆盖仿真起点。只有前件时间和明确周期时只能推算检查时刻。跨复位、缺失采样、复杂 SVA 或实际模拟器报错仍需原始记录。
- `revision_integrity` 检查明确的十六进制与十进制等式。带 previous_draft 时比较已引用的单接口沿前握手和相邻同域数值变化。遗漏提示用于逐行回查，不能替代事务身份判断。无日志时给出能推翻当前推测的实验，不应声称已验证。

<a id="review-041"></a>

### 0.41.0 先核实检查器，再设计能区分根因的复测

按[工具选择](#profiles)安装完整 Skill 目录并启动新会话。输入 `/rtl-lens 写入总量正确，第二帧起始字节错误`，确认客户端展开的是本版正文。单独更新服务不会替换旧 Skill。工程未知时先找实际比较点和使能，沿同一事务回查首次偏离。用握手或状态装载区分可见和消费。保留正常对照，给出修复前后不同的预期。

附有文本或 JSONL 观测时，在 `transaction_chain` 中单独传以下参数。示例为**合成复测设计**，不要求观测中已经出现这三帧。

```json
{"answer_review":{"verification_plan":{"address":"0x19","length_bytes":4,"beat_bytes":16,"frames":3,"gap_bytes":4,"awaddr":["0x10","0x20","0x20"],"wstrb":["0x1e00","0x1e","0x1e00"]}}}
```

- `verification_plan` 假定每帧独立、帧内字节连续、按对齐的全总线宽度递增写。下一帧起址加上帧长及有符号间隔。例中起址依次为 0x19、0x21、0x29。后两帧对齐地址相同，选通范围分别是 lane 1 至 4、9 至 12。将第二项选通改成 0x1e00 应报告冲突。地址列表只列每帧第一笔 AW，选通列表覆盖全部 W 拍。最多 16 帧，列表最多 32 项，宽值用十六进制字符串。跨 4 KiB 时另核实拆分。窄传输、跨帧合并和非对齐 AW 需按 RTL 单独推算。
- `assertion_edge` 复查正文所说的失败沿与单时钟断言。前件末沿为 E，`|=>` 无额外延迟时在下一个采样沿检查。E 同时有报警可能来自更早的尝试。没有连续时钟、复位、使能与实测首报证据时保留未知。`witness` 提供有限样本下的条件性回放。
- 用 `draft` 和 `previous_draft` 比较修改前后。`revision_delta` 对照 L 行引用及已采样字段，包括表格、否定句和被删陈述。先修硬冲突，保留正确段落。仅改变排版或等值进制不应被算成新错。存在截断、证据缺失或歧义时人工复核。所有检查均有范围限制，仍需仿真验证。
- 先用一次集中的复核，只有具体证据缺口才补查。Skill 的调用建议和 Stop 软预算都不会强行终止客户端。评估升级时同时记录加载的 Skill 版本、首稿与修订耗时、失败调用和原检查器结果。

<a id="review-040"></a>

### 0.40.0 从采样到局部修订

附加文本或 JSONL 观测后，调用 `transaction_chain` 的 `answer_review`。读以下报告时，先看行号对应的原始采样。可信样本窗口最多 512 行。对缺行、混合时间单位、复位和歧义保留不确定性。下面的日志是合成示例。

```text
ns=1 WRITE scope=u.q clock=a sample=pre wp=2 header=13 detail=55 valid=1 ready=1
ns=2 READ scope=u.q clock=b sample=pre rp=2 header=13 detail=55 valid=0 ready=1 empty=1
ns=3 READ scope=u.q clock=b sample=pre rp=2 header=13 detail=55 valid=1 ready=1 empty=0
ns=3.1 STATE scope=u clock=b sample=post record3=55
```

- `cdc_identity` 联合检查同一 FIFO 的写入、阻塞时可见的载荷、读握手及邻近的状态观测。这里 L2 不能算读成功。L4 只能提供较晚观察到的匹配候选。需要另查落账使能、实际指针编码和复用关系。多条路径时在草稿引用目标读握手行。
- `early_state` 查找较早的实测与期望差异、阻塞时的状态变化、启动附近的同值和装载候选。确认后续错误确实源于该状态，并排除合法并发。缺采样时不能证明找到了全局首错。
- `index_claims` 核对显式字段布局、声明宽度、数组边界及简单读写选择。例子是 `word[8:4] = tag` 和 `L7 写入 fifo[1]`。寄存器模块可用 `register_module` 指定。复杂宏、条件赋值、动态拼接或重名范围可能无法确认。只检查少量明确声明和直接拼接，需区分向量局部切片与整个寄存器布局。
- `edit_receipt` 给出原稿、修改稿的 SHA-256 和原稿行号。用下列参数局部替换，核对 `revision` 和新问题后再交卷。也可继续用原来的 `previous_draft` 加 `draft` 方式。

```json
{"answer_review":{"previous_draft":"L1 写入。\nL2 已接纳。","edits":[{"line":2,"old":"L2 已接纳。","new":"L2 数据可见，empty=1，未接纳。L3 才握手。"}]}}
```

每次可给 1 至 8 项替换。行号从 1 开始，基于同一份原稿。旧行必须逐字匹配（不带换行符）。每个新值最多 8 行，原值和新值各最多 2048 个字符。重复行号、过期原文或超限时整批拒绝。MCP 的原稿与结果分别限 4096 字符。工具只在内存重建文本并重新复核，调用方负责采用修改。

本地用法如下。将上例中的数组单独存为 `changes.json`，原稿存为 `first.md`，日志存为 `run.log`。命令行支持 32768 字符的完整答卷，输出还包含 `edited_draft`，不会改写文件。

```bash
python3 -I -B lens.py review-answer --capture run.log --edits changes.json first.md
```

Claude Code 的 Stop 事件需要模型提交完整答卷。钩子只指出原稿中的待核位置，要求保留其余证据，无法代替客户端修改历史消息。`--review-seconds` 剩余不足 150 秒时，从 0.41.0 起，对至少 1200 字符的长稿，单独出现位宽不明的预测或已有检查器引用时的另一个静态候选，通常只提示人工复核。明确冲突、并发风险和可核对的握手缺口优先。第二次 Stop 不再要求生成。剩余额度、调用数和 0.39.0 的时间分档继续适用。

<a id="review-039"></a>

### 0.39.0 核对修订前后的证据

在已附加文本日志的工程里使用 `transaction_chain` 的 `answer_review`。给出 `lines` 时可获得采样字段的候选端口。给出 `draft` 或显式断言后优先核对实际使用的标识符。也可以在本地检查两份完整答卷。

```bash
python3 -I -B lens.py review-answer --capture run.log --checker-db design.db --previous first.md final.md
```

1. 先看 `revision.missing_checkers`、`changed_claims` 和 `guard`。控制条件、操作符、简单下标及引用范围的变化都值得核实。比较只覆盖有限长度的字面表达式。移动源码、重排断言或更换等价写法也会产生提示。
2. 若日志把 `launch_i` 记成 `launch`，在 `signal_mapping.items` 区分具名直连 `named_connection` 与方向词缀猜测 `spelling_only`。先查实例、端口、时钟及监视器赋值。候选只供核对，不自动改写断言。只读可信的带时刻采样，最多检查 512 行、8 个作用域和 3 个模块，每个源片段受 256 KiB 限制。重名、复杂生成层次、超大模块或缺失声明可能导致无候选。
3. 打包值从最高位向最低位列出每段的位宽和无符号数，包含保留位。下例为 24 位，正确结果是 `0x120034`，中间的零不能省略。

```json
{"answer_review":{"fields":[{"value":"0x1234","parts":[{"width":8,"value":18},{"width":8,"value":0},{"width":8,"value":52}]}]}}
```

也可在草稿写 `修复后 packet={8'd18,8'd0,8'd52}=0x1234`。支持 2 到 16 段，总宽最多 256 位。重算只检验所给布局及算术。推测值和实测分开，位宽不明时不能凭下划线确定字段。查 `bits.issues` 及 `packed_unresolved`。

**限制复核轮次与用时**

在下文可信项目的 Stop 命令末尾附加 `--close-loop --review-seconds 120`。可由运行器再传 `--remaining-calls N` 及同会话首稿。时间额度 0–86400 秒，从本次本地核对开始扣除。未指定时沿用原策略。

| 本地核对后的剩余时间 | 首次 Stop |
| --- | --- |
| 少于 15 秒 | 保留本地警告，不请求重写 |
| 15 到不足 60 秒 | 仅针对冲突、断言并发风险或具体端口候选等请求修订 |
| 60 到不足 150 秒 | 也可补齐可核实的证据缺口，只使用已读结果 |
| 至少 150 秒 | 有剩余调用额度时可建议一次补查 |

二次 Stop 只警告。插件无法控制远端生成速度，软额度不能替代客户端总超时。启用该选项不会保存首稿或安装全局钩子。

<a id="review-038"></a>

### 0.38.0 从合法并发到实际失败检查

假设一个调度器允许独立请求在另一任务运行时完成。下面的示例只检查忙时所有完成者是否属于任务。

```systemverilog
assert property (@(posedge clk) disable iff (!rst_n)
  (accepted && busy && live[id]) |-> members[id]);
```

把这条断言连同代码围栏写在答稿中。检查 `candidates.items[].effect.trials` 的两个合成分支。非成员完成时，原断言在本沿已经失败，下一沿受保护位保持或误改都不影响结果。`legality=unverified` 表示必须先确认这个输入能否合法发生。若接口契约本身要求独占，检查成员资格可能完全正确。

当完成可以独立发生，且已排除复位、所有权切换和其它合法计数写入时，可以在示例设计里改查实际计数器。`other_update` 表示这些合法更新，需按真实设计给出门控。

```systemverilog
assert property (@(posedge clk) disable iff (!rst_n)
  (accepted && busy && live[id] && !members[id] && !other_update)
  |=> $stable(total));
```

先让健康设计真正触发前件，再让故障设计在相同输入下计数误增，最后用修复版确认恢复。模型生成的断言仍需绑定并复仿。

**从报错往回查**　`debug_start` 使用症状与已读前缀。调用 `transaction_chain` 的 `answer_review` 时提交含症状和证据的 `draft`，可自动在已有索引中再查候选。检查 `final_checks.sites` 的 `file`、`line`、`condition_line`、`condition` 及可用的 `callers`。`draft_reference=exact` 只说明候选被引用。必须对照运行报告、调用实参、门控、比较值和真正接纳沿。重名、截断、宏、间接调用或缺少观测都可能使关联不完整。结果为空时缩小范围并用 `search_file` 与 `snippet` 核实。

**本地复核**　下面的命令使用已有索引。只传入可信项目的数据库，命令不会建索引。省略 `--checker-db` 仍可只核对日志。

```bash
python3 -I -B lens.py review-answer --capture run.log --checker-db design.db draft.md
```

在下文 Claude Code Stop 的命令中可以追加 `--checker-db /data/design.db`。会话运行器知道余量时，可在 `--claude-stop --close-loop` 后追加 `--remaining-calls 0` 至 `10000` 的整数。它只指导复核，不改变 MCP 的实际调用上限。静态配置不知道实时余量时省略即可。首次 Stop 仅对可查的缺口、冲突或并发风险请求一次修订。余额为零时不建议新查询，单独的候选检查器不会要求重写。第二次只发提示。默认不写答卷，也不从模型内容读取数据库路径或调用余量。

<a id="review-037"></a>

### 0.37.0 从内部采样核对断言失败时刻

同一个地址可能在内部接口被接纳，过几拍才出现在总线上。以下是虚构的六行采样。将其保存为 `edges.log`，保留末尾换行。

```text
ns=5 PIPE scope=m.src clock=k edge=posedge sample=pre cycle=1 next_step=8 step_q=2
ns=10 PIPE scope=m.src clock=k edge=posedge sample=pre cycle=2 step_q=8 next_pos=32 pos_q=24
ns=15 PIPE scope=m.src clock=k edge=posedge sample=pre cycle=3 pos_q=32 valid=1 ready=1 addr=32 take=1 ack=0
ns=20 PIPE scope=m.src clock=k edge=posedge sample=pre cycle=4 take=0 ack=0
ns=25 BUS scope=m.link clock=k edge=posedge sample=pre cycle=5 awvalid=1 awready=1 awaddr=32
ns=30 APB scope=m.reg clock=p edge=posedge sample=pre valid=1 ready=1 write=0 addr=0x44 prdata=0
```

下面的答稿把总线握手时刻写成了断言失败时刻，还给一个读地址指定了字段名。将其保存为 `answer.md`，包括断言围栏。

```text
L3 内部接纳，L5 写地址握手。
L6 APB 读 0x44，remaining 字段为 0。
~~~sv
assert property (@(posedge k) take |=> ack);
~~~
断言在 15 ns 触发，25 ns 评估失败。
```

把这两个文件放在工具目录，运行下面的命令复核全文。

```bash
python3 -I -B -X utf8 lens.py review-answer --capture edges.log answer.md
```

如果 MCP 服务已附加这份日志，也可以调用 `transaction_chain`，通过 `answer_review.draft` 提交同一份文本。

```json
{
  "answer_review": {
    "draft": "L3 内部接纳，L5 写地址握手。\nL6 APB 读 0x44，remaining 字段为 0。\n~~~sv\nassert property (@(posedge k) take |=> ack);\n~~~\n断言在 15 ns 触发，25 ns 评估失败。"
  }
}
```

| 输出 | 本例的核对结果 | 还要查什么 |
|---|---|---|
| `segments.precompute` | L1 的 `next_step=8` 在 L2 出现于 `step_q`，L2 的 `next_pos=32` 在 L3 出现于 `pos_q`。两条漏引的日志行在 `missing` 中 | 根据 `matches` 和 `unsigned_equalities` 回查组合表达式、初始化、装载、停顿及围栏。名称相似且数值相等只能提示可能的传递路径 |
| `handoffs` | `internal` 指向 L3 的内部握手，`bus` 指向 L5 的 AW 握手 | 最多各列四条邻近观察。核实事务身份、内部使能和接口时钟。地址相同不能证明是同一事务，AW 也不能证明 W 已被接纳 |
| `witness.items` | L3 在 15 ns 触发，`\|=>` 在 L4 的 20 ns 检查，`ack=0`。草稿写的 25 ns 得到 `wrong_failure_edge` | `conditional_failure_time` 是根据两态沿前采样得到的条件性结论。对照真实仿真器报告，确认复位、禁用条件及更早尝试 |
| `registers.fields` | L6 确认 `0x44` 读回 0。没有解码源码，`remaining` 的归属仍是 `inconclusive` | 提供读解码模块，逐个检查基址、步长、字偏移、高低字和检查器。连续相同的读值无法确定字段名 |

寄存器核对时，在 `answer_review` 加入 `"register_module": "csr_bank"`，或在 CLI 增加 `--register-source csr.sv --register-module csr_bank`。替换成实际文件和模块名，单个源文件上限 256 KiB。字段归属只直接核对简单、独立的 `always_comb case` 完整输入地址解码和唯一的直接赋值。动态索引只提供候选位段，不能确定分支是否生效。

失败时刻核对只支持能绑定到唯一时钟和作用域的简单单时钟蕴含式。明确记录 `scope`、`clock`、`edge` 和 `sample=pre`。对 `|=>` 还需相邻且唯一的 `cycle` 计数，不能用下一行、沿后打印或总线时刻代替。每次最多详查八条失败时间陈述。证据缺失时查看 `unchecked`、`omitted` 和 `unknown`，按需拆分或补采。

<a id="review-036"></a>

### 0.36.0 对照首稿、沿前状态和备选断言

沿用原索引，升级后重启服务。下面两行是假设的采样，第一行的沿前同步值已经为 3，第二行才接纳。把它们保存到 sample.log。

```text
ns=5 READ scope=u.q clock=per sample=pre rp=2 valid=0 ready=1 empty=1 wg_r2=3 data=0x1c
ns=7 READ scope=u.q clock=per sample=pre rp=2 valid=1 ready=1 empty=0 wg_r2=3 data=0x1c
```

调用 `transaction_chain`，传入如下参数。

```json
{"answer_review":{"previous_draft":"L1 沿前 wg_r2=3，empty=1。L2 接纳","draft":"L1 沿前 wg_r2=1，empty=1。L2 接纳"}}
```

也可以把两段文字分别存成 first.md 和 final.md，直接运行以下命令。

```bash
python3 -I -B -X utf8 lens.py review-answer --capture sample.log --previous first.md final.md
```

- 看 `cdc_edges.issues` 的草稿行号、原始日志行号、相位、字段和实测值。确认已关联的 FIFO 路径时，`segments.cdc_edges` 最多列出六行，省略数量另计。只有同一时刻、时钟和端口的唯一显式 post 可放到同行。下一拍 pre 不能证明上一拍 NBA。未记录、复位和歧义保持未知。
- 看 `revision.recommendation`。本例为 `hold_revision`，建议暂缓采用改稿，按新冲突逐项修正。`compare_evidence` 提醒人工对比缺失或变化，`inconclusive` 表示检查受限，`manual_review` 仍需人工复核。`guard` 比较有明确引用且匹配观测的赋值及候选断言，最多追踪 64 个字段，改写、简写也可能导致匹配消失。删除冲突句不代表已修正。未自动替换或存储模型答卷。
- `readback` 只检查部分中文全称否认。需要有明确接纳、读方向和数值可用的 APB 监控样本。仅有通用 data 而方向不明时保持未知。Stop 钩子只返回固定指令与位置，`--close-loop` 最多要求一次修订，二次 Stop 可由调用者用 `--previous` 传入本场已保存的首稿。
- `candidates.items` 给出每条候选的草稿行、状态和独立健康检查结果。保留时钟、禁用条件、采样关系。每次最多详细检查 8 条，超限看 `omitted`，排除的反例看 `excluded`，未核项须拆开提交。不要把 `checked` 当作仿真通过条数。只有提供合法、非空且时钟一致的 `healthy` 样本才能核对该样本。合成的反例仅提示需要确认的设计假设，涉及复杂时序或外层绑定时仍须仿真。主断言的求值时刻不能套给备选。

#### 工具调用预算

`serve` 和 `register_claude.py` 可用 `--call-budget N`，范围 0 至 10000。默认每条 stdio 连接在第 14、18、20 次提醒，结果剩余空间不足会延后。成功、错误、重复查询及索引操作都计数。近期相同查询最多提醒两次，保留最近 32 个请求的摘要。Claude Code 的结果内含 `call_budget`，其他客户端需读取额外文本块。不要假定每次都有提示。建议先复用已读证据，把剩余次数留给缺口和最终核对。

软预算不拒绝调用。若有固定上限，用 `--call-budget 30 --hard-call-limit`。此时第 31 次及之后的工具调用都会被拒绝，包括索引状态和取消。长索引建议使用软预算。新建连接重新计数，同一连接重新握手不会清零。`--debug-budget` 只控制 debug_start 后的检查点，两者均设为 0 可关闭这两类计数提醒。

<a id="review-035"></a>

### 0.35.0 反查起点与修订核对

重启 MCP 服务即可使用原索引。以下为合成示例。为服务绑定文本采样日志，并索引包含 `module regs; localparam logic [15:0] RUN=16'h20, ALARM=16'h24; endmodule` 的小文件。

```text
ns=10 BUS scope=u clock=src phase=pre start=1 word=7
ns=20 BUS scope=u clock=src phase=pre start=0 word=7
```

先调用 `transaction_chain` 核对首次异常。以下参数刻意把起点放到第二行。

```json
{"answer_review":{"anchor":2,"first":{"field":"word","expected":4,"start":2},"draft":"L2 首次异常 word=7"}}
```

当指定范围开头已经异常，查看 `first.expansion` 的停止原因和 `first.earlier`。标有 `outside_start` 的第一行只供核查。确认任务和期望值从启动沿就适用后，删去 `start` 或改为 1 再查。`expand:false` 可严格保留原边界。仅在可信窗口内回看，窗口最多 512 行。缺失采样、任务边界、复位、所属关系不明或同沿歧义会限制结论。

再用同一份日志核对两稿。寄存器译码与断言不在同一模块时，使用 `register_module` 指定译码模块，保留 `module` 给断言。省略前者时会尝试后者。

```json
{"answer_review":{"register_module":"regs","previous_draft":"0x20=RUN","draft":"0x24=RUN"}}
```

- `registers.issues` 指出 RUN 的实际地址为 0x20。核实源行、地址单位和译码逻辑。模块必须唯一，源码文件不超过 256 KiB。仅核对支持的声明和简单常量表达式。可覆盖参数、宏、名称歧义和未知表达式不能作为确定映射。建议用单独的地址和寄存器名列，读值另列。
- `revision.introduced` 为新增的可识别冲突数，本例为 1。`retained` 为仍在的冲突数，`no_longer_reported` 包括删除的说法。`lost_references` 和 `lost_primary` 提示原引用或主断言可能丢失。内容超限或检查结果被省略时可能无法比较。每稿上限 4096 字符。两稿必须针对同一份证据，工具不会记忆上次请求。
- 检查类似 `(busy && complete) |-> owners[id]` 的断言时，用 `assertion.property_text` 提交主断言。若 `examples.scenario` 为 `concurrent_nonmember`，比较 `examples.examples[0].sample` 与仅替换成员位的 `counterfactual.replace_pre`。先确认是否允许其他事务独立完成。若允许，检查非成员完成后受保护的计数器是否保持，并单独处理复位、启动和同拍合法更新。合成样本不能证明硬件会进入该状态。

命令行可核对每稿最多 32768 字符的完整文本。由操作者选择两个答卷文件和可选寄存器源码，MCP 调用不能指定本机路径。

```bash
python3 -I -B -X utf8 lens.py review-answer --capture run.log --previous first.md --register-source regs.sv --register-module regs revised.md
```

使用下节的 Stop 钩子时，首次调用照常使用 `--close-loop`。若外部运行器保存了本次会话的首稿，在修订稿的 Stop 调用中追加 `--previous` 和该首稿路径。第二次只提示，不再阻塞。不要跨会话共享首稿。默认不保存文本，不安装钩子，也不能从一次独立的 Stop 事件恢复上一稿。

<a id="review-034"></a>

### 0.34.0 区分首次观测、首次使用和实际消费

沿用原数据库和工具名，重启 Claude Code 中的服务。以下为自造的文本采样日志。假设同一任务期间期望 `word` 始终为 4。

```text
ns=10 BUS scope=u clock=src phase=pre start=1 word=4
ns=20 BUS scope=u clock=src phase=pre start=0 word=7
ns=30 BUS scope=u clock=src phase=pre start=0 word=7
```

为 `transaction_chain` 提交以下参数。

```json
{"answer_review":{"anchor":3,"first":{"field":"word","expected":4,"start":1},"draft":"L3 首次异常 word=7"}}
```

第 3 行确有异常，第 2 行已与期望不符。`first.earliest_observed_mismatch` 指向第 2 行，`first.status` 为 `contradicted`。只有恒定的期望值才适合这种检查。若没有期望值，可仅提交带日志行和字段赋值的草稿。自动识别的 `first.earlier` 只是同值候选，会跳过常见控制值 0 和 1。检查单比特时请显式指定 `first`。

- `anchor` 和可选的 `first.start` 都是从 1 开始的物理日志行。后者指定本次比较的最早适用采样。检查同一作用域、时钟和采样阶段，遇到复位、任务切换、歧义和记录缺口时收缩范围。不可达的起点按未知处理。即使字段不符也只能说明当前可信窗口中的观测，不能证明未采样的沿。
- `segments.visibility.waits` 展示阻塞段的起止行、总线值和实际门控，`accept` 单列接纳沿。例如空标志仍为 1 时已可读到数据位，须等有效与就绪成立后才能声称接纳。核对 `gaps`、省略计数与复位历史。数据相同不能证明事务归属，缺少采样时明确留空。
- 复核 `field=0x...` 时，`0x12_0` 数值为 `0x120`，与 `0x12_00000000` 不同。检查 `actual_display_bits`、`suggested` 及可能的低位漏零数。显示位数来自完整日志的十六进制位数。声明位宽仍要查源码。多行时间范围或混合预期、否定句、未知数值可能无法判断。

#### 在交卷时请求一次修订

按下一节的 Stop 配置，在命令行末尾加 `--close-loop`。下例只给当前可信项目启用。先将绝对路径改为本机的入口和同一份只读日志，不能与 `--retry` 同时使用。

```json
{"hooks":{"Stop":[{"hooks":[{"type":"command","command":"python3 -I -B -X utf8 /opt/edgeweave/lens.py review-answer --capture /data/run.log --claude-stop --close-loop","timeout":40}]}]}}
```

检测到明确数值矛盾、读侧可见与消费说明缺失、或更早同值候选时，钩子给出待复查的答卷或日志行号，要求模型核实后重交全文。反馈使用固定文字和行号，避免把日志内容作为指令。仅在客户端声明 `stop_hook_active=false` 时请求修订。接到活动中的 Stop 事件仍会检查全文，残留问题只提示。该保护依赖客户端事件状态，钩子不保存会话。仍建议限制客户端总轮数。修订会增加模型用量。首次部署可先使用下一节的只提示模式。

如需离线复核保留的两稿，对两份文件分别运行 `review-answer --capture LOG FILE`。结合全文摘要、检查覆盖和原始行复核。未发现问题不代表证据齐全。

<a id="review-033"></a>

### 0.33.0 追踪每个阶段并检查最终文本

在原始文本或 JSONL 采样日志上调用 `transaction_chain`。下面是一个假设的例子。第 12 行是发送端接收请求的时刻，配置位可以在空闲期保持为 1。

```json
{"answer_review":{
  "anchor":12,
  "draft":"L12 请求被接收，实际载荷仍需核实。",
  "channels":[{"line":12,"channel":"default"}],
  "assertion":{"line":12,"operator":"|->","property_text":"@(posedge clk) disable iff (!rst_n) cfg_en && active |-> ok"},
  "scope":{"active":"active","enable":"cfg_en","clock":"clk","edge":"posedge","reset":"rst_n","reset_active":0},
  "healthy":{"pre":{"active":1,"cfg_en":1,"rst_n":1,"ok":1}}
}}
```

1. 检查 `segments.stages` 的行号，回到原始日志确认门控、事务标识、载荷及复位。区分写入、可见但受阻、真正接收、更新前采样、更新后状态、下一次观测和读回。连续行号不能证明因果关系。`missing` 仅表示缺少引用，`unexplained_waits` 提醒检查文字是否同时说明载荷可见和阻塞条件。候选太多、证据不完整、跨复位或时刻不可靠时允许留空。结合 `reverse`、`followup.items` 和 RTL 找到第一次使能的比较。
2. 在 `assertion_scope` 中查看配置单独触发、常量关闭、活动极性、时钟、复位及合成空闲样本。`active` 为一位无符号控制，默认高有效，低有效用 `active_value: 0`。可另给高有效配置 `enable`。复位信号及其有效值须成对给出。提供真实健康样本验证可达性。空闲探针触发只提示风险，误报须由合法健康流量确认。跨拍还需排除任务切换。
3. 完整配置的 MCP 原始日志模式对部分参数自动拆批。`snippet.also` 超过 5 个，或多行请求的 `context` 超过 24 时，保留原上下文拆分。`answer_review.values` 每批最多 8 项。首批立即执行，其余依次调用 `argument_repair.next_calls`。后续批只核对剩余数值，需自行汇总。超过 16 批或字节预算时显式报错。未配置快照且尚未扫描时，`trace_events.from_line` 可在首个有界窗口内直接定位。不会猜测字段、放宽类型或改写采样时刻。

#### 核对真正交出的答卷

MCP 只看到调用者提交的草稿。可把最终 Markdown 文件交给本机命令，或通过标准输入传入。

```bash
python3 -I -B -X utf8 lens.py review-answer --capture /data/run.log answer.md
```

输入为 UTF-8，最多 32768 个字符。报告给出原文摘要 `draft_sha256`、答卷行号、数值矛盾、超出窗口的引用和待查环节。按 4096 字符分页，跨页延续常规表头。超长单行跳过。引用、代码和示例会尽量排除。仅尝试检查首个支持的断言代码块。显式算式、十六进制字段、时间范围和位图只在可判定时核对。不能判定的项、备选阶段、可能重叠的计数均不可当作通过率。仅取有界日志窗口，请先核对 `window`。普通文本复核无需联网。

如希望在 Claude Code 结束回复时自动检查，可在可信项目的本地配置中按需合入以下 [Stop 钩子](https://code.claude.com/docs/en/hooks#stop)，将两个绝对路径换成实际路径。默认安装不修改钩子。

```json
{"hooks":{"Stop":[{"hooks":[{"type":"command","command":"python3 -I -B -X utf8 /opt/edgeweave/lens.py review-answer --capture /data/run.log --claude-stop"}]}]}}
```

只解析不超过 1 MiB 的事件中的 `last_assistant_message`。默认只提示。命令末尾可加 `--retry`，仅在明确数值冲突且 `stop_hook_active` 为 false 时请求一次修正。缺失、格式异常、作用域风险和证据不足仅提示。钩子不回传原文片段。自动修订可能增加耗时和模型用量。未配置时使用文件命令即可。

<a id="review-032"></a>

### 0.32.0 从缺失输入到可复查的证据

在附带文本或 JSONL 日志的会话中，单独给 `transaction_chain` 发送下列参数。示例模块 `packet` 声明了 `localparam logic [2:0] DONE=3'd5;`、`logic [2:0] state;`、`logic signed [7:0] offset;`。场景假设完成时允许负偏移量。

```json
{"answer_review":{
  "module":"packet",
  "draft":"state == DONE |-> offset < 0",
  "healthy":{"pre":{"state":5,"offset":128}}
}}
```

`inputs.filled` 显示常量与位宽来源。这里 128 是原始位模式，按 8 位有符号数解释为 −128。示例只检查这一组取值。提交完整报告时，把主断言放入 `assertion.property_text` 并填写触发行和操作符，在 `draft` 中写实际结论及行号。若缺少时钟极性或属性超出支持范围，工具只会提示监视器采样间隔中可确定的冲突，不据此计算断言失败时刻。

- `module` 必须在当前索引中唯一，源码文件不超过 256 KiB。按索引校验文件身份和元数据。支持静态字面量范围、部分枚举及局部常量。宏、参数化布局和实例覆盖无法可靠展开，查看 `inputs.warnings`、`unresolved_layout` 与 `missing`。超大文件可直接提供定宽样本和确切元素名，如 `buf_data[2]`。沿间不复制变化的输入，也不从故障日志抄取健康值。
- `healthy.pre`、`healthy.next` 要包含真实使能。显式传入 `assume_enabled:true` 时，仅对缺失的简单禁用条件尝试未禁用假设。只读 `conditional_healthy`，原样本仍未知。每次最多尝试 12 组合成边界，覆盖部分负偏移、进位、独立握手和保持模式。对 `examples.status=candidate` 先看假设，再确认可达性并用健康设计复仿。无候选也不能证明断言正确。

```json
{"answer_review":{
  "draft":"位图 = (3 << 4) | 1 = 0x31。0x31[5:4]=3。",
  "fields":[{"value":"0x31","hi":5,"lo":4,"expected":3}]
}}
```

`bits` 按无符号数学值检验，位 0 为最低位，切片含两端。支持 256 位以内的移位、掩码和异或。超出安全整数范围时传字符串。最多 8 个显式字段。核对寄存器身份和读数仍需原始读事务与地址解码。

把 `anchor` 放在最早受影响的接纳行。对一行多接口的情况分别传 `channels`。查看 `followup.items`，优先处理遗漏的等待拍，按 `call.name` 和 `call.arguments` 调用并核对返回行号。最多展示 8 项，留意 `omitted` 和 `reduced`。同一时间记录过多时可能不提供调用。邻行的装载控制、较晚状态和软件访问只是待查线索。未观测到检查器时回到测试平台核对使能。改完后重新提交草稿。

<a id="submission-031"></a>

### 0.31.0 用健康反例检查主断言

先按[三行日志](#clock-review-030)附加测试记录。以下是两个虚构样例。把 JSON 传给 `transaction_chain`。样例值由调用者给出，日志只用于核对引用、时间和实际记录的字段。服务不会自动取得健康工程或模型的最终回复。

第一例假设允许一个未被选中的请求正常完成。下面的断言错误地要求所有忙请求都必须在选中集合内。

```json
{"answer_review":{
  "draft":"日志第 1 行触发，故障时在 ps=100 求值。",
  "assertion":{"line":1,"operator":"|->",
    "property_text":"fire && busy[i] |-> selected[i]"},
  "healthy":{"pre":{"fire":1,"busy":"4'b0010","i":1,"selected":"4'b0100"}}
}}
```

预期 `semantics.healthy=violated`。先确定此样例在设计中确实合法，再检查哪些状态应该保持。若规范要求非选中完成时计数不变，可测试 `fire && !selected[i] |=> $stable(count)`。此时补上 `period=10`，健康样例改为 `{"pre":{"fire":1,"selected":4,"i":1,"count":3},"next":{"count":3}}`，并把草稿求值时刻改成 110 ps。

第二例中的有符号负偏移与更宽的无符号数一起计算，结果会被零扩展。另有一句错误的数值结论。

```json
{"answer_review":{
  "draft":"0x12 ≥ 0x31。",
  "assertion":{"line":1,"operator":"|->",
    "property_text":"en |-> sum == {8'd0, n} + $signed(off[7:0])"},
  "healthy":{"pre":{"en":1,"n":"8'd12","off":"8'hfc","sum":"16'd8"}}
}}
```

检查 `submission.conflicts` 中的 `semantics` 和 `prose`。把加数改为 `{{8{off[7]}}, off[7:0]}`，再核对同一组值。表达式的健康样例可通过，错误的不等式仍需单独修改。

- `healthy` 提供相邻采样沿的 `pre`、可选的 `past` 和 `next`，沿间不得另有复位。每拍最多 32 个字段，按名称给出一致的位宽。算术使用带宽度的 SV 字面量，数组元素可写成 `mem[2]`。检查器按降序、从 0 编号的向量处理，最多 256 位。它不能自动推断真实声明。
- 只检查单一蕴含的二态子集，包括部分算术、位选、拼接、符号转换、`$past` 和 `$stable`。不完整输入、未知值、宏、复杂序列和异步时序请回到仿真器核对。禁用、空触发、未知和非空满足分别报告。一个满足样例无法证明没有误报。
- `draft` 最多 4096 字符。用 `L3`、`日志第 2–4 行` 或明确的日志行列引用原始记录。检查 `coverage.stages` 和 `coverage.unresolved`，只有工具参数里写了行号仍会提示正文缺口。较晚打印和附近读回只是线索。明确说明读侧何时可见、为何被阻塞、哪一沿接纳、后态变化及最终检查点。
- `prose` 针对明确的整数常式和带单位的断言求值时刻。把符号、位宽、时钟和原始表格一起复核。请主动提交最终版本，修改后重查。若返回 `reduced`，拆分证据再查。

<a id="clock-review-030"></a>

### 0.30.0 检查实际周期、异步复位和证据边界

把以下三行虚构记录保存为 `timing.log`，保留结尾换行，注册时附加 `--capture timing.log`。

```text
ps=100 BUS scope=top.port clock=aclk sample=pre cycle=30 fire=1 q=1
ps=101 STATE scope=top.port clock=aclk sample=post q=0
ps=110 BUS scope=top.port clock=aclk sample=pre cycle=31 fire=0 q=0
```

向 `transaction_chain` 提交以下参数。

```json
{"answer_review":{"assertion":{"line":1,"operator":"|=>","period":10,
  "property_text":"fire |=> q","field":"q","expected":1,"claimed_time":110}}}
```

第 1 行到第 3 行计数增加 1，实测间隔 10 ps。第 2 行是沿后打印。此时 `period_check.status=counter_supported`，`conditional_failure_time=110`。这是假设前件成立、检查未被禁用时的预期失败点。实际报错还需检查仿真器记录。把周期改成 20，出现 `conflict`，不再给出失败时刻。在第 2、3 行之间插入 `ps=105 nrst=0` 也会停止推导。

- `cycle` 必须是同一作用域、时钟和边沿的自由运行计数器。未填周期时须有可唯一对应的目标计数。只有稀疏事件时，`compatible` 仅表示记录与所填周期相容，`unverified` 表示区间内缺少其他可核对的沿。二者都需要查看仿真参数或波形。不能用相邻打印的差值代替周期。
- 可选 `property_text` 在 0.30.0 只核对单一 `|->` 或 `|=>` 运算符。提交不带注释、宏或字符串的表达式，另行核对时钟、极性、`disable iff`、使能、`##N` 和后件。工具不执行 SVA。
- 对 `rst_n`、`nrst`、`rst_async_n`、`reset_sync_n`、`rst_b`、`por_n` 等低有效字段，激活或不确定位会阻断相关样本的关联。无作用域的复位应保守处理。自定义复位或门控规则仍需明确映射或增加监视器观测。未观察到复位不能证明它没有发生。
- 尾行中断且无法读出时间时，前一时间组可能仍未结束。查看 `confidence.unterminated.possible_time`、`window.warnings`、`unverified_lines` 和 `provisional`。日志过大、缺行或混用单位时，导出保留上下文的连续小窗，按新文件行号重试。单次 `answer_review` 仍限最后 512 条记录，`self_check` 在小日志上的补充核对会围绕引用行取连续记录。
- JSONL 时间允许有限范围的十进制科学计数法。ID、数据、槽号和门控仍按无符号整数处理，`1.0` 不能自动当成位值 1。
- FSDB 用 `--fsdb-total-timeout` 控制一次 `wave_read` 的总预算，详见 [FSDB](FSDB.md)。指定时钟时 `clock_period` 只统计本次返回的完整采样区间，单位与 `time_unit` 一致。

<a id="answer-review-029"></a>

### 0.29.0 从异常行回查 FIFO，核对通道、表格和断言时刻

第 3 行读走的数据来自哪一笔写入？第 5 行能同时算 B 和 AW 握手吗？把下面七行虚构记录保存为带末尾换行的 `events.log`，用 `--capture events.log` 附加，不配置映射。物理行号从 1 起算。

```text
ps=1 WRITE scope=node.rx domain=s sample=pre wp=0 valid=1 ready=1 data=33
ps=2 READ scope=node.rx domain=d sample=pre rp=0 valid=1 ready=0 data=33
ps=3 READ scope=node.rx domain=d sample=pre rp=0 valid=1 ready=1 data=33
ps=3 STATE scope=node domain=d sample=post done=1
ps=4 BUS scope=node clock=d sample=pre bvalid=1 bready=1 awvalid=1 awready=0 addr=0x100009
ps=6 WRITE scope=node.rx domain=s sample=pre wp=1 valid=1 ready=1 data=5
ps=7 READ scope=node.rx domain=d sample=pre rp=1 valid=1 ready=1 data=5
```

向 `transaction_chain` 单独提交以下 MCP 参数。本例故意漏引前两行，写错地址，还声称两条通道都已握手，且断言后件在 4 ps 检查。

```json
{"answer_review":{
  "anchor":3,
  "lines":[3,4],
  "channels":[{"line":5,"channel":"b"},{"line":5,"channel":"aw"}],
  "draft":"|日志行|时刻(ps)|addr|\n|---|---|---|\n|5|4|0x10009|",
  "assertion":{"line":5,"operator":"|=>","period":3,"claimed_time":4}
}}
```

本例返回 `status=contradicted`。按以下顺序读结果。

1. **回查指定事务。** `anchor` 选异常消费沿或沿后状态的物理行。`reverse` 给出第 1 行候选写入、第 2 行等待、第 3 行消费和第 4 行沿后状态，`missing_lines=[1,2]`。`chain` 可能指向窗口里更新的第 6、7 行。检查 `basis` 和 `gaps`，结合 RTL 核实槽位复用、同步和沿后使能。相同数据或相同时刻无法确认归属。
2. **分通道确认。** `consumption.edges` 中 B 的 `valid=ready=1`，AW 的 `ready=0`。按 `channel` 查看各项。裸 `valid/ready` 用 `default`，`term_valid/term_ready` 用 `term`。`channels` 最多 16 项，同一行同一通道去重，与 `consume_lines` 合计最多 32 项。
3. **核对原表。** `table.matched=1` 表示时刻匹配。`table.issues` 指向草稿第 3 行、日志第 5 行，实际地址为 `0x100009`。建议每行写一个物理行号、明确时间单位、原始字段名及无符号值。期望与实测分列。`resolved_rows` 统计引用齐全的表格行。多行引用须全部可查，阶段或数值有歧义时查看 `unchecked`。表格里的行号不会自动加入 `lines`。
4. **推算断言检查沿。** 假设第 5 行是单时钟前件的最后一个采样沿，周期已确认为 3 ps。`|=>` 多等一拍，`assertion.evaluation_time` 为 7 ps，`claimed_time_matches=false`。未检查后件字段，`comparison=unknown`。要判断是否真的失败，还需核实前件、时钟连续性、复位、禁用条件和实际报错。

`assertion` 必填 `line`、`operator`。`|->` 从同拍开始，`|=>` 从下一拍开始。额外的固定 `##N` 填 `delay`（0 至 1024）。若 `line` 对应非阻塞赋值安排使能更新的那一拍，且下一拍才采到新使能，填 `enable_after=1`。跨拍时提供正数 `period`，不从相邻日志推测周期。`period` 和 `claimed_time` 沿用日志单位，整数直接写，小数用十进制字符串，不带单位。可成对提供 `field`、`expected` 核对同实例同一时钟的沿前值。`conditional_failure_time` 仅表示在上述条件成立时采样值不符。

若没有提供周期，工具可尝试按同一作用域和时钟下显式记录的 `cycle` 计数查找目标采样沿。请先核实该计数每拍递增。计数不可信或记录不足时，只使用相对拍数，不能用相邻两条日志的时间差代替周期。

可按需组合这些字段与[原有参数](#answer-review)。复核最多覆盖日志末尾 512 条记录。检查 `window.limited` 和 `unverified_lines`。若 `reduced` 列出某项，拆小请求再看明细。更正后把实际交稿的表格再查一次。`review_required` 仍需人工复核。

<a id="answer-review"></a>

### 0.28.0 作答前复核数字、消费沿和引用

用 `--capture` 附加文本日志或 JSONL 后，在交稿前向 `transaction_chain` 单独传 `answer_review`。下表是 0.28.0 的四个基础字段，0.29.0 也可单独传 `anchor`、`channels` 或 `assertion`。至少填一项，省略未用字段。物理行号从 1 开始，可用 `trace_events` 查找。每个行号列表内不得重复。工具合并各结构化参数中的行号核对引用。

| 字段 | 提交内容 |
| --- | --- |
| `draft` | 最多 4,096 字符的非空中英文草稿。用独立句子表达位号、进制等价或时间换算。最低位是 bit 0。 |
| `lines` | 答案实际引用的物理日志行号，最多 32 个。用来查漏引的跨域样本和错误报告。 |
| `consume_lines` | 答案声称发生消费的物理行号，最多 32 个。核对当时的握手信号。 |
| `values` | 最多 8 项 `{line,field,value}`，对照指定行的无符号采样值，最多 256 位。十六进制、二进制和超过 2⁵³−1 的整数用字符串。 |

附加[下节的三行虚构日志](#sampled-cdc)，不配置事件或事务映射。下面的 MCP 参数故意漏引第 1、3 行，还把第 2 行列为消费沿。

```json
{"answer_review":{
  "draft":"0x1c 置 bit5。7 ns = 700 ps。",
  "lines":[2],
  "consume_lines":[2],
  "values":[{"line":2,"field":"rdata","value":"0x18"}]
}}
```

本例返回 `status=contradicted`。先按 `numbers.issues` 的草稿行列定位两处错误。`0x1c` 置位的是 bit 2、3、4，7 ns 等于 7,000 ps。再核对日志。

- `values[0].numeric_diff` 显示第 2 行的 `rdata=28` 等于 `0x1c`，和提交的 `0x18` 相差 bit 2。
- `consumption.edges` 显示第 2 行 `ready=0`，数据可见，握手尚未发生。
- `chain.groups` 提醒补查第 1 行写入和第 3 行消费。第 3 行的 9 ns 才满足 `valid=ready=1`。

用修正后的说法再查一次。

```json
{"answer_review":{
  "draft":"0x1c 的 bit 3 置位。7 ns = 7000 ps。",
  "lines":[1,2,3],
  "consume_lines":[3],
  "values":[{"line":3,"field":"rdata","value":"0x1c"}]
}}
```

修正后仍返回 `status=review_required` 和 `partial=true`。`numbers.unchecked` 统计未核对的含数字语句，例如有条件或否定的表述。核对范围最多覆盖日志末尾 512 条记录。查看 `window.limited` 和 `unverified_lines`，另查窗口外的记录和时间不可靠的样本。行号齐全、握手成立也不能证明读写属于同一事务。

只有未配置 `--event-map` 和 `--chain-map` 的普通文本日志才自动提取跨时钟域样本和报错。窗口内的错误或致命报告需另查是否相关、仿真是否终止。此类小日志的 `self_check` 在有相关证据且返回空间足够时，也会附带 `review_evidence`。

EdgeWeave 无法截获 API 的最终输出。模型需主动提交草稿，再对照原始日志和 RTL 审阅结果。修改了位号、引用或消费沿后，重新核对相应内容。

<a id="sampled-cdc"></a>

### 0.27.0 区分数据出现、实际消费与测试失败

**先看原始现象。** 例如 `debug_start(symptom="接口没有总线报错，寄存器读回全零")`。保留触发条件、期望值和实际值，推测的信号名另放在 `terms`。寄存器读零要对照写使能与读选择，跨页后地址回绕要查高位进位，归还后额度未恢复要查释放与计数更新。

**找可能先失败的检查。** 未指定 `module` 时，`debug_start` 可从已读取的文件前缀中返回至多三处 `final_checks.sites`。用 `file` 可限定文件。对照 `line` 和可选的 `condition_line`，用 `snippet` 核实 `$fatal`、`$error`、`$stop` 或 UVM 报错的使能条件。先查实际握手时会触发的比较，再判断后续数据检查是否执行。排序、源码行序和同名文件行号都不能证明仿真停在哪一行。

**核对运行记录。** `capture_review` 只针对未配置 `--event-map` 和 `--chain-map` 的普通文本日志。用无筛选的 `trace_events(tail=true)` 查询，不传 `terms`、`start`、`end` 或 `from_line`。日志不超过 256 KiB 时，不传 `file`、`module` 的 `debug_start` 和只传 `review=true` 的 `transaction_chain` 也可附带摘要。查看 `first_report_in_window`、`fatal_in_window` 和可能的 `provisional`。窗口里的首条报告不一定是全程首错，出现 FATAL 也需核对是否真正终止。返回空间不足时可省略摘要。

以下是虚构的三行日志，末行也有换行。作为 `--capture` 附加后调用 `trace_events(tail=true)`。

```text
ns=4 scope=io.q edge=sys phase=pre valid=1 ready=1 wp=2 wdata=0x1c
ns=7 scope=io.q edge=per phase=pre valid=1 ready=0 rp=2 rdata=28
ns=9 scope=io.q edge=per phase=pre valid=1 ready=1 rp=2 rdata=28
```

`capture_review.sampled_cdc` 中 `write` 是 4 ns。7 ns 已看到数据，但 `ready=0`，列在 `not_consumed`。9 ns 才是 `consume`。这里 `basis` 为 `wp=rp`，还要结合 RTL 排除同槽复用。摘要只看本次扫描末尾至多 512 行，要求同一实例、不同具名时钟、沿前采样，并核对事务标签、槽号或同步指针变化。仅有相同数据无法确认身份。若为 `partial`，按 `gaps` 补证，不能把 `read_candidate` 当成消费。只扫描到文件尾部时至多给出部分线索，时间单位混用时不生成该路径。

**核对数值。** 对无事件标签、没有 `event=` 列且列名唯一的纯键值文本行，在 `transaction_chain` 的 `self_check` 步骤中使用 `event="@fields"`。带标签的行和 JSONL 必须使用实际事件名。以下调用故意把第 3 行读值写错，只演示单行反例。

```json
{"self_check":[{"line":3,"time":"9","event":"@fields","role":"consume","fields":{"rdata":"0x18","valid":1,"ready":1}}]}
```

`issues[].numeric_diff` 给出期望 `0x18` 和实际 `28`（`0x1c`），`xor_hex` 为 `0x4`，`observed_only_bits` 为 `[2]`。最低位编号为 0。仅比较已知的无符号数，最多 256 位，支持十进制、`0x` 和 `0b`。大量差异位只列首尾样本，完整差异看异或值。数据、地址、槽号、ID 或流编号的 `claims` 遇到矛盾时也可在 `proof.claims` 对应项查看差异。字段缺失不能推出相等。[完整路径的提交方法](#transaction-checks)

### 0.26.0 从中文故障描述到可信证据

- **诊断入口。** 把触发、症状与已知正常结果写成独立分句，例如 `debug_start(symptom="地址正确，但成功字节数偏小")`。工具减少短正常分句在主题与动作排序中的权重，同时保留原始报错、字面量和明确指定的 `terms`。否定、期望和多次状态变化仍需回看原句。先核对实际写入、使能与其他写入行。排序不能证明因果。
- **大文件检索。** 已知文件时指定索引内相对路径，`debug_start` 会优先在该文件定位同名候选。`find(name="*retire*")` 用 SQLite 处理单个字面片段。固定前缀可缩小候选范围，复杂模式仍可能扫描大量记录。`rhs_update` 可以在三条线索预算内补充同角色的其他操作数。端口与驱动仍为有界抽样。索引刷新或提升细节后重新开始跨文件分页。
- **读完和可信分开看。** `scan.complete=true` 表示已完成扫描。对缺少换行的非空文本末记录，查看 `confidence.unterminated`、`rows[].unterminated` 及事务结果的 `scan.confidence`。位置含行号或字节偏移。保留可解析的候选计数，依赖该末记录的结论仍需补证。`trace_events.partial` 继续描述扫描缺口，不能单独判定末记录可信。单行断言把可疑触发列为未知。完整 JSON 对象有闭合界符，最后一条不要求换行。检测不到所有截断方式，优先核对仿真结束标记。
- **事务断言。** `transaction_chain(check=true)` 的 `violations` 保留记录总数，`provisional_violations` 为其中依赖可疑末沿的数量。只有待确认的反例时不能判为已证实违规。完整前缀里已有违规时仍为 `violated`。`timeline[].provisional`、`transaction_evidence.confidence` 和 `claims` 的 `unknown` 都应随结论一并检查。
- **时间和重置。** 若 `weak_time_fields` 列出裸 `s`、`t` 或 `ts`，先确认该字段确实是时间。尽量使用显式标记，如 `ns=42`。同刻 RESET 覆盖的事务按类别记为 `reset_suppressed_*`，输入通道计数不等于实际生效次数。升级后，旧版事务快照会失效，首次查询重新扫描。格式 7 源码索引可以沿用。

### 0.25.0 可选的 FSDB 直读

升级时重新编译助手。先用 `wave_plan` 定位赋值。若有 `sampling`，核对该时钟、复位和其他写分支。选定 `clock` 时可用 `accept` 传入实际握手条件。以沿前值和事务索引确认消费，检查 `recovery` 是否替换了未展开的数组基名、是否遗漏信号。在 `wave_scopes` 上用 `scope` 查精确实例下的数组元素，用 `prefix` 查实例候选，两者不能同时用。

可沿用格式 7 的数据库。`serve`、`query` 和 `register_claude.py` 增加 `--fsdb` 与 `--fsdb-reader`，一起使用时额外开放 `wave_info`、`wave_scopes`、`wave_plan`、`wave_read`。单挂 FSDB 时托管模式共 21 个工具，只读模式共 15 个。可与 `--capture` 日志或 VCD 并用。通过源码计划确定候选后，读取器才会请求局部波形值。程序不会自动把 FSDB 转为 VCD。参见[工程部署、提示词与查询示例](FSDB.md)。

## Linux 快速开始

从 0.7.0 或 0.8.0 升级时保留原数据库，确认客户端指向新代码后重启服务。以下版本化的文件名用于新建示例库，复用时保留旧路径。

从 0.6.0 迁移时，格式 7 的库仍可查询。完整刷新一次可记录覆盖范围和未解析实例。已复用的旧文件缺少新增参数和过程事实，模块卡片会明确标注。需要全部新事实时换路径按所需档位建库，手动模式也可使用 `--rebuild`。

需要 Python 3.8+，带 sqlite3 模块和 SQLite 3.8.2+，以及内网已配置的 Claude Code CLI。无 pip 依赖。把整个包解压到长期保留的可信工具目录。数据库放**节点本地可写盘**，请给每个项目和编译配置单独选新路径。

**从 0.5.1 或更早版本升级时，请更换 `--db` 路径。** 0.6.0 起使用格式 7，旧库里可能有常量产生的假连线和虚接口产生的重复定义。托管模式和手动模式都会拒绝旧格式，`--rebuild` 也不能跨格式升级。保留旧库可用于回退。已有同名服务时，给下面的注册命令加 `--name rtl-lens-v09`，重连后指定新服务执行 `index_refresh`。旧库的升档选择不会自动迁移，必要时用 `--detail` 或 `index_focus` 补回。

### 1. 自检

在有 `lens.py` 的目录执行。自检用临时数据库，运行随包的虚构设计，通过真实 stdio 检查工具、跨模块信号、UVM 和脚本来源。不会注册服务。先看到 `PASS`，再检查完整回归的 `OK` 和退出码 0。部分故意构造的非法输入会打印 warning。省略 `--all` 仅运行快速自检。

```bash
umask 077
TOOL="$PWD"
python3 -I -B "$TOOL/selftest.py" --all
```

### 2. 在真实工程根目录注册一次

替换以下示例路径。`-f` 指向真实仿真文件清单，`--source` 补充验证环境，`--scripts` 补充脚本目录。没有对应目录就删掉那个参数。默认清单内路径相对工程根目录解析，若相对各清单所在目录则增加 `--paths list`。可在注册命令末尾加 `--dry-run` 只看即将使用的配置。

```bash
cd /path/to/soc
DB="/local_scratch/$USER/rtl-lens/soc-v09.db"
python3 -I -B "$TOOL/register_claude.py" --profile lean --db "$DB" \
  -f sim/soc.f --source uvm --scripts generators
claude mcp get rtl-lens
claude
```

在 Claude Code 中输入 `/mcp` 查看连接状态。注册脚本使用 [Claude Code 的本地 stdio 接口](https://code.claude.com/docs/en/mcp)，只为当前用户的当前项目添加服务。默认服务名为 `rtl-lens`。不会更改工程的配置文件，不会运行 Ruby、Perl 或仿真脚本。首次调用写缓存的工具时，是否需要确认取决于 Claude Code 的策略。

没有清单时，可改用 `--source rtl --source tb --scripts tools`。省略 `-f` 和 `--source` 会遍历整个工程根目录，**仅传 --scripts 也会遍历根目录**。范围较大的工程建议先限定一个 IP。可先用 `python3 -I -B "$TOOL/inventory.py" --root "$PWD" --top 10` 查看文件数量和最大文件，只读元数据。

### 3. 直接发给 Claude

> 用 rtl-lens 分析这个工程。先查看索引状态和范围，空库就建轻量索引，已有库就检查变更。任务运行时每次等待 5 秒查看进度。先列出疑似顶层和主要数据通路，注明源码证据。只深入必要文件，不要运行工程脚本。如果索引不全，说明缺什么。

> 追踪 soc_top 的 ready 信号。先找定义和源码位置，再沿具名端口追到驱动和控制条件。根据工具给出的 focus_candidates 逐个补全必要文件，再重试。说明在哪个时钟边沿停止，每一步附文件和行号。

> 从 my_test 进入 UVM，查 factory 创建、config_db、monitor 到 scoreboard 的连接。再从一个自动生成的模块反查 filelist、Ruby 写入点和 Perl 读取点。把静态候选和本次仿真才能确认的事实分开。

把上述模块和信号名换成实际名称。也可在随包的 `example` 目录使用 `-f design.f --scripts scripts` 注册临时样例，询问 `stream_top.in_ready`、`stream_env` 和 `byte_stage`。

## 从故障现象进入源码

[排查示例与判据](DEBUGGING.md)中给出了从“反压后少一拍”到检查使能条件的过程。

- `debug_start` 只要求 `symptom`，可用中英文，最多 4096 字符。可以粘贴 UVM_ERROR、UVM_FATAL 或断言日志片段。日志里出现的路径只用于在索引里匹配同名文件。遇到重名请核对实际构建目录。用户不必先给出准确的信号名。
- Claude 可以自行从协议、报错或代码中提取项目用语，传入 `terms`，如 `"grant token fifo"`。也可以用 `module` 指定模块名，或用 `file` 指定已索引 HDL 的准确相对路径，`limit` 取 1 到 12，默认 8。工具本身只读源码和索引。返回的 `signals` 是带理由的候选，`evidence` 给出验证环境或报错位置，`checks` 是待验证的排查建议。
- 为避免每次都全库扫描，默认考察最多 4096 个声明，补充精确名称查找，再选最多 24 个模块或接口。`units` 的预览只分析每个声明开头最多 8 KiB、1400 个词法单元。读取源码的总预算约 4 MiB，含从稀疏偏移定位所需的数据。`map` 和 `full` 只读取有限的索引样本。大量同名实例、文件中部的信号或非典型命名可能漏掉。查看 `coverage`，按文件和实际词汇缩小范围后重试。
- 先看 `excerpts`，需要更多上下文再用 `snippet`。根据 `focus_candidates` 给相关文件补齐 `full`，再执行 `signal` 或 `uvm`。只读模式不会提供建库工具。返回空列表仅表示本次采样没有找到线索。需要更多证据时，优先提供首次失败时刻、期望与实际结果、最小复现条件或一小段日志。

## 核对大型模块中的写入点

直接描述异常即可。带上实际观察到的操作、通道和条件，避免用推测的信号名替代观察。

> 收到两条新消息时，队列 3 的占用量偶尔不增加。尤其容易在软件清空和新消息同时到达时发生。先找占用量的每种写入条件，解释同拍冲突时哪次更新生效。

1. 调用 `debug_start(symptom=原始现象)`。候选中的 `reason` 解释命中的名字、表达式或控制条件。先辨别目标是装载、递增、递减、清除还是数据选择。编译条件、过程内语句顺序和时钟仍需核对。
2. 同一信号只推荐一条主行。若还有 `other_write_lines`，把它与主行放在同一次 `snippet` 里。假设返回 `file="rtl/queue.sv"`、`line=122`、`other_write_lines=[113,118]`，就用 `snippet(file="rtl/queue.sv",line=122,windows=[{"line":113},{"line":118}],context=4)`。检查每次写入的条件和优先级。该示例的路径与行号仅演示参数。
3. 查级间连接时，`other_binding_lines` 提示相同实际网络出现在其他实例。核对 `signal` 的实际端口方向。两种行号列表各最多 5 个，遇到不唯一的定义会省略。没有列出其他行也可能是采样不完整。
4. 找到项目中的准确名称后，可指定 `terms="rxPendingQ"` 和 `module` 或 `file` 缩小范围。`terms` 支持多个用空格分隔的词，前 16 个简单标识符会保留大小写用于精确补查。明确的单个十进制编号如 `lane 3`、`queue 7` 也能帮助区分同类名字。编号匹配只影响排序。不会据此展开数组或 generate。
5. `coverage.driver_rows_sampled` 统计各次索引采样取到的赋值记录。`driver_scopes_sliced` 是两端抽样仍可能遗漏中间赋值的作用域次数，补查后仍保守计数。`scopes_from_names` 表示从索引信号名称发现的候选作用域数，`unit_previews` 统计轻量预览。这些字段按执行过的路径返回。

当声明较多时，查询先用少量精确名和前缀查找补充模块候选，再从已有的名称索引双向取有限窗口。它可跳过大量连续编号的名字，不对所有表达式做全文扫描。字母范围内部、编号密集区和同一名称下的大量写入仍可能被跳过。`units` 可以对读到的模块开头应用相同的局部排序，但大部分内部赋值需要 `full`。先用 `focus_candidates` 选择文件，在托管模式中调用 `index_focus`，等待完成后再用原现象复查。

## 从首个异常收敛到一个可验证的解释

可以直接把下面这段请求发给 Claude。请用实际观测替换示例中的数字。

> 总写入字节数正确，非对齐传输中从偏移 19 开始有三个字节变零。先用 rtl-lens 查可能的更新点。用首个错误位置检验最可信的解释，指出什么观测能推翻它。若证据不足，请给出已确认的最早分歧点和还需观察的信号。

### 先切片再右移

例如，拼接后缓冲有 12 个有效字节，本拍取走 9 个，下一拍应保留 3 个。假设字节从低位开始排列，看到以下代码时，检查右移前的切片。

```systemverilog
logic [111:0] reservoir;
wire [111:0] remaining = reservoir[71:0] >> (consumed * 8);
```

`snippet` 可能返回 `width_hint`，其中 `line` 指向切片，`slice_bits=72`、`slice_bytes=9`，`shift_bits_per_unit=8`。在这个例子中，右移前只留下低 9 字节，后面的 3 个有效字节已经丢失。把目标寄存器加宽也无法恢复它们。若实际有效数据从未超过 9 字节，或高位保存在另一条通路上，单看这行无法判错。

这个检查只用已返回的完整 HDL 行，优先识别简单直接赋值。切片和移位也可以隔一条中间连线。此时 `line` 指向切片，`via` 是中间线，`shift_line` 指向右移，`target` 是最终输出。中间线须有简单的 `wire` 初始化或 `assign` 赋值，后续 `assign` 对它右移。两条语句须在连续可见的同一区域，遇到可见多次写入、寄存器传递、控制流或缺行时放弃这类关联。不会为了补全声明在大文件中另行搜索。位宽可为未求值的符号范围，字节缩放只反映移位量的写法。`declarations` 和 `related` 列出可见的声明和邻近表达式。跨模块重名、窗口外的注释、宏、参数和实际运行分支仍需核对。多窗口合计至多提示一处，间隔与截断行不能拼成连续语句。可用 `snippet.windows` 补看声明、拼接和计数更新的位置。

### 何时给出判断

`serve` 与 `register_claude.py` 都接受 `--debug-budget N`，范围 0 到 10000。默认 20，设为 0 关闭。一次有正常结果的 `debug_start` 会从零开始计数，之后每次成功返回正常查询结果计一次。无效参数、索引状态、后台任务状态都不计。达到 40%、70%、90% 时，若结果还有空间，会附加 `debug_checkpoint`。默认对应第 8、14、18 次。小预算可能合并提示，以最靠后的阶段为准。

- 先用最早出现差异的位置检验一个候选，再找能区分另一种解释的观测。
- 给出带文件行号的暂定结论，进一步查询应能改变这个结论。
- 给出首选、验证方法和不确定之处。此后继续查询仍然可用。

计数只属于当前 stdio 连接，不保存源码或问题文本。连接内的多个任务会共享计数。再次 `debug_start` 会重新计数，索引更新操作、过期证据或重新初始化会清除进度。30 分钟后自然失效。它不读取模型额度、剩余时间或 token，也不限制查询。单次 `lens.py query` 没有跨请求进度。

### 修正参数后再查

`search_file` 的 `file` 须为完整的索引相对路径。搜索目录时省略 `file`，改用 `contains="rtl/"`。这是路径任意位置的子串匹配，可能包含其他同名目录。单文件与目录过滤不能同时生效。`search_file` 的 `context` 最大为 6，单点 `snippet` 最大为 512，使用 `windows` 时最大为 24。

部分 MCP 错误在 `content[0].text` 保留可读说明，并在 `content[1].text` 提供一段 JSON。确认范围符合原意后，可以把其中的 `retry` 交给 `tools/call`。例如单文件摘录传了额外行号却用了 `context=30`，建议将其改为 24。服务端不会自动执行重试，其他错误也可能没有建议。

## 用几个检查点验证假设

### 把现象与采样时刻分开

先把原始现象传给 `symptom`，把推测的术语放进 `terms`。例如某次写回的值不对，先看哪个检查点比较了它，再查值在哪里保存、什么时候读出。按同一事务的 ID 对齐请求和响应。分别记录入队、仲裁选中、握手接受、状态写入及检查器采样的时刻。无法从静态源码判断先后时，请求覆盖这些时刻的最小波形窗口。

- `evidence` 中的 `test_task` 指向可能复现场景的任务。`checker_lines` 最多抽取首、中、末三个断言或报错位置。核对实际 test、配置和调用路径。`categories` 出现 `uvm_connection` 时，优先看 `evidence` 里的 `connect` 静态连接候选。
- 任务与数字共用下节的文件前缀预算。每个文件至多考虑 256 个简单的 task 声明或结束标记。任务名、辨识度高的常量以及邻近成组的小整数影响排序。注释和字符串会被屏蔽。文件中部、作用域限定的任务或宏展开可能漏掉。指定 `module` 时跳过文件级采样。
- 在唯一的 `full` 定义下，前三个信号中的事件控制赋值可补充最多三个局部右值写入点 `rhs_update`。从 `used_at` 回到使用处。简单三目表达式会标记数据分支与选择条件。复核数组下标、使能条件和有效周期。同名引用可能有多个写入者。
- 对明确的字节地址，可调用 `debug_start(symptom="跨页后尾部数据错误", address="0x2ffd", length_bytes=4, beat_bytes=32)`。`address_check` 显示起点在拍内偏移 29 字节，距下一页 3 字节。长度 4 的末字节在 `0x3000`，长度 3 的末字节在 `0x2fff`。地址传无符号 64 位十进制或 0x 字符串。可选正整数长度和 1 到 128 之间的 2 的幂拍宽都以字节计。只写在描述里的数字不会触发区间核算。拆分、窄传输、字节使能和实际拍序需要独立证据。

### 从一个端点追到另一个端点

下面的例子使用随包工程和手动 `full` 索引。命令行和 MCP 使用同一组参数。

```bash
DB="$HOME/rtl-lens-example-v09.db"
python3 -I -B lens.py index --db "$DB" --root example -f design.f --scripts scripts
python3 -I -B lens.py query --db "$DB" signal module=stream_top signal=in_ready to_signal=out_ready depth=8 limit=40 --json
python3 -I -B lens.py query --db "$DB" signal module=stream_top signal=out_ready to_signal=in_ready readers=true depth=8 limit=40 --json
```

两次查询都应找到六步。默认追驱动，`readers=true` 沿读者方向。`to_signal` 指定目标基名，省略 `to_module` 时要求同一模块实例。填不同模块名时允许匹配任意连通实例。用 `wave_root`、`start_path` 和 `end_path` 确认相对层级。普通 `signal` 省略目标参数，仍按原规则返回上游或下游列表。

带目标时按广度优先找一条组合候选路径。`depth` 默认 3、最大 10，`limit` 默认 22、最大 40。它约束检查的候选数量，分支多时可能早于深度上限停止。检查 `status` 和 `stops`。

| 状态 | 下一步 |
|---|---|
| `found` | 按 `steps` 复查每一步的端口或表达式。其他分支仍可能受限。 |
| `interrupted` | 查看时钟或存储边界、查询预算和输出限制。遇寄存器时在其两侧分别追踪。 |
| `unknown` | 核对重名定义、复杂连接和 `needs_full`。只升级相关文件。 |
| `no_path` | 在已检查的静态连接中未找到路径。核对宏、生成条件、位选择和实际层级。 |

### 一次核对多处源码

- `search_file(text=["mid_ready","out_ready"], contains="rtl/", context=2)` 在托管模式下搜索多个文件。`context` 默认 0，最多 6。上下文取自同一读取块，`items[].context_gaps` 标明超出块边界、裁剪、重复或预算不足。分页时沿用搜索条件。
- `snippet(file="rtl/stream_top.sv", line=15, windows=[{"line":22},{"line":24}], context=2)` 合并同一文件的重叠区间。`windows` 接收 1 到 7 个额外位置，此时 `context` 最大 24。检查 `ranges`、`missing_lines`、`clipped_anchors`、`omitted_lines` 和 `truncated`。超出预算时优先保留目标行。正文中的分隔标题表示不连续的片段。

## 从数字线索检索源码

1. `debug_start` 会对输入中最多 6 个十六进制值（数值至少 256）及 5 个 3 到 10 位十进制数做补充检索。例如 `0x23a0` 可以匹配 `32'h0000_23A0`。它只匹配同进制的字面值，无法计算参数、基址加偏移或判断地址别名。`evidence` 中的 `kind=literal` 记录只是候选。出现指定 `module` 时不会做文件级数字扫描。
2. 数字线索最多从路径排序的前 4096 个 HDL 文件里选 48 个，按路径词汇相关性优先，每个最多读开头 192 KiB，总计最多 2 MiB，计入整个排查的源码预算。`coverage.literal_prefixes` 给出成功检查的前缀数。该阶段对 `full` 和 `map` 也会读取源码。`coverage.bytes_read` 包含预留给过期文件的字节。
3. 需要继续查找时，托管服务支持 `search_file({"text":"packet boundary","contains":"tb/"})`。省略 `file` 时可用 `contains` 限制相对路径，每页最多 128 份 HDL 文件、32 MiB。它做区分大小写的字面搜索，不会自动转换数字进制。保持 `text`、`contains` 和 `whole_word` 不变，把 `next_offset` 和 `next_line` 分别作为下一次的 `offset` 和 `line`，并回传上一页的 `search_id`，直到 `stop=eof`。该字段只用于跨文件模式，绑定索引代次和检索条件。旧库尚未刷新时没有此字段。省略它仍可翻页，但不能确认两页属于同一次索引。若收到重查提示，去掉 `search_id`、`offset` 和 `line` 后从头查询。`skipped` 记录无法读取的文件位置，建议刷新索引后复核。搜索时索引如有变化，应从首页重新开始。
4. 找到测试激励后，请 Claude 先确认实际选择的运行模式，再比较有效数据、接受条件与更新条件。遇到非对齐或跨页传输，先核对首拍、末拍和分段处的有效字节，对未经观察的拍序标注假设。

`find` 的 `name="*"` 等同于省略 `name`，仍会按 `kind`、`scope` 等筛选。`search_file` 接受 1 到 512 的 `limit`，超过 40 时标出 `page_limit=40`，实际单页仍受返回字节数限制。要获取下一页，请看上面的游标规则。

定位到共享状态或控制信号后，用 `signal` 加 `readers=true, depth=1` 检查它的直接使用者。比较相同输入在状态输出、计数和其他独立接口产生的结果，尤其关注事件同时发生时的优先级。先用 `snippet` 的 `context=25` 查一段局部代码，条件或分支不完整时再扩大范围。

## 大文件如何控制开销

- 首次 `index_refresh` 扫描选中的所有文件。RTL 默认 `units`，按流读取源码，存模块位置和稀疏行偏移。首次仍需读取所有选中字节。`search_file` 可直接搜索原文，配合 `snippet` 看上下文。只查一个实例时通常用这两步就够了。
- 查层次时用 `index_focus` 把一个文件提升到 `map`，再用 `hierarchy grouped=true` 按类型汇总源码例化数。追信号时可以直接升 `full`，省去中间一次扫描。跨层时父子两边都要有连线信息。升档粒度为文件，即使目标模块只是该文件的一部分。单次只处理一个已索引文件，省去重新遍历工程。新增 include 需再调用一次 `index_refresh` 才会沿路径发现。
- `index_focus` 默认允许单个源文件最大 256 MiB。注册时可以用 `--focus-mib 512` 调整。上限仅适用于按需升档，不限制初始定位和已提升文件的后续刷新。`--max-mib` 会跳过所有超限输入，谨慎设置。建议先检查本地剩余空间和个人配额。一个约 59 MiB 的百万实例样例升到 full 后全库约 561 MiB，事务日志还需额外空间。内存硬限制由作业调度系统执行。
- UVM 自动识别只读头部最多 64 KiB，适用于不超过 1 MiB 的 .v 和不超过 8 MiB 的 .sv、.svh、.svi、.vh 文件。命中 class、uvm_、连接等特征时自动 full。纯接口或宏封装可能漏掉，先用 `project_files` 定位，再按文件补索引。注册时可以使用 `--no-uvm-auto` 关闭猜测，或用 `--detail uvm` 指定已选的验证目录。Ruby / Perl 始终只做静态扫描。
- 同一数据库一次只运行一个写任务。后台任务随 MCP 会话运行，进度中可看到文件、读取字节、已提交数、磁盘余量，Linux 有 /proc 时还有进程 RSS。写入期间等状态变为 `ready` 再查询。取消只作用于当前会话。刷新默认每 128 个成功处理的文件或累计约 256 MiB 新解析输入提交一次，以先到者为准。文件中途不会拆开提交。中断后重连，重新调用 `index_refresh` 复用已提交内容。按需提升是单文件事务，失败可重试。不要删除正在使用的 .rtl-lock 文件。
- `index_status check=true` 每页检查 256 个已知路径的大小和修改时间。返回结果也会抽查前 8 个不同证据文件。新文件需要刷新才能被发现，怀疑时间戳未变化时用 `index_refresh verify=true` 逐文件计算 SHA-256。刷新会保留现存文件之前的深度。已从输入范围删除的文件记录也会移除。更换工程、编译配置或筛选规则要用新库。
- MCP 本身不联网、不开端口。Claude Code 的模型位置与数据出口由内网配置决定。查询结果可能含路径和源码，数据库、日志和临时文件按源码同级保护。将工具和数据库置于可信的个人目录。建议 Bash 登录会话设 `umask 077`。共享盘源文件可读，SQLite 库优先放节点本地盘，确保不同会话指向同一份预期缓存。

## 托管工具速查

下面这 6 项只在服务启动带 `--root` 时出现。另有 11 项通用查询。写操作只影响本地索引及任务，工具参数无法替换工程根目录或数据库路径。

| 工具 | 参数示例 | 用途 |
|---|---|---|
| index_status | `{"check":true,"offset":0}` 或 `{"wait_seconds":5}` | 查看范围、进度、上次任务、变更页。按 freshness.next_offset 翻页。等待上限 8 秒 |
| index_refresh | `{}` | 建库、增量刷新、恢复。可选 verify。接到 accepted=false 时检查现有任务 |
| index_focus | `{"module":"soc_top","tier":"map"}` 或 `{"file":"rtl/stream_top.sv","tier":"full"}` | 二选一，重名定义按文件指定。已经达到所需深度时直接返回 |
| index_cancel | `{}` | 请求取消本会话任务。在可中断点生效 |
| project_files | `{"contains":"stream_if","tier":"units"}` | 查已收录相对路径、字节数、行数和深度，支持 offset、limit |
| search_file | `{"file":"rtl/top.v","text":"u_first","whole_word":true}` | 区分大小写的字面搜索，每行最多一处。每页最多扫描 32 MiB，若 next_line 非空则用 line 继续。空页也可能要继续。包含注释和未激活分支 |

## 可选的手动建库和只读模式

已经按上文注册托管模式的用户，无需执行本节的建库和二次注册。以下方式适合预先批量建库，精简配置提供 8 个基础查询，索引含脚本时再加 2 个。请为手动建库选用**另一条数据库路径**。手动 index 默认 full，处理超大工程务必显式使用 `--mode units`。

### 手动验证样例

在 Linux 解压后进入有 `lens.py` 的目录。把包解压到个人工具目录，数据库放本机可写磁盘。下列命令在同一个 Bash 终端执行。

```bash
umask 077
python3 -c 'import sqlite3,sys;print(sys.version,sqlite3.sqlite_version);assert sys.version_info >= (3,8)'
TOOL="$PWD/lens.py"
PY="$(command -v python3)"
CACHE="$(mktemp -d)"
DEMO="$CACHE/demo.db"
python3 -B -m unittest discover -s tests
"$PY" -B "$TOOL" index --root "$PWD/example" --db "$DEMO" -f design.f --scripts scripts
"$PY" -B "$TOOL" query --db "$DEMO" signal '{"module":"stream_top","signal":"in_ready","depth":7}'
"$PY" -B "$TOOL" query --db "$DEMO" uvm '{"kind":"connect","scope":"stream_env"}'
"$PY" -B "$TOOL" query --db "$DEMO" origin '{"module":"byte_stage"}'
```

测试应以 `OK` 结束。Linux 专项在 Windows 上会跳过。测试故意构造了删除文件、文件超限、越界路径和 shell 表达式，相关 warning 是预期行为。样例应有 5 个源文件。检查下面三项。

- 上游查询从顶层经 `u_first` 追到 `mid_ready`，再经过 `u_second` 到 `out_ready`。两个实例共用一个模块定义。
- `stream_env` 中的 `mon.ap` 指向 `sb.observed`。可按 `name="channel_id"` 同时找设置和读取的位置。
- `byte_stage` 的来源提示包括 Ruby 文件写入点、`design.f` 和 Perl 文件读取点。样例里 Ruby 写入前有提前返回，刻意说明静态命中并不能证明执行。样例 UVM 仅用于阅读，没有仿真环境。

### 手动建立真实项目索引

下面的路径、清单、文件名和模块名为占位示例。先选一个熟悉的 IP 验收。不同分支和配置分别建库，尽量使用真实仿真流程的清单。以下 Bash 示例使用前文的 PY 和 TOOL。

| 模式 | HDL 收录范围 | 推荐使用处 |
|---|---|---|
| units | 显式 module、interface、package、program 的名字、文件和行号，字面引用及 .svh/.vh 的声明 | 全工程的初始定位。UVM 类、端口和信号图需更高档位 |
| map | 增加端口、例化、部分 generate 信息 | 重点顶层或子系统，按类型汇总上百万处重复例化 |
| full | 增加端口绑定、驱动、条件、UVM 及连接分析 | 需要追踪的 RTL 文件和相关 UVM 目录 |

Ruby、Perl 脚本不受以上 HDL 模式限制，均按静态脚本处理。

<a id="svh"></a>
### SystemVerilog 头文件

0.21.0 可以继续用格式 7 的索引。重启服务后运行 `index_refresh`，预建库则按原选择再执行 `index`。第一次刷新会补扫缺少语义标记的 HDL，之后按文件增量复用。仅改清单宏值后也需刷新，未变 HDL 可复用。旧事务快照缺少新计数，首次日志查询需要重扫。大工程请为升级留出顺序读取时间。

例如清单里写 `+incdir+inc` 和 `rtl/top_pkg.sv`。包内写 `` `include "types.svh" ``，头文件可再引用同目录下的 `widths.vh`。先按引用文件所在目录、再按配置顺序查找，遇到循环引用时同一物理路径只索引一次。`units` 只自动跟随项目内的 `.svh` 和 `.vh` 字面路径，扩展名不区分大小写。只给出 `-I` 或 `+incdir+` 不会扫描整个目录。未引用的头文件可通过 `--source inc` 纳入。

| 想查的内容 | MCP 工具 | 参数 |
|---|---|---|
| 头文件的声明、行号和预览 | overview | `{"file":"inc/types.svh"}` |
| 引用该文件名的源码位置 | find | `{"kind":"include","contains":"types.svh"}` |
| 宏调用与定义候选 | find | `{"kind":"macro_ref","name":"BUS_W"}` |
| 清单中声明的宏和取值 | find | `{"kind":"config_define","name":"BUS_W"}` |
| 类型的引用位置与候选定义 | find | `{"kind":"type_ref","name":"pkt_t"}` |
| 参数化宏与多行定义 | find | `{"kind":"define","name":"BUS_W"}` |
| 结构体、联合体、枚举、数组及其他类型别名 | find | `{"kind":"typedef","name":"pkt_t"}` |
| 枚举成员的所属类型和显式表达式 | find | `{"kind":"enum_member","name":"WAIT_RSP"}` |
| 常量及参数 | find | `{"kind":"localparam","name":"DEPTH"}` 或 `{"kind":"parameter","name":"W"}` |
| 独立函数或任务的声明头 | find | `{"kind":"method","name":"pack_header"}` |

`overview` 按物理行分页，预览最多 120 个字符。长宏请按起止行用 `snippet` 查看。`find(kind="include")` 查的是源码拼写，多个目录可能有同名文件。独立头文件不假设调用方的包、类或模块作用域，文件内显式声明的包和类才提供相应作用域。解析不计算枚举隐含值、不执行预处理，不跟随宏拼接的文件名。宏体里面的声明不会当成已展开的源码。查 UVM 类、类方法、断言及连接时使用 `full`，托管模式会按上面的规则自动识别常见 UVM 头文件。

#### 从引用回到定义

假设 `use.svh` 写了 `typedef p::word_t port_t;`，两个包 `p` 和 `r` 都有同名类型。查 `find(kind="type_ref",name="word_t",file="use.svh")`，显式限定 `p::` 的引用只列作用域 `p` 的候选。若写的是 `word_t counter;`，两个候选都会保留。`resolution` 分为 `unresolved`、`candidate`、`ambiguous`，最多列 3 个候选，更多看 `more_candidates`。候选不保证实际编译时可见。检查 import、配置和编译次序。普通 SV 文件在 map/full 主要识别包内类型定义、显式限定名及 `_t` 命名。头文件三档都可查。

查 `macro_ref` 时，出现在另一个宏体内的调用会在 `target` 标出外层宏名。`config_define` 另外给出 filelist 里每条配置的位置和最多 500 字符的值预览。值为 0 仍表示宏已定义。`conditions` 给出所在分支的要求，`config_state` 分为 `enabled`、`disabled`、`unknown`。未配置的宏、include 后失去确定性的宏、条件内改写、复杂表达式或超过 32 项条件时保留未知。所有分支都可查询。检查 `conditions_truncated` 后再据此筛选。

```bash
ROOT=/absolute/path/to/repo
DB="/local_scratch/$USER/rtl-lens/chip-manual-v09.db"
mkdir -p "$(dirname "$DB")"
"$PY" -B "$(dirname "$TOOL")/inventory.py" --root "$ROOT" --disk "$(dirname "$DB")" --top 10
cd "$ROOT"
BASE=(--root "$ROOT" --db "$DB" --mode units --checkpoint 10 -f sim/soc.f -I common/include --scripts generators)
/usr/bin/time -v "$PY" -B "$TOOL" index "${BASE[@]}"
"$PY" -B "$TOOL" query --db "$DB" overview
"$PY" -B "$TOOL" query --db "$DB" find '{"kind":"module","name":"soc_top"}'

# 只升级顶层文件，查看不同子模块类型及源码例化计数。
"$PY" -B "$TOOL" index "${BASE[@]}" --structure generated/soc_top.v
"$PY" -B "$TOOL" query --db "$DB" hierarchy '{"module":"soc_top","depth":1,"grouped":true}'

# 需要跨层追线时，把沿途经过的父、子模块和验证源文件纳入 full。
"$PY" -B "$TOOL" index "${BASE[@]}" --detail generated/soc_top.v \
  --detail generated/controller.v --detail generated/bus_port.v --detail uvm
"$PY" -B "$TOOL" query --db "$DB" signal '{"module":"controller","signal":"ready","depth":4}'
```

inventory 只查文件元数据，默认不读源码、不写文件。--structure 和 --detail 都可重复，匹配相对根目录的文件、目录或带引号的通配符。它们只改变已选输入的深度，不会额外加入路径。每次重建都应带上还需要的全部参数，否则省略的文件会降回基础模式或移出索引。full 的优先级最高。对含数百万例化的单一模块，升级粒度仍是整个文件。

--checkpoint 10 每完成 10 个文件提交一次进度。中断后用同样的命令重跑，已提交的未变文件可复用，正在处理的文件需要从头再读。提交过进度但尚未完成的库会拒绝查询。没有指定时整次建库使用一个事务。不要让多个作业同时写同一 SQLite 文件。重要的在线查询库可以另外建新库，完成后再切换。

没有 GNU time 时去掉 `/usr/bin/time -v`。优先用节点本地 SSD 或集群作业的 scratch，避免大量 SQLite 随机写落到共享盘。数据库位置需要留出临时文件和事务日志空间。程序不设置作业内存硬上限。

**输入与更新**

- 注册、启动托管服务和建库都会检查显式输入。`-I` 应指向已有目录，`--scripts` 接受目录或单个 Ruby / Perl 脚本。`-f` 与 `--source` 也应存在于根目录内。参数写错会在写库前报错。清单内部无法解析的输入仍会出现在 `overview` 诊断中。
- 支持行末反斜杠续行，包括嵌套 `-f` 和分行的 `+incdir+` 列表。`-timescale 1ns/1ps`、`-o simv` 和 `-l compile.log` 等已知仿真选项会连同值一起跳过。未知开关仍有提示，缺失的 HDL 文件也会报告。普通无路径、无源码扩展名的未解析单词会被忽略。
- 默认按 `--root` 解析所有清单里的相对路径。如果基准是各个清单自身目录，加 `--paths list`。两种模式都对 `-f` 和 `-F` 使用同一个基准。混用基准时，优先导出由仿真构建流程解析过的绝对路径清单。原脚本和清单不会修改。
- 支持普通源码行、嵌套 `-f/-F`、`-v`、`-I`、`+incdir+`、常见环境变量。通过显式路径和发现的 include 补头文件。`-y`、复杂仿真选项和脚本语法不会按仿真器规则执行。检查 overview 的 issues 和建库警告。警告数不能代表整体解析覆盖率。
- 清单中的 `-D`、`+define+` 记录宏名、值预览、清单位置，保留重复项。源码扫描保留条件宏各分支，不展开宏、参数、generate 或 interface modport。重复定义、宏拼接、整段加密、被 include 到模块体内的片段都可能漏报或多报。含冲突的配置尽量分库。
- 只收录根目录内的文件。外部共享 IP 和越界符号链接会跳过，可将根设为允许访问的共同父目录，配合明确的文件清单收窄范围。脚本默认按扩展名识别 .rb/.rake/.erb、.pl/.pm/.t 等，另识别 Rakefile、Gemfile。无扩展名脚本可能漏掉。
- 没有清单时，可用 `--source rtl --source tb --scripts tools`。没有 `-f` 和 `--source` 会扫描根目录，`--exclude` 可重复指定跳过的目录名。大项目先避免全根扫描。`--scripts` 用于补充脚本。HDL 默认不再设 12 MiB 文件上限，超过 1 MiB 时按块扫描。脚本默认仍限制 12 MiB。手动指定 --max-mib 对全部输入生效。
- 重新执行**同一条** index 命令，会复用大小和纳秒修改时间相同的文件，删除不再属于当前输入的旧记录。担心时间戳没变时加 `--verify` 对比 SHA-256。同一格式的手动库可加 `--rebuild` 重新解析。不要多个写进程共用同一库。更新后重连 MCP，检查 `overview` 的构建时间和输入统计。
- 只读查库不主动跟踪编辑。snippet 会拒绝读取大小或修改时间已变的文件。移动工程或复制索引到另一台主机后，建议重新建库。

### 注册仅查询服务

如果只需预建库查询，请先完成手动建库。下面命令在实际项目目录执行，沿用上面的 `PY`、`TOOL`、`DB` 绝对路径。只需注册一次。

```bash
claude mcp add --scope local --transport stdio rtl-lens-ro -- "$PY" -I -B "$TOOL" serve --profile lean --db "$DB"
claude mcp get rtl-lens-ro
```

打开 Claude Code，输入 `/mcp` 检查连接。切换库可用另一个服务名，或在相同项目下用 `claude mcp remove --scope local rtl-lens-ro` 注销再重新添加。详见 [Claude Code MCP 文档](https://code.claude.com/docs/en/mcp)。服务使用标准输入输出，实施的是握手式协议，已测试 2025-11-25。内网客户端版本、接入策略、文件权限以实际机器为准。没有 MCP 接入权限时，仍可用 query 直接输出 JSON。

## 推荐给 Claude 的任务

> 用 rtl-lens 只读分析。先调用 overview 核查数据范围。以指定 top 为入口，只展开两层，按数据通路、控制、存储、跨时钟域列出模块职责。每个判断附带文件和行号。把已核对的代码、根据名字推断的职责、需要编译或波形确认的疑点分开。

> 从指定模块的 ready 信号向上追 4 层。列出每一级实例、端口连接、赋值表达式和 if/case 条件。用 snippet 复查原始位选择和时序块，再反查读者。若命中多个同名模块、参数化 generate 或宏分支，列出候选，不要擅自选定一个。

> 从具体 UVM test 的基类、build_phase 和工厂 create 入手。沿 sequence、sequencer、driver、monitor、scoreboard 追查。列出 connect_phase 的每一条 connect，用 config_set 和 config_get 配对，再核对 override 和虚接口。区分代码中存在的路径与这次仿真真正走过的路径。

> 从指定模块调用 origin。检查清单、Ruby 生成器、Perl 读取点和模板。继续查脚本定义与依赖。遇到字符串插值先核对构建日志，不要运行脚本，也不要直接改生成文件。

### stdio 兼容性

每行一个 UTF-8 JSON 消息，正文最多 1 MiB。无效请求或超限返回 `-32600`，无法解析的 JSON 返回 `-32700`。超长行会读到行尾，下一条请求可以继续。详见 [JSON-RPC 错误码](https://www.jsonrpc.org/specification#error_object)。初始化必须单独发送。仅当已经协商 [MCP 2025-03-26](https://modelcontextprotocol.io/specification/2025-03-26/basic) 时接受非空请求数组，通知不产生回复。[2025-06-18 起移除了批处理](https://modelcontextprotocol.io/specification/2025-06-18/changelog)。

## 跨周期追踪

遇到“第一次正常，连续传输才出错”这类问题，先区分三个时刻。源端何时把条目送入寄存器，队列指针何时推进，下游何时真正接收。反压期间，这三件事可能分属不同的周期。

不知道信号名时直接用 `debug_start`。它会在靠前的至多 4 个 `full` 模块里寻找条件相同、下标不同的位图更新。没有限定文件或模块时，还会尝试核对首个候选在同一父模块下有具名端口连线的一个相邻模块。`via_binding` 给出涉及的端口连线，需结合实例核对。被采样的模块可能与故障无关。

例如，组合逻辑从忙位图取反得到空闲位图，接收末拍时把当前队首的对应位置 1。时序逻辑却在同一条件下清除暂存编号对应的忙位。`cycle_hint` 会标出组合写入、时序写入、使能条件和能找到的捕获或推进操作。先问两个编号在该沿前是否相同，再问被提前放行的槽是否仍有未消费的数据。如果两者总相同，或另有仲裁禁止重用，单凭下标差异无法认定故障。

- `snippet.cycle_hint` 只引用返回窗口中的行。相关证据超出窗口时，单列为 `cycle_context`，按 `outside_excerpt` 中的行号补看源码。截断或过期时可能没有提示。`--debug-budget 0` 只关闭进度提醒，保留静态线索。
- 知道信号名后，调用 `cycle_trace(module="byte_stage", signal="full_q", depth=4, limit=12)`。使用基础标识符，模块需有唯一的 `full` 定义。`depth` 允许 1 至 8，按驱动路径计数，组合赋值也占深度。`limit` 允许 1 至 24。跨模块先用 `signal` 查连线，再从相关模块单独追踪。
- 在 [byte_stage](example/rtl/byte_stage.sv#L15-L25) 中，检查 `full_q <= in_valid` 的复位和 `in_ready` 条件。`NBA E0- -> E0+` 表示非阻塞赋值在当地采样沿读旧值，随后更新目标。上游的 `E-1` 表示需要核对前一个沿。遇到使能关闭，寄存器可能保持更久。`clock_change` 或 `unaligned` 表示无法继续对齐时钟。实际传输时刻仍要看复位、握手和停顿。
- 顺着 `steps` 核对右值、读下标、写下标与控制条件。`checks` 最多给出两项下标核对建议。先看 `status`、`stops` 和 `coverage.partial`。单次显式查询最多查 48 个名称，每个名称最多取 24 条写入，最多读 24 页源码，每页 128 行。大模块、反馈、复杂宏、generate 和不完整的过程块都可能缺少路径。`no_local_driver` 只表示没有找到本地驱动。

`kind=mask_index_alias_check` 表示查到了两个下标间的直接连线。先检查位宽、符号和截断。不同名称可能表示相同的值。`mask_index_mismatch` 也只是核查线索，实际释放的是哪一项仍需结合时序确认。

## 核对错误传播路径

先将**首次出错的位置**和**触发报错的分支**分开。状态位常由几个条件共用。总线正常应答说明对应传输没有报告总线错误，接收端仍可能拿到别的事务的数据。一次内部命令也可能拆成多笔总线传输。判断是否完成时，要核对终止条件和实际已经处理的条目。

### 从现象开始

只有现象时，可直接告诉 Claude “采样后告警位变高。请查源头，列出下游报告条件，指出还缺哪项证据。” `debug_start` 会在靠前的少量 `full` 模块中寻找错误寄存器或合并条件。模块名中的特有词有助于缩小范围。`snippet` 优先考虑中心行涉及的名称。若有 `fault_hint`，查看 `branches`、`shared_guards`、`predicates` 和 `outside_excerpt`。提示可能省略清零分支、其他候选或窗口外代码。用 `next` 给出的参数补查，切勿仅凭摘要断定哪条分支触发。

### 用随附示例复现

从仓库根目录执行。下列最后一条命令假设波形中**确实看到了** `alarm_code=0x5`。

```bash
DB="$HOME/rtl-lens-thermal-example.db"
python3 -I -B lens.py index --root dev/fault_example --mode full --db "$DB"
python3 -I -B lens.py query --db "$DB" debug_start 'symptom=温度采集告警置位，总线没有报错'
python3 -I -B lens.py query --db "$DB" fault_trace module=thermal_alarm signal=alarm_code
python3 -I -B lens.py query --db "$DB" fault_trace module=thermal_alarm signal=alarm_code observed=0x5
```

[示例](dev/fault_example/thermal_alarm.sv#L11-L29)里只有一根 `alarm`。它既可能来自帧错误，也可能来自温度超限。下表假设没有清零，且沿前错误码为零。

| 帧格式错误 | 高温 | 该沿后的编码 | 依据 |
|---|---|---|---|
| 1 | 0 或 1 | `0x2` | 第 23 行先检查帧格式 |
| 0 | 1 | `0x5` | 第 25 行的 `else` 排除了帧格式错误 |
| 0 | 0 | 保持 0 | 没有满足写入条件 |

只有告警位时，两种原因都需保留。实测 `alarm_code=0x5` 会匹配第 25 行。由于 [第 21 行](dev/fault_example/thermal_alarm.sv#L21)只允许在原值为零时记录，确认这次写入的具体时刻仍要回看首次锁存沿。

### 如何使用结果

- `module` 必须唯一，相关文件需是 `full`。`signal` 使用基础名。省略 `observed` 时不会自动从地址、汇总位图或症状中的数字猜测状态码。若同一信号已有实测值，以字符串传十进制或 `0x` 十六进制。`limit` 为 1 至 16，默认 8。输出空间紧张时优先保留相同编码的写入，再按行号展示。
- `routes` 列出写入行、原始右值 `value`、可识别的事件与条件。`else` 已取反，`case` 项需核对选择器和实际匹配顺序。`evidence` 向上取最多两层唯一、无条件的连续赋值。检查分支时先确认清零、旧值、优先级和同沿的其他写入。跨模块用 `signal`，跨寄存器用 `cycle_trace`。
- `match=same` 或 `different` 比较的是可静态还原的编码。只处理简单无符号输出端口的完整写入、已知字面量和有限的 `localparam` 声明。`constant_narrowed`、`narrowed` 分别提示局部常量或输出截断。相同编码可能来自不同分支。动态表达式、位选、X/Z、有符号类型或无法确认位宽时可能返回 `unknown`。没有波形时，不应把静态候选写成已发生的事实。
- `partial` 和 `stops` 标明发现的限制。查询按基础名最多采样 24 处驱动、32 个上游名、16 条组合表达式和 16 页源码。即使没有标记，也未完整展开宏、层次参数、generate、数组和动态优先级。自动发现只检查少量模块和名称。找不到时，可用 `find` 或 `search_file` 查实际状态名，再显式调用 `fault_trace`。

## 用运行记录核对断言

默认启动时不会读取波形或运行日志。`serve`、`query` 和 `register_claude.py` 可以用 `--capture` 指定一个已完成的普通文件。MCP 参数里没有文件路径选项。日志可以位于项目外，所以要先确认内容适合当前模型。返回的内部信号、地址或数据可能由客户端送到模型服务商。注册时指定的路径会保留到下次启动，每次启动都重新绑定文件。若只做一次本地检查，使用下面的 `query` 命令即可。

### 跨周期核对槽位和重放数据

先用 `trace_events` 确认日志字段和时间单位，再用 `transaction_trace` 从文件开头重建占用关系。工具按完整 ID 匹配返回，按 stream 内的接受顺序匹配重放和退休。查看 `partial`、`issues` 和实际记录的通道，再判断同一槽位是否有多个所有者。缺少匹配返回的重放会单列为待确认。

[英文示例](dev/ownership/README.md)给出可直接运行的单拍与多拍命令、日志格式、`--event-map` 字段映射、证据分页和状态上限。以下示例使用的 `sample.txt` 只记录分配时的信号，跨周期示例另用 `transactions.txt`。

### 沿事务追踪消费与报错

`transaction_chain` 适合追查“返回正常，消费者收到旧值”。它先选取一笔已确认的早重放或数据不符，再找先前的所有者、对应拍的返回、退役和真实传输。下游需要显式事件映射。没有映射时仍可查看上游证据，`consume_observed` 保持 `false`。

在仓库或解压目录执行以下三条命令。无需连接模型。

```bash
umask 077
W="$(mktemp -d)"
python3 -IB lens.py index --root dev/ownership --source slots.sv --db "$W/demo.db"
python3 -IB lens.py query --db "$W/demo.db" --capture dev/ownership/chain.txt \
  --chain-map dev/ownership/chain.map --snapshot-dir "$W/state" --scan-all transaction_chain
python3 -IB lens.py query --db "$W/demo.db" --capture dev/ownership/chain.txt \
  --chain-map dev/ownership/chain.map --snapshot-dir "$W/state" --scan-all transaction_chain time=24
```

第 13 行于 20 ns 重放 `0x7b`。它与前一个所有者的返回一致。本笔返回 `0x42` 在 21 ns 才到。第 16 行在 22 ns 观察到下游接受 `0x7b`。随后处理级记录相同输入和索引 8，24 ns 的报告同时匹配索引 8 和地址 `0x180`。行号和原始数值是观测事实，仍需核对 RTL 才能确定实际写入源、字节通道和报错寄存器更新沿。

#### 核对事务身份和时刻

同一个槽和 ID 可能先后分给不同的请求。先检查 `proof.requests` 中的槽、流、ID 和接受行。`released` 是较早退役的请求，`remaining` 是当时仍存活的请求，`previous` 是本次重放之前的所有者，`current` 是本笔请求。下例的第 2 行和第 10 行都用了 ID 4。第 4 行的 ID 5 才是返回旧值的那笔请求。

沿用上面的数据库和示例日志。故意将前一笔接受行填成第 10 行，观察工具怎样核对。

```bash
python3 -IB lens.py query --db "$W/demo.db" --capture dev/ownership/chain.txt \
  --chain-map dev/ownership/chain.map --scan-all transaction_chain \
  'claims={"previous_accept_line":10,"current_addr":"0x180","consume_time":"22","physical_writer_accept_line":4}' --json
```

| `proof.claims` 中的判断 | 结果 | 原因 |
|---|---|---|
| `previous_accept_line` | `contradicted` | 实际是第 4 行。第 10 行是本笔请求 |
| `current_addr` | `supported` | 第 10 行地址是 `0x180` |
| `consume_time` | `supported` | 第 16 行采到了真实接收 |
| `physical_writer_accept_line` | `unknown` | 返回值相同无法证明存储阵列实际写使能和字节通道 |

MCP 调用中将 `claims` 作为 JSON 对象传入。每次最多核对 16 项，只针对本次选中的事务。可用 `time` 或 `slot` 限定范围。`claims` 不参与选择。续查时原样使用显式查询返回的 `next_call`，它会保留待核对的字段。`proof.links` 给出关系，`proof.unproven` 列出证据缺口。若 `partial=true`，结论仅限已处理的记录。`unknown` 不能证明一个事件从未发生。

- 对 `previous`、`current`、`released`、`remaining` 可追加 `_slot`、`_stream`、`_id`、`_addr`、`_accept_line`、`_accept_time`。
- 0.18.1 起，`accept_line` 和 `accept_time` 分别等价于 `current_accept_line` 和 `current_accept_time`。结果的 `field` 指明完整字段。对同一项只能提交一种写法。拼写错误仍会被拒绝，若有相近名称，工具会提示修正。
- 对 `previous_return`、`previous_retire`、`release`、`pick`、`replay`、`return`、`retire`、`consume`、`transform`、`report` 可追加 `_line` 或 `_time`。行号是从 1 开始的整数，时间建议用采样单位下的十进制字符串。地址可用 `"0x180"`。大于 2⁵³−1 的无符号数请用字符串提交。事务证据里的这类数值会以字符串返回，以免 JavaScript 客户端舍入。
- 布尔项 `same_as_previous_return` 核对幸存者与先前返回者的请求身份，`replay_before_return` 核对本笔重放是否早于对应拍的返回。`physical_writer_accept_line` 保留为未知，需要另外采集阵列写入证据。

<a id="chain-review"></a>
#### 0.21.0 逐段核对和事务断言

用已有示例可以直接运行下列命令。第一条建立临时索引，第二条检查一个刻意写错的消费时刻，第三条核对全部请求。时间用日志原单位。

```bash
W=$(mktemp -d)
python3 -IB lens.py index --root dev/ownership --source slots.sv --db "$W/demo.db"
python3 -IB lens.py query --db "$W/demo.db" --capture dev/ownership/crossing.txt \
  --chain-map dev/ownership/chain.map --scan-all transaction_chain review=true \
  'claims={"replay_time":"20","consume_time":"20","sync2_time":"30","poll_error_data":"0x4"}' --json
python3 -IB lens.py query --db "$W/demo.db" --capture dev/ownership/crossing.txt \
  --scan-all transaction_chain check=true --json
```

1. 先看 `scan_examples_only`。全局最早的危险选槽与交叠是独立样例。旧主在新握手同沿退役时，危险选择未必变成实际交叠。
2. 以 `selected` 中的接受行标识各笔请求。沿前读到的旧完成位与沿后清位可能共存。`independent` 列出需排除的同槽其他请求和其他早读。`timeline` 在 review 视图中只保留消费、变换和报告原始片段。要查全量结构化时间线，用默认查询。
3. 以 `clock_samples` 比对源域沿前与沿后、上下文捕获、写入、同步、读有效、实际握手、位图更新和软件读取。只有带锚点且阶段完整的记录才归入该请求。缺测看 `clock_gaps`，不通过时间接近或数据相同自行关联。
4. 在本例中重放发生在 20 ns，真实消费在 22 ns，因此 `proof.claims.consume_time` 是 `contradicted`。`completeness.claim_status` 只针对本次提交的值。`unknown` 表示缺乏可验证证据。`untested_times` 仅列本次没有提交的可核对时刻，跨调用不累计。
5. `selected_path=sampled` 和 `through_software=sampled` 分别检查选中路径和软件读出所需的样本。它们不证明 RTL 根因、写使能、物理写者或 CDC 安全。`transform_data` 是变换输入。计算逻辑、排空条件及终止握手仍要对照 RTL。

新增可测字段包括 `first_pick_time`、`first_handoff_time`（对应首个危险选择的新请求接受时刻）、`first_overlap_time`、`first_overlap_retire_time`、`prior_release_time`，以及 `previous_return`、`replay`、`return`、`consume`、`transform` 后加 `_data`。跨域增加 `source_pre_time`、`capture_pre_time`、`write_post_time`、`sync1_time`、`sync2_time`、`visible_time`、`poll_busy_time` 和 `poll_busy_data`。

`transaction_chain(check=true)` 单独使用，可带 `segments` 和 `cursor`。检查范围由 `assertions.count_slot` 和 `through` 决定，前者为空表示全部槽。每条规则统计 `triggers`、`violations`、`unknown` 和最早反例 `first_failure`。可判定次数等于触发数减去未知数。晚到的响应可能确认先前的一次失败。没有触发、缺少复位、日志截断或配对失败时，不能将零违例解释为通过。

| 规则 | 触发点和违例条件 |
|---|---|
| `pick_free`、`accept_free` | 分别在选槽和接受沿，扣除所有同沿合法退役，仍有旧主人存活 |
| `replay_after_return` | 按请求及拍序配对，重放早于本笔返回。同沿允许，实际旁路或 NBA 可见性需另查 |
| `replay_data` | 对应拍两侧均有已知数据，整值不同。字节裁剪或移位需使用一致的观测口径 |
| `retire_after_return` | 末拍返回晚于退役 |
| `retire_after_replay` | 已开始重放但退役时还未重放末拍。从未看到重放时为未知 |

`violated` 说明有反例。`inconclusive` 说明有覆盖缺口且尚无反例。`observed` 仅描述已观察的账本。可同时出现 `violated` 和 `partial=true`。`cover.other_slot_debt_excluded` 表示本拍已返回、但同一槽仍有其他请求欠响应的重放次数。完整 ID 对应的返回顺序、同一流内的顺序以及未标 LAST 时按单拍处理，均须符合采样协议。这里只检查记录，不执行 SVA。

<a id="transaction-checks"></a>
#### 0.23.0 从事务断言到逐拍自检

**生成独立的槽所有权断言。** 有些设计提前清了占用位，单看当前位图就会误认为槽可以复用。在故障副本中，用独立计数器记录已接受且尚未最终释放的主人数量。每个上升沿从旧计数扣掉所有同沿真实退役，再检查新选槽和新接受，最后把接受计入下一拍。计数为 2 的槽本拍只退役 1 个，仍不允许复用。计数为 1 且恰好退役 1 个时，允许选中和接收下一笔。

MCP 附上采样日志后，向 `transaction_chain` 单独传 `monitor`。空对象生成模板，显式接线须一次填全必需字段。以下例子检查 16 个槽和两条退役通路。

```json
{"monitor":{
  "slots":16, "clock":"clk", "reset_n":"rst_n", "busy":"busy",
  "pick":"pick_fire", "pick_slot":"pick_slot",
  "accept":"req_fire", "accept_slot":"req_slot",
  "retire":[{"fire":"take[0]","slot":"saved[0]"},{"fire":"take[1]","slot":"saved[1]"}]
}}
```

取 `monitor.source` 放在仿真副本内的信号声明之后，同一模块内只插入一次。`generated` 表示已生成代码，工具不会修改工程、执行仿真或校验名字是否存在。命令行可脱离工程运行，`python3 -IB lens.py monitor --json` 查看模板和假设。将上例中的内部接线对象保存为 `bindings.json`，用 `python3 -IB lens.py monitor - < bindings.json > ownership.svh` 输出可包含的片段。重定向由本地 shell 执行。

| 接线 | 需要核实的设计语义 |
|---|---|
| `clock`、`reset_n` | 同一时钟域的上升沿采样，复位低有效。开始检查前至少采到一次复位或清空 |
| `slots`、`max_owners` | 1 至 4096 个槽，从 0 编号。每槽计数上限可选，默认 65535 |
| `pick`、`accept` | 每拍各至多一个。前者是选槽脉冲，后者是实际握手。只有接受才会新增主人 |
| `retire` | 1 至 4 路最终退役。用事务自身保存的槽号。若响应返回后仍要重放，就不能以响应到达作为退役 |
| `busy` | 可选的占用位图，宽度等于槽数。沿前仍有主人但占用位已经清零会报告异常 |
| `flush`、`pause` | 均可省略。前者高时丢弃全部历史。后者仅适合所有被观察事件都停止的情况。若暂停期间仍在排空，请省略 |

只接受简单局部名字和常量索引或切片。复杂表达式需先在仿真副本中接到局部信号。非法事件、退役下溢或计数溢出会使后续历史失效，需重新采到复位或清空。默认生成并发断言及覆盖点，Icarus 分支用相同判定式做即时检查。定义 `RTL_LENS_TRACE` 可核对选槽和接受的触发次数。另查退役身份、重放顺序及数据内容，独立计数无法识别同槽内两个主人互换。

**核对逐拍说法。** `transaction_chain(review=true)` 中的 `completeness.timing_audit` 将本次声明是否相符与还有多少已观测时间未核对分开。即使 `claim_status=supported`，未提交的时刻仍会列为 `unchecked`，分次调用不会自动累计。需要核对日志原字段时，从 `trace_events` 取物理行号，单独传 `self_check`。无需事件映射。下面的调用对应[原始记录](dev/ownership/path.txt)。

```json
{"self_check":[
  {"line":1,"time":"10","event":"ISSUE","role":"source","fields":{"id":7,"data":"0x42"}},
  {"line":2,"time":"20","event":"TAKE","role":"consume","fields":{"tag":7,"valid":1,"ready":1},"link":{"id":"tag"},"value":{"data":"word"}},
  {"line":3,"time":"30","event":"DONE","role":"terminal","fields":{"ok":1},"link":{"tag":"id"},"value":{"word":"data"}}
]}
```

`fields` 是期望值，可以用明确进制或 `mask[slot]`。`link` 从前一行到本行核对事务标识，`value` 单独核对原始载荷。同一个 ID 可能被复用，仍需检查是否为同一次接受。中间若有变换，不要假定两端数据相等，要用 RTL 验证变换。普通日志的消费点应有 `fire=1` 或 `valid=1 ready=1`。若配置了 `--chain-map`，还会核对相应阶段的使能、顺序和共享字段。

按顺序提交 1 至 32 个采样点。完整的候选至少包括首项 `source`、实际握手 `consume` 和末项 `terminal`，另可加 `step` 或 `sync`。记录时给出 `domain`、`clock` 或 `clk`，同沿用 `sample=pre`、`sample=post` 区分非阻塞赋值前后。跨域需要独立核对同步器与目的域握手，单写 `sync` 不能证明交接。时间沿用原始单位，分数写成字符串。

- `consistent_on_samples` 仅表示提交的检查项与采样一致，不能证明没有漏拍或排除其他写入者。
- `contradicted` 表示存在反例。逐项看 `issues` 的行号、矛盾字段和未确认处。
- `inconclusive` 表示缺证据，例如采样缺失、未知值、跨复位或身份未连通。`stale` 要重新附加文件。
- 自检从已有扫描锚点或文件头读取，最多两段。远处样本先在同一连接用 `transaction_trace` 推进，命令行可用 `--scan-all` 定位第一条。范围过宽时拆分并保留交接点，不能把多次检查自动拼成完整证明。

在仓库根目录运行 `python3 -IB dev/ownership/check_path.py`，可以看到正常握手、背压、数据错配和缺少末端四种结果。

<a id="terminal-control"></a>
#### 0.22.0 终止控制和查询顺序

如果异常有采样记录，但还不知道故障信号，可以先按下面的顺序取证。

1. 托管索引就绪且有 `--chain-map` 时，`index_status` 返回 `capture.next_call`，无需额外扫描日志。只读预建库可以先看 `overview()`。若已有未完成的扫描，应按原来的游标继续。
2. 执行 `transaction_chain(review=true)`。对照最早的风险和实际交叠，按 `selected` 中的原始行号确认目标请求。区分响应、重放和消费者真正接受的三个时刻。查 `clock_samples` 中的时钟域、沿前值、沿后值和软件读值。
3. 对带捕获和写握手的已关联错误样本，查看 `terminal_control.sampled` 和 `terminal_control.rtl`。前者列出采样，附近的总线活动未必属于同一事件。后者按文件和行号给出控制表达式候选。先确认该实例和时钟，再核对首错保存、在途请求排空、终止仲裁、接收条件和 FIFO 写使能。`[guard: ...]` 为索引提取的内层条件，用 `snippet` 检查外围条件。
4. 执行 `transaction_chain(check=true)`，核对首个反例、触发数和未知数。跨请求性质应使用事务账本。只用 `assertion_check` 检查单行可判定的条件。最终答案中的时间和数据可以通过 `claims` 再核对。

`terminal_control` 仅提供线索，`partial=true` 表示仍需核对。存在写握手不能单独证明特定源获选，更不能据此断言先前经历过仲裁等待或背压。仅凭输出侧握手也无法确认每个排空条件曾在哪里转换。`completeness` 反映映射样本是否齐全，不能代替这些源码检查。

控制查询从已命中的变换或报错列名查找索引候选，检查本模块或唯一直接父实例的具名连接。只查询 `full`，参与查找的单个文件上限 1 MiB，每个作用域最多读取 768 条相关驱动、例化和连接事实，最多保留 32 个源码位置。额外总线样例最多跨 512 行。未索引、源文件变化、命名不匹配、歧义或预算不足时可能显示 `unresolved`、裁剪或省略该字段。此限制只影响自动补充的终止控制线索。仍可用 `signal`、`search_file`、`snippet` 核对超大模块。`snippet.windows` 可在主位置外附加最多 7 个坐标。

#### 自动附带的事务证据

显式配置 `--chain-map` 后，普通 `overview()`、`debug_start`、`fault_trace`、无筛选的 `trace_events(tail=true)` 和发现反例的 `assertion_check` 会在剩余空间附带 `transaction_evidence`。这是一次全局候选选择，和触发当前查询的源码位置或反例可能无关。优先核对 `path.scan_examples_only`、`path.selected` 和 `path.clock_samples`，再用 `transaction_chain` 查完整证据。`payload_views` 的低位和十进制表示仅用于比较，位宽、符号、单位、运算条件和采样沿都要查 RTL。

无筛选的映射日志尾页把原始行的预算从 10500 字节调到 7700 字节，按完整记录保留连续后缀。`limit` 为条数上限，检查 `truncated` 判断有无遗漏。传入 `start`、`end` 或 `terms` 后使用原始行预算，不自动附摘要。需要主动继续扫描时按返回的 `next_call` 操作。

冷日志最多自动处理 1 MiB，仍受单次扫描行数等限制。更大的日志返回 `deferred` 提示，显式扫描完成后可复用默认查询缓存。若已经在进行分页或过滤查询，请沿原查询的游标继续，避免切换范围。预算紧时摘要会缩短或省略，保留本次查询原有结果。配置了 `--snapshot-dir` 时自动扫描也可保存快照。日志字段和数据可能随普通诊断结果传给模型，限使用获准的采样和后端。

### 从所有权追到软件读数

从已完成的文本采样开始。以下示例可在解压目录独立运行。第一条查询从软件读数时刻回看选中的事务。第二条只从第 18 行的时钟源事件向后追踪，适合没有上游早读的正常对照。

```bash
umask 077
W="$(mktemp -d)"
python3 -IB lens.py index --root dev/ownership --source slots.sv --db "$W/demo.db"
python3 -IB lens.py query --db "$W/demo.db" --capture dev/ownership/crossing.txt \
  --chain-map dev/ownership/chain.map --scan-all transaction_chain time=40 \
  'claims={"current_accept_line":10,"consume_time":"22","source_post_time":"23","update_post_time":"34","poll_error_time":"40","poll_error_data":"0x4"}' --json
python3 -IB lens.py query --db "$W/demo.db" --capture dev/ownership/crossing.txt \
  --scan-all transaction_chain clock_line=18 --json
```

在 Claude Code 中可直接调用 `transaction_chain()`，不需要预先知道信号名。若只知道确切的软件报错时间，可以填 `time`。也可先用 `trace_events(terms="CDC_SOURCE")` 找行号。`clock_line` 必须是 `CDC_SOURCE` 的 `pre` 记录，只能与分页参数合用。独立查询的 `timeline` 为空，`anchored=false` 表示没有归因到上游重放。

| 返回项 | 如何判断 |
|---|---|
| `ownership_lifecycle` | 比较 `first_pick_risk` 和 `first_overlap`。旧主人在新请求被接受的同一沿恰好退役时，先前的危险选择可能没有造成交叠。继续核对 `release`、`reuse`、`replay` 和实际接受行。`prior_release` 仅在保留的记录中有唯一释放和幸存者时提供 |
| `edge_semantics` | `same_edges` 只按时间分组。`possible_mask_bits` 对名字像状态位图的二进制或十六进制字段取该槽的位，必须核对位宽和索引含义。同一沿安排的非阻塞清位通常晚于右值取样，仍须核对时钟块、使能、写入优先级及旁路 |
| `clock_crossing` | 独立检查 `status`。`complete` 表示映射内各阶段一致。`partial` 时看 `gaps` 和 `stopped_at`。`unobserved` 表示本次没有可关联样本。上层 `found` 只说明找到了候选重放。上游 `partial=false` 也不能代替跨域核验 |

[示例记录](dev/ownership/crossing.txt)中，20 ns 重放时旧主人也退役。22 ns 消费者接收错误值。第 17 行处理发生于 23 ns，第 18 行 `anchor=17` 将同一时刻的沿前采样明确关联到它。沿后错误码变为 5，24 ns 保存错误上下文。27 ns 有效写入返回 FIFO，28、30、32 ns 依次观察到一级指针同步、二级同步和读有效。34 ns 读握手成功，随后状态更新。同一沿的软件读仍返回原来的忙位。软件后续分别在 36、38、40 ns 读忙、完成、错误寄存器，通道 10 在基号为 8 的字中对应位 2。

除既有 `claims` 字段外，支持 `source_post`、`capture_post`、`write_pre`、`read_pre`、`update_post`、`poll_done`、`poll_error` 后加 `_time`，以及 `poll_done_data`、`poll_error_data`。只有与处理行及时间显式匹配且完整的时钟记录能支持这些判断。软件读数时间晚于最后一个上游事件时，检查 `ownership_range` 与扩展后的 `range`。时间查询仍受局部搜索窗口限制，远距离的软件读取可用 `clock_line` 直接查。

#### 如何准备跨时钟采样

在已授权的采样文件中按同一仿真时间单位合并多域记录。`CDC_` 行使用下表的固定文本格式，其余上游采样仍沿用自己的映射。完整格式参照[可运行样例](dev/ownership/crossing.txt)。所有阶段都要有 `link`、`txn`、`domain` 和 `sample`。`link` 标识同一条返回路径，`txn` 是采样者维护的唯一事务标签，域名与 `pre`、`post` 必须由监视器按实际采样区域标明。每个事件一行。同沿的沿前记录排在对应的沿后记录前。上游 `anchor` 为合并文件中的物理行号，增删行后需要重算。

| 事件 | 记录要求 |
|---|---|
| `CDC_SOURCE` | 源域沿前记录 `anchor fault code`，可加 `ch`。同一时刻沿后记录 `fault code`。没有沿后采样时不能凭下一次报告确定锁存时刻 |
| `CDC_CAPTURE` | 错误路径上先采 `fault`，同沿更新后采 `valid code`。正常完成路径省略 |
| `CDC_WRITE` | 成功写握手沿前提供 `valid ready fault ch token detail code`。沿后记录 `ptr`。仅当事件字确实是高位故障标记和低位通道号拼接时才提供 `ch_bits` |
| `CDC_SYNC` | 目标域连续提供三条沿后 `s1 s2 empty valid`。观察指针先后通过两级同步，最后非空且读有效。数据载荷由两端读写事件核对 |
| `CDC_READ` | 有效读握手时记录 `valid ready token detail ch fault busy done error`，其中 `busy` 是本通道旧忙位，`done error` 是更新前的整个寄存器字 |
| `CDC_UPDATE` | 读握手同沿更新后提供 `busy done error valid`，故障时还要有 `code`。使用 `base width` 映射通道位，`busy_reg done_reg error_reg` 标明三个寄存器的不同地址 |
| `CDC_POLL` | 成功的软件读取需有 `reg data ready err`。更新后忙、完成、错误三个寄存器各至少一次。与更新同沿的读按旧值检查。只核对本通道位，不能推断其他位没有变化 |
| `CDC_RESET` | 重置时记录时间和 `link`。重置穿过该事务时中止关联 |

此模型适用于上述两级同步、寄存非空指示和单次终止事件的采样约定。协议不同、存在流水线重排、跨域时钟边沿重合或记录缺失时，保留原始行自行核实。工具没有从任意 RTL 或波形自动重建这些阶段，也无法验证亚稳态。普通 JSONL 仍可追踪单域所有权。跨域记录当前使用文本格式。时钟窗口最多保留 512 条记录、512 KiB。独立入口从指定物理行开始，最多一个扫描段、4,096 行。结果过大时可能省略部分视图，检查 `omitted` 和 `truncated`。旧快照没有首次选择和实际接受的配对时会保留未知，可另用空的快照目录重扫。

#### 让 Claude Code 使用自己的运行记录

给注册助手或 `serve` 传 `--capture` 和 `--chain-map`。如果上游事件不是标准字段，再传 `--event-map`。下面的命令仅预览，注册真实工程时替换示例路径并去掉 `--dry-run`。

```bash
python3 -IB register_claude.py --dry-run --root dev/ownership --source slots.sv \
  --db "$W/demo.db" --capture dev/ownership/chain.txt \
  --chain-map dev/ownership/chain.map --snapshot-dir "$W/state"
```

下游[配置文件](dev/ownership/chain.map)只声明采样事件和字段的关系。不要把目标时间、故障值、答案或期望值写进配置。工具只读一个已完成、同一时钟域、时间有序的文本或 JSONL 文件。程序不会运行仿真，也不会从 VCD 的变化自动推断握手。

```text
TAKE consume slot=bank stream=lane data=word if=valid
DECODE transform data=word key=index
REPORT report key=index addr=address
```

| 角色 | 需要记录什么 | 关联条件 |
|---|---|---|
| `consume` 必填 | 接收时的槽、流和数据 | 末拍重放已知，退役同一采样沿有唯一传输，槽、流、数据一致 |
| `transform` 可选 | 处理级的输入数据，可加关联键 | 输入值与消费时相符，映射的其他字段不能矛盾 |
| `report` 可选 | 事务键或地址 | 对齐先前取得的键或请求地址，两者都给时都要匹配 |

- `if` 应指向已经算好的真实握手条件，例如 `valid && ready` 的采样值。省略时，该类事件每出现一次就代表一次有效操作。示例的 `valid` 由记录器在接收成功时置位。`stream` 可填固定十进制流编号，其余引用使用字面列名。支持 `#` 行注释、逗号分隔的同义事件名、分号分隔多条规则，最多 32 个标签、4,096 字符。
- 只接受从同一条流连续传递的简单记录。未知值、冲突、重复握手、重置或截断会限制关联。报告与清空同拍时，只有先前阶段已完成且键或地址匹配，才允许保留本拍报告。多拍只对末拍尝试关联，不能据此验证全部分片。若消费者跨域、重排、拆包或延迟到退役以后才接收，需要另行取证。
- 直接调用 `transaction_chain()` 先扫完整个文件或遇到硬停止。在保留的早读与数据不符样例中，依次优先数据不符、已退役和较早重放。每类最多 1,024 条，超出时检查 `partial`。也可用 `time="24"` 只查某一时刻附近的异常，或 `slot=2` 缩小范围。`count_slot` 说明全局计数是否沿用了已有的槽过滤。`indexing` 和 `seeking` 需原样跟随 `next_call`。CLI 的 `--scan-all` 自动跟随。
- `first_observations` 记录最早的选择风险、握手交叠和仍有其他所有者的退役。它们可能与本次报错无关。`release_context` 尝试核对释放和幸存者身份。`other_early_replays` 最多附两条其他早读。查看 `timeline`、`consume_observed` 和 `gaps`，用 `next_call` 返回原始行。相同时间表示同一采样，文件行序不代表先后。`no_match` 不代表整个设计正确。
- 局部查询从重放附近回看，最多读取六个窗口，在重放行及之后最多检查 4,096 条带时间记录，相关原文预算 1 MiB。重复调用最多缓存四组已找到的链条。主扫描推进会清空缓存。快照只持久化上游扫描，重启会按当前映射重新核对下游。`chain_cache_hit` 和 `scan.snapshot.restored` 分别反映两种复用。详见[跨段基准](dev/chain_bench.md)。

### 从异常时间定位事务

在 Claude Code 中可以直接描述“22 ns 消费端报错，找出可能传错数据的事务，给我原始行”。不需要提供信号、槽号或 ID。服务需要已完成的单时钟文本或 JSONL 采样，时间有序，单位一致。标准事件见[日志示例](dev/ownership/transactions.txt)。若日志字段不同，请在启动时传 `--event-map`，参考[映射样例](dev/ownership/fields.map)。普通报错文本和 VCD 缺少重建这些事务所需的采样信息。

在仓库根目录执行下面的例子。两次 `query` 分属不同进程。第一条扫描日志并保存状态，第二条直接按时间查询。

```bash
umask 077
W="$(mktemp -d)"
DB="$W/slots.db"
LOG=dev/ownership/transactions.txt
python3 -IB lens.py index --root dev/ownership --source slots.sv --db "$DB"
python3 -IB lens.py query --db "$DB" --capture "$LOG" --snapshot-dir "$W/state" \
  --scan-all transaction_trace
python3 -IB lens.py query --db "$DB" --capture "$LOG" --snapshot-dir "$W/state" \
  --scan-all transaction_at time=22 limit=1
```

应看到 `scan.snapshot.restored=true`。槽 2 上 ID 4 的请求在第 10 行接受，第 13 行于 20 ns 重放了前一笔的 `0x7b`，本笔数据 `0x42` 到第 14 行才返回。22 ns 已观察到退役。把查询时刻改成 21，`retired_by_time` 应变为 `false`。这份日志没有记录下游实际消费，无法单凭退役证明它读到了错误数据。

在 MCP 中按以下顺序检查。

1. 调用 `transaction_at(time="22")`。用原单位的非负十进制字符串，不带单位或指数，最多 32 位整数和 18 位小数。`limit` 默认为 4，范围 1 至 6。可用 `slot` 缩小候选范围。该筛选不会改变主扫描的计数。使用当前的字段映射，首次调用时使用启动配置或标准字段。
2. 没有可用状态时从文件开头建立事务关系。`indexing` 表示继续建立进度，`seeking` 表示在局部窗口回放。两种状态都按顶层 `next_call` 原样继续。`segments` 控制每次主扫描的段数，范围 1 至 8。每次局部回放最多读四个窗口。CLI 加 `--scan-all` 会自动跟随续查，按时间查到候选时可能尚未扫完整份日志。
3. `found` 时优先核对 `candidates`。同为已证实的异常重放，优先显示报错时已经退役且数据不符的事务，再看时刻距离。`relation` 区分事件发生在目标之前、同刻或之后。晚到的返回可以证实此前早读。按 `next_call` 或 `witness.next_call` 用 `trace_events` 打开原始行，核对数据、拍号和消费路径。
4. `no_match` 只说明当前范围没有匹配候选。检查 `range`、`partial`、`warnings` 和 `window`，注意时间越界、空日志或截断。若未扫到末尾，或匹配返回在局部窗口之外，用 `transaction_trace` 续扫并复核全局证据。`scan.cache_hit` 表示复用主扫描进度，`window.cache_hit` 表示复用本进程本进度下最近缓存的时间查询结果，最多缓存 8 组。

### 重启后恢复快照

给 `register_claude.py`、`serve` 或 `query` 同时传 `--capture` 和 `--snapshot-dir`。例如沿用上面的演示工程，先预览托管服务的注册命令，确认目录和日志适合当前模型后再按需注册。

```bash
python3 -IB register_claude.py --dry-run --root dev/ownership --source slots.sv --db "$DB" \
  --capture "$LOG" --snapshot-dir "$W/state"
```

- 默认不落盘。请使用可信、个人专用的本地目录，Linux 上建议权限 0700。快照包含地址、数据和事件证据，经过压缩，未加密。按原日志权限管理，服务停止后可清理专用目录。不同日志会分别占用空间。模型不能通过工具参数指定目录。
- 每次成功推进主扫描后尝试原子替换该日志的快照。重连后直接调用 `transaction_at` 或不带游标的 `transaction_trace`。恢复到中间进度时沿新的 `next_call` 继续。旧游标不能跨连接使用。带 `slot` 的主扫描、内联映射、额外的深分页窗口以及遇到硬错误的扫描不会写入快照。
- 查看 `scan.snapshot` 中的 `status` 和 `restored`。`saved` 表示已保存，`restored` 表示从盘上恢复。写入遇到锁竞争、空间问题或已有更新进度时可能显示 `busy`、`unavailable` 或 `newer_on_disk`。内存中的查询仍可继续。快照正文上限 32 MiB，其中稀疏时间索引最多 12 MiB、4,096 个检查点。队列过深会降低采样密度，必要时回到更早位置扫描。
- 服务核对快照格式、校验和、日志身份及大小、时间戳、字段映射和扫描参数。额外抽查日志开头、中间和末尾各最多 64 KiB，不计算整份日志的哈希。请只绑定不会再改写的文件。若日志发生变化，重启并重新绑定。旧状态损坏或不匹配时会重新扫描，`previous` 可能为 `invalid` 或 `changed`。如怀疑原文件被原地替换且元数据没有变化，换用新目录强制重建。

用[重启基准](dev/checkpoint_bench.md)复现分段退出、重启续扫和直接查时间。

### 分段扫描大日志

`transaction_trace` 适用于已经写完的文本和 JSONL。先保证日志从已知空闲或复位状态开始，完整记录同一时钟域的握手。跨时钟事件应分开核对。VCD 仍只适合查询变化。

1. 在一次 MCP 连接中先调用 `transaction_trace()`。默认一段，可用 `segments=4` 一次推进最多四段，取值 1 至 8。每段先达到 8 MiB 或 120,000 个物理行就停在完整行边界。日志较密或客户端超时较短时，保持默认值。
2. 看顶层 `next_call`。若存在，用其 `name` 和 `arguments` 继续。`cursor` 只可与 `segments` 一起传，沿用原选择条件。重发刚用过的游标会得到当前结果。所有计数都是累计值，不要相加。直接重复首条查询只会读取当前进度。
3. `scan.lines` 与 `scan.bytes` 表示已经处理的输入范围。`through` 表示最后提交的采样时刻。`scan.buffered_time` 可能还缺下一段中的同拍事件。`replay_unconfirmed` 在后续收到匹配响应时可能减少。
4. `scan.complete=true` 表示已读到文件末尾。此时仍需检查 `partial`、`issues`、未知值和通道是否齐全。`complete=false` 且 `resumable=false` 表示此次扫描已停止，不能据此排除后续故障。遇到乱序、混合单位、坏行或状态超限，请按告警定位缺口。`stale` 表示源文件变化，已丢弃快照，需重新启动并绑定。
5. 优先按 `witness.next_call` 查看重放原始行。`trace_events(from_line=...)` 和 `assertion_check(from_line=...)` 可从已扫描范围内的绝对行号开始，最多向后读取一个窗口。不能同时用 `tail=true`。原文页满时会提前停下，`matched` 为下界。断言仍检查整个选定窗口。局部检查通过只适用于该窗口。

同一连接只保留一份活动扫描，默认断开后消失。每次复用会复核文件身份、大小和时间戳。改变 `slot` 或字段映射会从头开始。每类保留前 1,024 个例子，深分页可另留一组从请求偏移开始的 1,024 个例子。超出范围可能重新扫描，请看 `scan.cache_hit`、`scan.complete` 和 `next_call`。同一进度最多保留 16 个分页视图的游标，推进后其它旧游标失效。稀疏行号表最多记录 1,048,576 段。

CLI 调用各自启动新进程。加 `--scan-all` 会在本进程连续推进到末尾或明确的停止点。按行查询时会先用同样的映射扫描至目标行，重复探索优先使用常驻 MCP。以下命令从仓库或 ZIP 根目录执行。

```bash
DB="$(mktemp -d)/slots.db"
python3 -IB lens.py index --root dev/ownership --source slots.sv --db "$DB"
python3 -IB lens.py query --db "$DB" --capture dev/ownership/transactions.txt --scan-all transaction_trace
python3 -IB lens.py query --db "$DB" --capture dev/ownership/transactions.txt --scan-all trace_events from_line=13 limit=2
python3 -IB lens.py query --db "$DB" --capture dev/ownership/transactions.txt --scan-all assertion_check from_line=13 event=REPLAY 'predicate=data==0x42'
```

第 13 行重放值为 `0x7b`，最后一条命令应返回一个反例。可用[大日志基准](dev/transaction_bench.md)检查游标、跨段同拍复用、回查位置和峰值内存。

### 先看一条合法复用和一条反例

[示例设计](dev/ownership/slots.sv)有四个工位。第 18 行按当前指针预告一个空位，第 26 行按已保存的编号实际释放。下面的命令在仓库根目录执行，使用新的示例库。无需仿真器。

```bash
DB="$(mktemp -d)/slots.db"
python3 -IB lens.py index --root dev/ownership --source slots.sv --db "$DB"
python3 -IB lens.py query --db "$DB" cycle_trace module=slots signal=available
python3 -IB lens.py query --db "$DB" --capture dev/ownership/sample.txt trace_events tail=true limit=2
python3 -IB lens.py query --db "$DB" --capture dev/ownership/sample.txt assertion_check \
  event=ISSUE 'predicate=!busy[chosen] || (finish && saved == chosen)'
```

查看 `checks[].invariant` 的时钟、使能、来源行和候选 `sv`。对有多条释放通道的设计，逐路比较有效位和实际释放编号。

| 沿前采样 | 已占用 | 本拍释放 | 选中 | 预期 |
|---|---|---:|---:|---|
| 35 ns | 0、1 | 0 | 0 | 同拍复用合法 |
| 45 ns | 0、1 | 1 | 0 | 选到仍在用的 0，返回反例 |

四行共三次通过、一次失败。将示例副本中的 `available[current]` 改成 `available[saved]` 后，需重新运行仿真并更新日志。用旧日志查询仍会得到旧结果。安装 Icarus 的机器可以运行以下命令重新采集。VCD 文件只记录变化，不能直接推断时钟沿前的全部输入。

```bash
TOOL="$PWD"
DEMO="$TOOL/dev/ownership"
W="$(mktemp -d)"
(cd "$W" && iverilog -g2012 -u -s tb -o sim "$DEMO/slots.sv" "$DEMO/tb.sv" && vvp sim >sim.txt)
python3 -IB lens.py query --db "$DB" --capture "$W/slots.vcd" trace_events terms=chosen
```

### 接入 Claude Code

给原有注册参数增加 `--capture /absolute/path/to/run.jsonl`。需要和原服务共存时用新的名字。以下预览不会更改配置。检查文件、模型和命令后，去掉 `--dry-run` 即可注册。项目根目录、数据库和源清单要与当前构建一致。

```bash
python3 -IB "$TOOL/register_claude.py" --root /path/to/soc --db /local_scratch/soc.db \
  -f sim/soc.f --name rtl-lens-run --capture /absolute/path/to/run.jsonl --dry-run
```

可直接向 Claude 提问。

> 从这次报错追溯第一笔异常数据，用 trace_events 核对时间、事务编号和数据，再查 RTL。给出一条能在正常并发时成立的断言。如果日志有合适的采样行，请用 assertion_check 验证，报告触发数、反例和未知值。

### 运行记录的边界

- `trace_events` 支持 UTF-8 文本、`.jsonl` / `.ndjson` 和 `.vcd`。`terms` 是空格分隔的字面词，最多 16 个，忽略大小写，匹配任一词。日志搜索整行，VCD 搜信号名。`start`、`end` 为含端点的非负十进制字符串，单位按原始数值。VCD 使用原始 tick，`time_unit` 给出 timescale。`tail=true` 取最后的匹配项，结果按文件顺序返回，默认 24 条，最多 64 条。
<a id="vcd-budget"></a>

- 每个窗口最多 8 MiB 和 120,000 个物理行。长日志的 `tail=true` 从文件尾部截取，行号未知时给字节偏移。VCD 必须先读头部，只能获取开头预算内的变化，最多 8,192 条变量声明、2,048 位、300,000 个词元、120,000 次变化。头部声明和变化记录共用词元预算，声明多时可能提前停止。位向量保留原始比特和 X/Z，不推断边沿。大波形应先导出目标时窗和信号。`partial` 表示扫描有缺口，`truncated` 表示返回内容有裁剪。单行超过 8,192 字节会跳过，长文本最多显示 1,024 字符。
- `assertion_check` 仅适用于文本和 JSONL。文本用空白分隔 `key=value` 和独立事件标签，或用 `event=ISSUE`。JSONL 每行一个扁平对象，例如 `{"ns":15,"event":"ISSUE","busy":"0x3","chosen":0,"finish":1,"saved":0}`。事件标签和字段名区分大小写。`when` 默认为 1。`predicate` 用无符号十进制、`0x`、`0b`、字段、位选、括号、`!`、`&&`、`||` 和比较构成。字段零扩展到 256 位，方括号只取一个比特，解包数组请展开成独立列。相邻比较须拆开写。缺列和 X/Z 作为未知参与三值逻辑。
- 只检查同一条采样记录，不执行任意 SV 或 Python。检查默认从文件开头扫描一个窗口，提供 `from_line` 可改变起点，最多返回 8 个反例和 8 个未知示例。`violated` 有反例，`inconclusive` 有缺口或未知，`vacuous` 没有触发，`holds_on_samples` 只表示有效样本均满足。运行记录变化时 `stale` 要求重新启动服务。静态索引和采集文件各自核对，文件未变不能证明二者来自同一次构建。
- 只有在选路、时钟、掩码和所有权写入符合识别模式时才建议具体断言。静态驱动采样超过 1,024 项时省略候选。区分选择时刻、握手时刻、实际释放时刻。占用位本身已经损坏后，还需按接受和退役记录独立维护在途计数。

## 11 个通用查询工具

本表列出完整接口，精简配置中 `fault_trace`、`scripts` 和 `origin` 需满足[启用条件](#profiles)。命令行通用格式为 `python3 -I -B lens.py query --db "$DB" 工具名 'JSON对象'`。

| 工具 | 参数示例 | 用途 |
|---|---|---|
| fault_trace | `{"module":"thermal_alarm","signal":"alarm_code","observed":"0x5"}` | 比较写入条件、局部常量和可选的实测编码，见[告警示例](#核对错误传播路径) |
| cycle_trace | `{"module":"byte_stage","signal":"full_q","depth":4,"limit":12}` | 在单个 full 模块内检查跨时钟沿的数据、下标、使能和反馈 |
| debug_start | `{"symptom":"下游反压后卡死"}` | 从症状、日志、断言定位候选信号和相关验证代码，选填 terms、module、file、limit 和显式字节范围 |
| overview | `{}` | 按语言统计文件、行数，列出问题样例 |
| find | `{"kind":"instance","scope":"stream_top"}` | 按精确名称、名称星号通配、作用域或文件定位。还可用 module、port、bind、generate、guard、define、include 等 |
| hierarchy | `{"module":"byte_stage","parents":true,"grouped":true}` | 查父级例化。省略 parents 从上往下。grouped 按类型汇总，source_sites 表示 generate 展开前的源码出现次数 |
| signal | `{"module":"byte_stage","signal":"in_valid","readers":true}` | 查读者。省略 readers 追上游。用本地信号基名，depth 默认 3，最多 10。加 to_signal 可查端点路径 |
| uvm | `{"name":"channel_id"}` | 查 UVM 候选。kind 支持 report、assertion、class、method、create、connect、config_get、config_set、override、start、send、receive、run_test 等 |
| scripts | `{"kind":"script_file","contains":".sv"}` | 查文件读写、模板、脚本依赖 script_dep、跨脚本调用线索 script_call 和定义 script_def |
| origin | `{"module":"byte_stage"}` | 从定义文件回查文件清单和同名文件脚本操作 |
| snippet | `{"file":"rtl/byte_stage.sv","line":15,"context":60}` | 单点 `context` 取 0 到 512，默认 3。按 UTF-8 JSON 预算围绕目标行收缩，每行最多 400 字符。查看 `start_line`、`end_line`、`truncated` 和 `clipped_lines` 判断实际范围 |

find、uvm、scripts 支持精确 `name`、任意位置的星号通配（问号与方括号保留字面含义）、精确 `scope`、`kind`、路径子串 `file`、大小写敏感的字面子串 `contains` 和 `limit/offset`。优先用名字或范围，避免全库模糊匹配。单次结果约限 14.5 KB，分页优先看 next_offset。由 Claude 负责综合分析。这些工具只返回静态证据。

### 查绑定和断言

对 `bind top check_t watch(.*);` 这样的语句，可在 `map` 或 `full` 用 `uvm(kind="bind_directive", name="top")`。`name` 是被绑定的作用域或实例路径，`target` 是检查器类型，`scope` 表示语句所在的设计单元，文件级语句可省略该字段。`detail` 保存有长度限制的原文线索。`find(kind="bind")` 仍然查询普通例化的端口连接。工具不推断 elaboration 后新增的实例。

在 `full` 用 `uvm(kind="assertion", scope="fifo")`。省略 `name` 才能一起查看无标签的 `assert property`，此类记录没有 `name` 字段。未命名的立即断言尚未收录。用 `snippet` 核对时钟、`disable iff`、条件宏和触发周期。

`signal` 返回空列表时先检查 `notes`。`No definition found` 表示索引里没有该模块定义，需核对拼写和输入范围。`No full connectivity` 表示还要补索引。即使两项提示都没有，空列表也不能证明信号无驱动。

## 证据边界

流式模式按行块读取，再按语句边界切分，记录稀疏字节偏移以加速文件尾部定位。长 begin、case、generate 可在适合的边界恢复上下文。无法可靠分开的连续区域超过 524,288 个词法单元或约 8 Mi 字符时，会跳到安全边界并记录问题。物理行超长时读取器允许补读约 4 MiB，仍无法找到换行会拒绝该文件。超大单个端口列表、巨型表达式、复杂宏及无法分割的验证类均有风险。先看 overview 的 issues 和具体警告。索引器报告零警告也不能证明源码全部识别。

驱动和条件是语法候选，包括同一基名的不同位、不同 generate 分支、赋值右边和条件中的标识符。上游遇到 always_ff、显式 posedge 或 negedge 事件、initial 时停止继续追右值。条件保留最近八层，复杂表达式会截断。`kind=guard` 返回带控制条件或事件的赋值记录。位置连接和 .* 只作提示。类名同名、宏展开、脚本变量传递、动态 factory override 与 config_db 优先级、时刻值都不能由这些静态事实确定。脚本中提及同名文件也不能证明来源。应用到关键问题时，按本次构建配置和实例，用编译展开、仿真日志或波形复核。

Ruby / Perl 脚本只做静态扫描。跨行语句上限为 24 行或 16,384 字符，超过 65,536 字符的单行只提取文件名线索。动态拼接、变量传播、元编程以及模板执行的结果需要再查构建日志。

详见 [测试与对照说明](VALIDATION.md)。

## 查库与结果解读

### 环境、客户端和命令行

在仓库根目录试用下列命令。仅 `index` 创建示例索引，`doctor` 不创建文件或注册服务。它检查 Python、SQLite、目录权限提示和平台锁接口是否可用。共享盘上的锁和真实写权限需要在目标环境验证。`--root` 会生成可建库的托管启动配置。省略它时输出预建库的只读服务配置。

```bash
DB="$HOME/rtl-lens-example-v09.db"
python3 -I -B lens.py doctor --profile lean --db "$DB" --client all
python3 -I -B lens.py index --db "$DB" --root example -f design.f --scripts scripts
python3 -I -B lens.py query --db "$DB" overview --json
python3 -I -B lens.py query --db "$DB" overview module=byte_stage
python3 -I -B lens.py query --db "$DB" overview file=rtl/stream_top.sv
python3 -I -B lens.py query --db "$DB" overview top=stream_top depth=3 format=markdown > tree.md
python3 -I -B lens.py query --db "$DB" find kind=port 'name=*ready*'
python3 -I -B lens.py query --db "$DB" search_file '{"text":["mid_ready","out_ready"],"contains":"rtl/"}'
python3 -I -B lens.py query --db "$DB" signal module=stream_top signal=in_ready depth=7 --json
python3 -I -B lens.py query --db "$DB" cycle_trace module=byte_stage signal=full_q
```

`--client` 支持 [claude](https://code.claude.com/docs/en/mcp)、[codex](https://developers.openai.com/codex/mcp/)、[cursor](https://cursor.com/docs/context/mcp)、[gemini](https://geminicli.com/docs/tools/mcp-server/) 和 `all`。输出使用当前解释器和脚本的绝对路径。配置只包含库路径及可选的根目录。使用清单、脚本目录或升档规则时，在客户端的 `args` 里追加与注册相同的参数，再核对 `index_status.selection`。需要 Claude Code 一键注册时继续用 `register_claude.py`。

`query` 不启动模型，支持 11 个只读服务工具及 `project_files`、`search_file`。参数可用单个 JSON 对象，也可用多个 `key=value`。布尔值写 `true`、`false`，普通字符串按字面保留。`--json` 输出单行 JSON，默认格式化。导出 Markdown 树时去掉 `--json`，重定向前请确认目标文件可覆盖。过期时保留 JSON 告警。

### 先看覆盖范围

| 入口 | 如何判断结果 |
|---|---|
| `overview()` | `coverage` 区分 HDL、已进入层次和已进入连线分析的文件，包含已选、跳过和遍历中遇到的未支持扩展名。目录重叠可能重复计数，未知后缀聚合上限 25 组。`unresolved_instances` 按 `map/full` 文本例化统计没有 module、interface、program 定义的类型、位置数和样例。外部 IP 和未生效分支也可能入选。 |
| `overview(module="...")` | 只有唯一定义时才聚合。`counts` 中参数包含 parameter 和 localparam。最多展示 6 个未求值表达式预览，用 `find(kind="parameter",scope="...")` 等查询其余内容。`always_blocks` 为 full 级的过程语句数，`initial` 不计。`null` 表示当前档位或旧库缺少记录。 |
| `domains` 与 `interfaces` | 模块卡片分别按名称取前 256 个驱动、端口，展示最多 6 个边沿事件表达式或方向相反的 valid/ready 对。复位和时钟角色、跨域正确性、完整总线协议均未验证。 |
| `overview(file="...")` | 精确相对路径，按源行分页列定义。类、方法、脚本的范围可能只含声明头。 |
| `overview(top="...")` | Markdown 按类型汇总文本层次。默认 2 层、20 条边，最多 10 层、40 条边。遇到缺失、歧义、复用、浅档位或长度限制时标注。 |
| 不带目标的 `signal` | `status` 可取 `missing_module`、`ambiguous_module`、`needs_full`、`unknown_direction`、`constant`、`port_only`、`no_drivers`、`no_readers` 或 `ok`。状态描述查询起点，缺少结果不代表电路中没有连接。`basis` 包含定义唯一性和跨端口方向依据。`constant` 只认单一直接字面量，不做常量传播。 |
| `wave_path` | 在 `wave_root` 类型对应的实例下面拼接候选相对路径。给出的路径指向赋值左值或子模块正式端口。遇到已识别的歧义、数组或 generate 时可能省略。先用实际波形层次核对。 |
| `uvm(test="my_test",view="topology")` | 从唯一的测试类沿继承链查到 uvm_test，最多 8 层。沿字面实例名、父对象为 this 的明确 create 站点展开，保留其他未知候选。 |
| `uvm(test="my_test",view="effective_type")` | 只考虑指定测试和基类的 override 记录，最多返回 16 处覆盖依据。结果含请求类型与候选，不能决定阶段顺序、条件是否成立或实例路径优先级。两种 test 视图都只能再传 `limit`。 |

### 新鲜度和自动刷新

查询结果的 `freshness` 用 `status`、`checked`、`scope` 表示本次核对。`verified` 仅表示范围内已核对的大小、修改时间匹配。`partial` 表示仍有未核对项，`unchecked` 表示没有核对，`stale` 表示已有过期依据。普通查询核对最多 8 份引用文件，含信号方向所依赖的定义。概览按已知路径抽查前 8 项。搜索核对本页实际读取的文件。若需要核对整个已知集合，在托管模式下按 `index_status(check=true)` 的 `freshness.next_offset` 翻页。

`serve --root ... --auto-refresh` 或 `register_claude.py --auto-refresh` 可选开启。默认关闭。收到数据查询时，服务最多每秒轮询 256 个已知文件或清单，按页轮转。发现变化时复用写锁启动增量刷新并返回任务状态，等就绪后重试。空库需先执行 `index_refresh`。空闲时无后台轮询。开启后查询可能更新本地缓存，工具元数据会反映这一点。只读服务不接受此选项。新路径仍需主动刷新才能发现。若同大小且保留时间戳，使用 `index_refresh(verify=true)` 重新计算哈希。

### MCP 客户端工作流

- [MCP 2025-06-18 及以后](https://modelcontextprotocol.io/specification/2025-06-18/server/tools)的成功工具调用同时返回 `content[0].text` 与等价的 `structuredContent`。单份紧凑结果最多 14,500 字节，整个 JSON-RPC 帧包含两份表示和转义开销。客户端只需取其一。较早协议保留文本返回。
- [提示词](https://modelcontextprotocol.io/specification/2025-06-18/server/prompts)按需获取。`diagnose` 接收 `symptom`，`connectivity` 接收 `module_and_signal`，`uvm_connections` 接收 `test_or_report`。不支持 prompts 的客户端可以使用随包的 [完整 Skill 目录](skills/rtl-lens/)。
- [资源](https://modelcontextprotocol.io/specification/2025-06-18/server/resources)提供 `rtl-lens://overview` 和 `rtl-lens://module/{name}`。模块名为普通标识符，遵循同一项目、读取预算、档位和任务状态限制。
- `search_file` 的 `text` 可为一个字面量或 1 到 8 个字面量的数组，每个最长 512 字符。每行只返回最靠左的一个命中，同位置按输入顺序取首个，数组查询以 `matched` 标出。`file` 只接受已索引的确切文件，目录用 `contains`。

### 可选安装包

离线 ZIP 解压即可使用。也可在开发机用 `python3 -m pip wheel --no-deps .` 构建 wheel，把它传入内网后在独立虚拟环境运行 `python3 -m pip install --no-index --no-deps ./rtl_lens-0.48.0-py3-none-any.whl`。命令入口为 `rtl-lens doctor`、`rtl-lens query`、`rtl-lens index`、`rtl-lens serve`、`rtl-lens monitor`、`rtl-lens pair`、`rtl-lens verdi-review`。wheel 内含 `FSDB.md` 和包含分项说明的 `skills/rtl-lens/`，不会自动注册 Skill。完整样例与自检请用仓库或 ZIP。服务继续使用本机 stdio，不监听网络端口。
