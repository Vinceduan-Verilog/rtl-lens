# 用源码缩小 FSDB 查询范围

## 0.48.0 自动查询

```json
{"name":"wave_read","arguments":{"module":"queue","signal":"payload","auto":true,"at":"120ns"}}
```

先从症状用 `debug_start` 找候选，再从同一模块的完整索引核实可能写错的寄存器或局部信号。候选的 `waveform.auto_call` 可以直接复用。只看源码仍用 `wave_plan`，不会访问波形。已确认局部信号时也可直接发上面的单个请求。手动路径和返回的 `next_call` 继续有效。

- **实例与选线**　`scope` 指定精确实例。未知时新版读者通过一次声明遍历匹配模块与局部信号，也可用 `prefix` 收窄范围。未给出类型信息的 SDK 或老助手只能反馈路径线索。核对 `auto.scope_basis` 和层级。多个候选、被截断或无目标均不自动读值。命中路径也不能证明所选工程与 FSDB 是同一修订。每个封存文件的自动声明查询最多缓存 32 条结果，每条最多 16 个路径，不缓存波形值。
- **时间**　可以给出 start/end，或用 `at` 指定十进制 tick 字符串或物理时刻。也可传入最多 4096 字符的 `symptom`。只有完全缺少观测时刻时才查已绑定文本日志尾部最多 64 KiB 的失败行。冲突或无法换算时停止。尾部不代表首次异常。重用时检查 `auto.window.basis`。没有足够单位时请给出 `at`，不要把日志计数或时长当成时刻。
- **短窗**　`span` 可给出总跨度，`period` 可提供周期。未提供这两项时，先以约 40 ns 试探。若选择了时钟，可额外只读该时钟的至多 48 次跳变。至少三个同极性沿且间隔相同才估计局部周期。按前三周期加 1 tick、后一周期选窗，按录制范围和最大跨度裁剪。周期只用于缩窗。时钟暂停、变频或跨域时核对实际边沿，不能从时间差还原不存在的拍。
- **证据**　`source.writer_excerpts` 和 `sampling_hint` 是有限的静态线索。`auto.requested` 是候选，`widths` 才是实际返回集合。优先保留目标、采样时钟和指定的条件，自动补至多三条邻接信号。用 `select` 精确指定子集。只在明确给出 `accept` 时判断传输，自动提示的条件不能当成已满足。确认 `through_tick`、`stops` 和 `recovery`。未覆盖的时间和信号一律保留未知。
- **复查**　在同一台机器上用 [verdi-review](dev/verdi_review.md) 直接读取，或复用原始 JSON。默认仅生成本地复查文件。只有显式 `--launch` 才启动 Verdi。文件身份检查使用本机文件元数据，不能替代波形内容哈希、版本和仿真来源核对。

## 受限读取与向量握手

严格版与 `--bounded-ports` 的行为保留。只在可信小型封存波形上使用可选的 `bash native/fsdb/build.sh --bounded-deps`，生成独立的 `rtl-lens-fsdb-deps`。此构建允许更复杂的物理映射。ID 上界、文件类型、文件大小、请求信号数、时间窗、真实数据句柄、子进程内存和总时限均须核对。延后核对仅针对非空普通文件 ≤64 MiB 且最大 ID ≤4096。加载后检查所选物理 ID 总数 ≤16。这是事后校验，不能预先限制 SDK 的读盘量或内部内存。

若 `--bounded-deps` 返回 `mapping_limit`，说明封存文件的最大 ID 超过 4096，某些信号还需要加载后映射，助手在真正加载前已经拒绝了它们。缩短时间窗不会改变这个条件。隐式选线只移除被点名的非必需项，再在原窗重读一次。阻塞的是推测时钟且没有明确要求采样时，只能给出不带握手结论的原始变化。被阻塞的目标、指定时钟、握手条件或指定列表不会被静默替换。实测范围以 widths 为准。若目标不可读，查相邻独立寄存器，或由操作者在相同激励下仅录相关层级。重新核对失败症状、时刻、关联 ID 和共同信号后再比较两次录波。

收到 `dependency_limit` 时，先缩小到目标、已选定的目标元素、时钟和采样条件。若仍超限，只有全自动路径且没有指定时钟、条件、选线或目标下标依赖时才会尝试只读原始目标。`raw_target_only` 不能证明时钟沿或握手。明确传入 select 时不自动删选项，只在存在可行子集时给出 retry。普通 load、超时、停录、不唯一或文件变化仍然拒绝读取。检查 recovery 和 widths，未出现在数据中的候选不能计为已核实。

向量传输选择真实声明的完整范围，如 `select=["clk","v[1:0]","r[1:0]"]`、`accept=["v[0]","r[0]"]`。方向和下标来自已选范围，不从位宽猜测。截断时只对已确认的前缀给出结论，下一窗口按相同选择从 through_tick 起算，确认 FSDB 未更新。

从失败现象开始，先找到可能写错的寄存器，再确认实例、时刻和最少需要的信号。只有 `wave_read` 请求信号值。默认每次最多 8 条信号，跨度不超过 1,000,000 tick。读取器必须能在加载前确认时间窗，失败就返回错误。没有全量转换或扩大窗口的后备路径。

**实验性功能。** 适用于 Linux x86-64 上已完成仿真的单个物理数字 FSDB。需要站点提供的 Verdi FsdbReader、C++17 编译器和匹配的运行环境。Python 服务保持标准库依赖。助手以源码交付。已在一套 VCS 和 Verdi V-2023.12-SP2 环境核验小型物理波形。目标站点的 SDK、路径、窗口和内存仍须实测。普通源码和日志查询不需要这些组件。

## 读取器选择

先按[站点验收](dev/fsdb/README.md)使用严格构建。部分物理文件在加载后才把输入端口映射到驱动 ID。若小样例在 `load` 阶段失败且已确认此特征，可显式构建独立的受限版。

```bash
READER=$(bash native/fsdb/build.sh --bounded-ports) || exit 1
```

传给 `--fsdb-reader` 的路径决定实际使用的实现。没有自动降级或全量加载。只有非空普通文件 ≤64 MiB、最大 ID 在 1 至 4096、显式添加成功且非计算信号时才允许延后核对。加载后检查实际选择数量、直接信号和每个延后端口的有效数据。超过边界的端口返回失败，普通直接映射信号仍走原有路径。详见[读取器约束](native/fsdb/README.md#bounded-ports)。

实时选窗使用 `wave_plan`、`wave_scopes` 和 `wave_read`。若需独立对照，可按[站点验收](dev/fsdb/README.md)用随包示例生成本地 Verdi CSV，再传给 `check_fsdb.py --verdi-csv`。

## 0.30.0 的整次读取时限

`wave_read` 默认给整次请求 60 秒，每个助手最多等待 30 秒。设置 `--fsdb-total-timeout` 调整总预算，设置 `--fsdb-timeout` 调整单次上限。两者独立，按剩余时间和单次上限中较短的时间等待。已有配置如果只提高了单次上限，整次仍受 60 秒默认预算约束。用 `wave_info` 检查 `total_timeout_s` 和 `timeout_s`。

从首次核对源码计划起，冷启动的时间元数据查询、批量读、数组元素发现、下标探测、恢复重读、复核源码和生成结果都消耗同一份预算。两处数组引用共享同一个下标信号时，仅在这次读取内复用其下标探测。每个新请求都会重新取样。

助手启动前和等待前都会检查剩余时间。整次耗尽返回 `FSDB total_timeout`，单次等待超时返回 `FSDB timeout`。服务停止自动重读，终止并回收尚在等待的助手进程组，舍弃未完成的结果。请先减少选中信号，显式指定已知数组元素或缩短时间窗。同步的进程创建、文件系统调用和进程回收可能推迟错误返回，客户端超时应留余量。单独的 `wave_info`、`wave_scopes` 仍按单次助手上限执行。

## 查询方式

从 0.25.0 之前的版本升级时，使用同一版本的 `native/fsdb/reader.cpp` 重新编译助手。旧助手没有 `elements` 元数据请求。沿用格式 7 的索引即可。

以队列在背压后重复输出为例。先从 `debug_start` 和 `signal` 找到候选寄存器。通过 `wave_plan` 看写使能和下标。组合节点自身没有时钟时，计划可从唯一可辨认的本地时序消费者补出 `sampling`。候选只覆盖有限的本地写入和一层消费者。遇到多个时钟或扫描不完整时，先核对具体写入和 `stops`。不要默认使用某个域的时钟。

以下是示意调用。请换成工程中真实的模块和实例，核实 `signals` 中有相应的本地名称。

```json
[
  {"name":"wave_plan","arguments":{"module":"queue","signal":"payload","scope":"tb.dut.q","start":"80ns","end":"120ns"}},
  {"name":"wave_scopes","arguments":{"scope":"tb.dut.q","signal":"payload"}},
  {"name":"wave_read","arguments":{"module":"queue","scope":"tb.dut.q","signal":"payload","select":["clk","valid","ready","slot","payload[3]"],"clock":"clk","edge":"posedge","accept":["valid","ready"],"start":"80ns","end":"120ns"}}
]
```

- `wave_scopes` 的 `scope` 模式只查精确实例，返回至多 16 个独立转储的数字下标元素和 `truncated`。只支持读路径语法内的名字。位选可能来自打包向量，声明本身不能证明数据活动。用 `prefix` 查实例时省略 `scope`。
- `indexed` 仅指示源码中的简单动态下标。读数组基名失败时，工具尝试在同一实例查找元素。每个基名自动取样至多两项。可用时优先选取同窗内已选下标信号的初值与前 16 次变化中出现的已知索引。`recovery` 标明取样、匹配和省略项。按事务取证时请显式读目标字并检查下标和握手，不能把样本当作整个数组。
- `wave_plan.next_call` 可以建议时钟与正向条件。手动模式使用 `wave_read.accept` 时必须同时指定 `clock`，只支持一个或多个 1 位高有效条件，时钟和条件都占信号配额。显式给出 `select` 时也要包括这些信号。只用 `clock` 则返回沿前与当时快照。
- 若 90 ns 沿前 `valid=1,ready=0`，该沿才看到 `ready=1`，则 `asserted_at` 列出 ready，`acceptance` 为 `not_accepted`。若 100 ns 沿前两者均高，100 ns 计为 `accepted`，即使此时已看到 valid 降低。X、Z、缺失初值或含糊时钟使该行判为 `unknown`。摘要统计仅覆盖实际返回的行。先检查复位、优先级、事务归属与窗口覆盖情况。时间戳不能确定模拟器的 NBA 调度先后。
- 每个选线组最多五轮批量读，其中至多一次由映射保护触发的缩减。全自动时还可有一次仅目标的降级组。按需附加同窗下标探测和声明查询。单次子进程仍受时间和内存上限约束。隐式选择可能舍弃非关键候选，返回中列出遗漏项。显式指定的精确数组元素不会换成其他元素。超时、停录、歧义和过期不会触发扩大范围读取。无效选项或越界窗口可返回第二个文本块 `retry`，检查后再发起调用。重试缩窗时应继续检查余下的时间段。

## 一次性准备

解压到受信任的长期工具目录，加载本站 Verdi 环境，在包根目录运行。`FSDB_READER_HOME` 可指向非标准布局中的 FsdbReader 目录。见[编译及兼容说明](native/fsdb/README.md)。

```bash
umask 077
TOOL=$(pwd -P)
python3 -IB selftest.py --all
READER=$(bash native/fsdb/build.sh) || exit 1
```

先按[小型仿真验收](dev/fsdb/README.md)生成 `capture.fsdb` 并运行 `dev/fsdb/check_fsdb.py`。验收必须能区分 15 ps 的写入、25 ps 的保持和 35 ps 的再次写入。检查工具列表、时间单位、向量位序、边界和截断后再接工程。

## 在 Claude Code 使用

以下示例把工具挂到当前项目的本地配置。将路径替换为实际值。先核对 `--dry-run` 打印的命令，去掉它再运行一次即可注册。已有同名服务时请换名字。每次启动都会使用所配路径，换仿真后也要核对文件和源码版本。

```bash
cd /path/to/project
DB="/local_scratch/$USER/rtl-lens/wave.db"
WAVE="/path/to/finished/run.fsdb"
python3 -IB "$TOOL/register_claude.py" --name rtl-wave --db "$DB" \
  -f sim/design.f --fsdb "$WAVE" --fsdb-reader "$READER" \
  --fsdb-mib 4096 --fsdb-max-signals 8 --fsdb-max-ticks 1000000 \
  --fsdb-timeout 30 --fsdb-total-timeout 60 --dry-run
```

也可由客户端直接启动以下 stdio 命令。托管模式的 `--root`、文件清单和筛选参数应与建库时相同。只读预建库去掉 `--root` 以及输入清单参数。手动 full 索引与托管索引请分开使用。

```bash
python3 -IB "$TOOL/lens.py" serve --db "$DB" --root "$PWD" -f sim/design.f \
  --fsdb "$WAVE" --fsdb-reader "$READER"
```

可以同时用 `--capture /path/to/events.jsonl` 接入日志，沿用 `transaction_at`、`transaction_chain` 等工具定位异常事务。FSDB 使用独立的四个工具，不自动把波形转成事务或写入日志快照。源码、日志和波形查询都在本机执行。客户端可将返回的片段发送到其配置的模型服务，请选用获准的内网端点。

可直接发给 Claude Code 的任务示例

> 用 rtl-wave 检查索引，必要时刷新并只加深相关模块。在背压解除后，第一次读回的数据偶尔重复，约在 1230 ns 报错。先从症状和现有日志找出最早可能出错的写入或消费位置，给出文件、行号和两个可区分的解释。先列信号计划，再查正确的实例，只读取能区分这两个解释的一小段波形。先看握手、时钟、写使能和槽号，再决定是否需要数据总线。区分首次异常、真正消费和最终报错，缺失的逐拍证据请指出来。

## 需要手动检查时的工具顺序

1. `debug_start(symptom=...)` 给出候选。结合 `signal`、`cycle_trace`、`fault_trace` 和 `snippet` 检查写入条件、下标、复位、保持与同沿竞争。候选排序只用于排查。若文件还在 units 或 map 档，先用 `index_focus` 升到 full。用 `index_status` 等待就绪。
2. `wave_plan` 输入模块名和局部信号，从本模块驱动语句与一层直接依赖选信号，返回依据、角色、源码行及省略原因。可用 `line` 聚焦某个写入。无需知道实例名，也不会启动 Reader。缺模块、定义重复、仅有端口或源码失效时，先修正索引或切到驱动模块。
3. `wave_scopes` 输入一个精确叶名，可加层级 `prefix`，最多给 16 个实例。它可能遍历整个层级树。用 `hierarchy` 和实际 testbench 核对实例，不能仅凭叶名相同就认定模块。路径已知时略过。`wave_info` 返回时间单位和可用的起止 tick，可能缺少边界。
4. `wave_read` 会重新核对源计划。只读取计划内信号及其具体元素。检查恢复说明和错误提示。可用 `select` 先看几个控制量。需要比较上游或另一个时钟域时，按对应实例另做计划，在相同物理时间范围分别检查两侧的接受条件、事务标识和载荷。

下面是内置例子的 MCP 参数，工具名见 `name`。已知实例和窗口时，把它们传给 `wave_plan` 可直接取 `next_call`。需要沿前和沿时数据时再添加 `clock`。

```json
[
  {"name":"wave_plan","arguments":{"module":"capture","signal":"q"}},
  {"name":"wave_scopes","arguments":{"signal":"q","prefix":"tb"}},
  {"name":"wave_info","arguments":{}},
  {"name":"wave_read","arguments":{"module":"capture","signal":"q","scope":"tb.dut","start":"10ps","end":"35ps","select":["q","clk","rst_n","en","data"],"clock":"clk","edge":"posedge"}}
]
```

手动建库后也可在命令行复核，`WAVE` 在下例中需指向示例仿真波形。以下索引仅包含示例文件。

```bash
EXAMPLE_DB=$(mktemp -d)/example.db
python3 -IB "$TOOL/lens.py" index --db "$EXAMPLE_DB" --mode full \
  --root "$TOOL/dev/fsdb" --source capture.sv
python3 -IB "$TOOL/lens.py" query --db "$EXAMPLE_DB" \
  --fsdb "$WAVE" --fsdb-reader "$READER" --json wave_read \
  module=capture signal=q scope=tb.dut start=10ps end=35ps clock=clk
```

## 读数边界

本分支保留 `clock` 已指定、`edge` 省略时使用 `posedge` 的约定。如果可信的 RTL 候选在同一时钟的下降沿采样，`edge_warning.correction` 会给出 `{"edge":"negedge"}`。核实实例、活动分支和采样语义后将它合入原调用。计划不完整或时钟不匹配时只提示核对。自动恢复和选网重试保持原采样沿。最好从第一次读取起就显式传入 `edge`。

仅处理文件中明确记录的停录信息。查询窗口触及停录区间时会拒绝读取。此前有过停录且仅在起点见到一条记录时，SDK 可能把更早的值移到起点，助手会把初值保守标成未知。可以在连续录制区间内把起点前移一个 tick 复查。虚拟 FSDB 的底层文件不会被逐个验证，部署时请明确选用单一物理文件。

- 起止时间使用字符串，`"2500"` 是原始 tick，`"2.5ns"` 是物理时间。精确换算后必须落在整数 tick 上。`initial` 是起点的最后值，`timeline` 只含起点之后、终点及以前的数据。要看起点上的边沿，请向前留一个 tick。缺失初值为 `null`，与真实 `x`、`z` 区分。
- 未指定时钟时，按 tick 列出跳变，同信号同刻多次变化保留先后。指定时钟时只采严格的二值边沿，默认为上升沿。`before` 是该时刻之前的值，`at` 是同刻最终记录值。时钟多次跳变或经过 X/Z 会单独标记 `ambiguous_clock`。FSDB 无法凭这些数据证明同一时间内的调度区、跨信号执行次序或真正消费，尤其要检查 NBA 和异步时钟。

指定时钟后，`clock_period` 仅统计返回时间线中相邻同极性严格边沿的间隔。`uniform` 表示至少两段等长，`single_interval` 只有一段，`period_ticks` 单位见 `time_unit`。`variable` 给出最大和最小间隔，门控或变频均可能导致差异。`insufficient_edges` 和 `ambiguous` 不给出固定周期。不能跨 `through_tick` 外推。
- `through_tick` 是全部选中网都未因截断丢失变化的最后 tick，仍需检查 `stops` 和未知值。若截断可能切开同一时刻，这一刻整组都省略。接续时从 `through_tick` 起读，适当增加 `changes` 或减少信号。如果 `initial_limit` 表示初值过大，请分组。空时间线只说明已覆盖窗口里没有符合条件的记录。
- 只支持普通标识符、数字下标和叶名末尾的完整向量范围。`q[3]` 会按 `q` 查源码，向波形请求 `q[3]` 本身。若只 dump 了完整向量，应明确改用 `q`。不展开宏、别名、generate 或动态下标，不解析虚拟多文件 FSDB。层级前缀、编译版本和 dump 范围须另行核实。

## 内存与性能

| 控制项 | 默认 | 范围和作用 |
| --- | --- | --- |
| `--fsdb-max-signals` | 8 | 1 到 16，含时钟。计划可用 `limit` 多列候选，读数时须用 `select` 收窄 |
| `--fsdb-max-ticks` | 1000000 | 约束 `end - start`。时标 1 ps 时为 1 µs，1 fs 时为 1 ns |
| `--fsdb-mib` | 4096 | 128 到 65536 MiB，单个 Linux 读取进程的虚拟地址空间上限 |
| `--fsdb-timeout` | 30 | 每次启动助手 1 到 300 秒。冷查询可能先取一次元数据 |
| `--fsdb-total-timeout` | 60 | 每次 `wave_read` 总预算 1 到 300 秒，所有助手和恢复步骤共用 |
| `changes` | 32 | 每信号 1 到 256 条。每条网最多 4096 位，助手总输出小于 8 MiB，MCP 单份结果最多 14500 字节 |

助手在独立进程内按 ID 选择信号，设置并检查视窗后才能加载值。超时、设窗失败、停录区间或输入变化都不会触发更大范围的重试。进程退出释放 SDK 状态，仅在会话中保留时间元数据。MCP 无法传入任意文件名、命令或动态库。仅绑定受信任、已关闭、不再被替换的波形与可执行文件。读取前后复核身份无法替代只读目录或不可变快照。

**地址空间上限不能预测实际峰值。** SDK 可能遍历全部层级、创建导航数据库、读取整个写盘批次，或映射比可用地址空间更大的文件。小窗也可能失败。对 110 GB 作业，先用站点调度器或 cgroup 限制整组进程，再从 2 到 4 条控制信号、几十拍开始。记录冷开销、重复查询、子进程峰值和作业总内存，分别改变窗口和信号数。确认有余量后再调整设置。切勿把所有作业额度分给 Reader。

## 参考实现

参考了加载前选择 ID 和设置视窗的调用顺序，以及区分时钟沿前值和该时刻最终值的采样规则。[wavegrep](https://github.com/shravya-juluru/wavegrep/blob/7ee20656db4b6c44788eba46def86c7db81c2bad/fsdb_query.cpp#L959-L982) · [WavePeek](https://github.com/kleverhq/wavepeek/blob/6da68f3ab4ba583200d8cccd0398d4a2db3b3f57/skills/wavepeek/references/sampling.md#L64-L83)

使用时还需留意仅限制输出条数或转换选项仍可能产生较大读取量。[Tencent wave-mcp 的 FSDB 说明](https://github.com/Tencent/wave-mcp/blob/main/docs/FSDB_GUIDE.md)
