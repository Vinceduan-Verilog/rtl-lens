# EdgeWeave · 沿迹

**在 Claude Code 里读大型 Verilog / SystemVerilog 工程，沿实例追信号，查看 UVM 连接。**

[English](README.en.md) · [使用指南与全部工具](GUIDE.md) · [性能测试与复现](VALIDATION.md) · [示例工程](example/)

EdgeWeave 是一个本地 MCP 服务器。它把模块、例化、赋值和 UVM 调用记入 SQLite，让 AI 按问题查找相关的文件、行号和源码片段。生成代码特别多时，可以先只记录模块位置，等需要追线时再解析相关文件的端口连接。

**Python 3.8+ · 仅用标准库 · stdio 通信 · 无需 GPU、向量数据库或仿真器**

## 0.45.1 开发分支的复核修正

仅本分支提供以下补充，v0.45.0 离线包保持原样。合查使用 `snippet(..., windows=[...], cap_context=true)` 可把 25–512 行的上下文裁到每侧 24 行。默认严格校验。核对 `context_adjustments` 和截断状态。逐拍表里的 `same_time_lines` 只指向同一采样时刻的独立记录。`cdc_identity.routes` 分列多条候选路径，仍需按实例与载荷逐条确认。

对 `|=>` 的跨拍增量，`live_delta_gate` 提醒核对条件所用的时刻。用两笔身份不同的相邻事务验证。建议在断言围栏首行用 `// generate: rows[i].cols[j]` 指明循环。编译器在已有的唯一匹配位置重试一次，保留模块末尾的原始失败。仅当所有断言都静态通过且没有警告时标记 `binding_scope_only`。若有 `binding_scope_warnings`，请继续核查位宽和符号。

## 0.45.0 少翻文件，逐沿核对，再编译断言

先给 `debug_start` 原始症状并带上 `excerpts=true`。已知坐标时，`snippet` 一次可合查八处跨文件代码。文本日志的 `trace_events(timeline=true)` 会在有余量时附逐拍表，也可单独按区间或行号取表。每行保留采样相位和独立接口门控，待核证据有单独标记。

[验证 Skill](skills/rtl-lens/SKILL.md) 和 MCP 请配套升级。核心仍只需 Python 标准库。可选 `pyslang` 11 能在已索引模块内静态编译答卷的 SVA。编译、健康仿真与故障首报分别判定。短时复核保留实质矛盾，减少只为补充候选线索而重写长稿的请求。[上手示例与边界](GUIDE.md#evidence-045) · [本地实测入口](VALIDATION.md#evidence-check)

合入 0.44.1 的大扇出查询优化、截断提示、检查任务调用点排序、时钟与生成块预检和日志时刻核对。[旧库升级](GUIDE.md#after-044) · [大扇出复现](VALIDATION.md#fanout-check)

## 0.44.0 从等待中的状态变化追到实际比较

[芯片验证 Skill](skills/rtl-lens/SKILL.md) 和 MCP 请配套更新。先看时间线标出的阻塞、回绕和独立接口采样，再对照检查任务的实参与默认值。复测可按帧验算首尾地址、掩码、重叠和保护字节。修订时会提示可能丢失的沿前时刻。合入 0.43.1 的条件数组更新、参数及引用修复。[使用示例和限制](GUIDE.md#review-044)

## 0.43.0 核对同一事务在下一拍读的是哪个元素

[芯片验证 Skill](skills/rtl-lens/SKILL.md) 新增紧凑时间线和单次答卷复核流程。数组选择器换槽时，即使两次读值相同，也会单独报告选址变化。缺少初始状态、采样边沿或复位证据时，工具会列出需要补采的信号和位置。合入 0.42.1 的局部参考式检查，并增加负偏移、进位和混合位宽的合成反例。请一并更新 Skill 和 MCP。[示例与适用范围](GUIDE.md#review-043)

## 0.42.0 核对字段归属、首次违例和修订

[芯片验证 Skill](skills/rtl-lens/SKILL.md) 会引导客户端合并读取日志、核实寄存器译码，并把断言的前件、后件检查与最终失败分开。检查修订时可发现新增换算错误，提示被删去的握手和数值变化。请配套更新 Skill 和 MCP。[示例与证据边界](GUIDE.md#review-042)

## 0.41.0 用 Skill 引导芯片验证

[配套 Skill](skills/rtl-lens/SKILL.md) 让 Claude Code 从异常现象追到检查器和实际消费沿，再提出可证伪的复测。新增写入方案的帧首地址与字节选通核算、断言前件和检查沿辨别、修订前后数值与日志引用核对。升级时请一并更新 Skill。在项目中加载后，输入 `/rtl-lens 写入总量正确，第二帧起始字节错误` 即可开始。[使用方法和适用条件](GUIDE.md#review-041)

## 0.40.0 核对跨域归属、首个异常和局部修改

读侧在握手前就能看到数据。用 `transaction_chain` 的 `answer_review` 对照 FIFO 两端的指针、完整载荷和状态更新，回查更早的异常候选。用索引核实寄存器字段位置和数组物理下标。可在内存中按原稿行号局部改写并重新检查，或让 Claude Code 的 Stop 钩子只提示优先修订的位置。[示例和限制](GUIDE.md#review-040)

## 0.39.0 检查修订、信号和宽字段

用同一份日志和首稿复核终稿时，检查器位置丢失、比较条件改变或某个已引用字段改值会留下复核提示。若断言使用了监视器标签，可用工程索引定位候选端口和连接行。打包值支持按明确位宽逐段重算。

Claude Code 的 Stop 钩子可设 `--review-seconds 120`，在时间紧张时减少补查和重写。它只给出建议，模型生成仍可能超时。[用法与限制](GUIDE.md#review-039)

## 0.38.0 合法并发与最终检查器

当断言要求每个完成者都属于当前任务时，工具可以固定一笔假设合法的非成员完成，比较下一拍状态保持和误改两种情况。若两种情况都报错，先核实并发是否合法，再决定是否改查状态变化。

`debug_start` 和带草稿的 `answer_review` 可返回测试平台的候选比较、失败行及调用位置。Stop 支持指定已有索引和剩余调用数。预算耗尽时，明确冲突和并发风险仍可要求一次只用已有证据的修订。

[用例与适用边界](GUIDE.md#review-038) · [回归方法](VALIDATION.md#checks-038)

## 0.37.0 核对字段归属与断言失败时刻

提交草稿和采样日志后，工具会区分内部接纳与总线握手，回看输出变化前的多级预计算，并用沿前采样核对断言何时触发、何时检查。指定读解码模块后，还能复核部分寄存器字段归属。缺少解码依据或连续时钟采样时会标出待查项。

[六行日志示例](GUIDE.md#review-037) · [回归方法](VALIDATION.md#checks-037)

## 0.36.0 保留已核实的证据

修订时可同时提交首稿和修订稿。工具会指出新出现的冲突、丢失的匹配字段和变动的候选断言。跨时钟域读口按时钟沿列出数据、门控和接纳结果。代码块、正文和行内备选断言分别检查，不能验证的项单列。

每条 MCP 连接默认建议 20 次工具调用。用 `--call-budget 0` 关闭这项提醒，显式加 `--hard-call-limit` 才会拒绝超出的调用。[示例与边界](GUIDE.md#review-036) · [回归方法](VALIDATION.md#checks-036)

## 0.35.0 复查异常起点、并发完成与寄存器地址

反查范围过窄时，`answer_review.first` 会在当前采样窗口内查找同一任务更早的异常候选。针对要求完成者必须属于当前任务的断言，工具会尝试构造成员与非成员两组样本。用 `register_module` 核实寄存器地址，修订时同时提交 `previous_draft` 和 `draft`，查看新增冲突及删掉的证据。

[调用示例和限制](GUIDE.md#review-035) · [复现与验证](VALIDATION.md#checks-035)

## 0.34.0 从异常采样回看事务

用 `answer_review.first` 复查窗口内更早的不符值，使用 `segments.visibility` 分清读口显示、阻塞和实际接纳。打包字段会按日志中的完整数值核对。可选的 Claude Code Stop 钩子会针对未解决的问题要求一次修订，并检查修订后的全文。

[示例与配置](GUIDE.md#review-034) · [验证方法](VALIDATION.md#checks-034)

## 0.33.0 逐段追踪并复核最终答卷

从一条异常采样出发，用 `transaction_chain.answer_review` 查找漏掉的握手、等待、状态更新和软件读回。用 `scope.active` 检查断言在任务空闲时是否仍可能触发。部分超长调用会拆批，请执行返回的 `argument_repair.next_calls`。交卷后可用 `lens.py review-answer` 检查实际文本，或在 Claude Code 项目中按需接入 Stop 钩子。

[使用和限制](GUIDE.md#review-033) · [验证方法](VALIDATION.md#checks-033)

## 0.32.0 补全断言输入，逐项查漏

向 `transaction_chain` 的 `answer_review` 提交主断言、健康样本和目标模块。工具会从小文件的静态声明中补齐可确定的位宽与常量，列出缺失输入，尝试构造可回放的反例。合成样例需要先核实协议是否合法。草稿中的移位、掩码和寄存器切片可一并检查，漏掉的等待拍会附带日志复查建议。

[按示例试用](GUIDE.md#review-032) · [验证范围](VALIDATION.md#checks-032)

## 0.31.0 检查断言和最终答复

RTL Lens 从这个版本起改名为 EdgeWeave（沿迹）。安装 wheel 后可以使用 `edgeweave` 或 `rtl-lens`。包名、MCP 服务名、技能名、离线文件名和已有索引格式保持兼容。原配置只需升级并重启 MCP 服务。

一条断言能抓住故障，健康设计会不会也报错？把准备提交的主断言和一个合法触发样例交给 `transaction_chain(answer_review=...)`。它会提示混合位宽风险、空触发和具体反例，还会对照真实草稿，找出漏写的握手、算错的常量和相互矛盾的求值时刻。只支持有限的二态表达式，完整断言仍需仿真验证。

调试入口也改进了中英文故障描述的识别。对“只有低字节正确”保留失败上下文，普通读零不再直接提高移位逻辑的优先级。

[运行两个反例](GUIDE.md#submission-031) · [检查范围和复现](VALIDATION.md)

## 0.30.0 核对时钟和复位边界

断言写了“下一拍”，日志晚 1 ps 打印的状态算哪一拍？`transaction_chain(answer_review=...)` 现在用同一作用域的沿前记录核对周期。遇到计数冲突、时钟间隔不符或复位打断，会停止推导该次失败时刻。用 `period_check` 区分计数证据和仅与稀疏日志相容的假设。

日志末行只写出半个时间戳时，最后一个可能受影响的时间组保留为待复核。FSDB 的 `wave_read` 默认整次 60 秒，单次助手仍为 30 秒。可用 `--fsdb-total-timeout` 调整总预算。

[三行日志复现](GUIDE.md#clock-review-030) · [FSDB 资源与限制](FSDB.md) · [VCD 窗口及截断限制](GUIDE.md#vcd-budget)

## 0.29.0 从异常行回查 FIFO，逐通道核对握手

同一时刻 B 通道握手，AW 通道仍在等待。把两者都写成“已接收”会怎样？附加日志后向 `transaction_chain` 单独提交 `answer_review`。用 `channels` 分开核对两条通道，用 `anchor` 从指定的异常消费沿或沿后状态回查 FIFO 写入与等待记录。

把准备交稿的 Markdown 表格放进 `draft`，按日志行号核对时间和字段值。用 `assertion` 提交单时钟断言的前件采样行、蕴含运算符和已知周期，推算后件检查时刻。是否真的报错仍要看仿真记录。[用七行虚构日志复现四项检查](GUIDE.md#answer-review-029)

## 0.28.0 在作答前复核数字和日志引用

第 2 行读到 `0x1c`，就能说消费者已接收吗？附加文本或 JSONL 日志后，模型可在交稿前单独调用 `transaction_chain(answer_review={...})`，核对草稿中的位号、进制和时间换算，再按物理行号检查握手、采样值和遗漏的证据。[用三行日志复现](GUIDE.md#answer-review)

EdgeWeave 无法截获 API 的最终输出。模型需要主动提交草稿。即使没有发现冲突，`review_required` 仍提醒模型对照原始记录审阅结论，改写后再检查受影响的说法。

## 0.27.0 从跨域握手追到失败检查

“写入正常，软件回读寄存器却全是零。”把原句交给 `debug_start`，先查写使能和读选择，再用 `final_checks.sites` 核对可能触发报错的条件。跨页回绕、归还后额度未恢复等描述也会影响候选排序。

附加未配置映射的普通文本日志后，用无筛选的 `trace_events(tail=true)` 查看 `capture_review`。若有 `sampled_cdc`，按写入、等待读取、实际消费分开核对。无事件标签的纯键值行可在 `transaction_chain(self_check=[...])` 中用 `event="@fields"`。数值冲突看 `numeric_diff` 的差异位。[三行日志示例与触发条件](GUIDE.md#sampled-cdc)

## 0.26.0 从中文描述定位异常写入

例如“计数器停滞，错误地址都正常”。`debug_start` 会降低正常背景对排序的干扰，并优先在指定文件内查同名信号。跨文件 `search_file` 翻页请回传 `search_id`。日志末行可疑、时间来源不确定、复位覆盖同刻事件时，先核对证据再判断故障。沿用格式 7 源码库，刷新后启用分页校验，旧事务快照需重新生成。

[使用方法](GUIDE.md) · [回归样例和性能范围](VALIDATION.md) · [Claude Code 与 Codex 的使用指引](skills/rtl-lens/SKILL.md)

## 0.25.0 从异常现象查到实际握手

`wave_plan` 可从组合信号找同模块下游寄存器，给出可核对的采样沿和动态下标。`wave_scopes` 传 `scope` 与数组基名可列出已转储的元素。`wave_read` 在短窗口内按需补查，返回 `recovery` 或可重试参数。用 `clock` 和 `accept=["valid","ready"]` 区分请求刚出现与真正握手。升级时请用本站 SDK 重新编译读取助手。[示例与限制](FSDB.md)

## 0.24.0 从可疑 RTL 写入查一小段 FSDB

不知道信号名时，先用 `debug_start` 从现象找候选。`wave_plan` 根据局部赋值选出时钟、复位、使能、下标和数据。确认实例后，`wave_read` 仅请求所选信号与时间窗，可返回逐次变化或时钟沿前后值。默认每次最多 8 条信号，独立读取进程限制在 4096 MiB 虚拟地址空间。时钟也按窗口读。

这是可选的实验功能。需要在 Linux 上用本站 Verdi FsdbReader 编译助手，普通索引和日志查询仍然只用 Python 标准库。当前已验证模拟接口，实际 SDK 和大波形内存需要在目标机核验。[安装、Claude Code 配置与边界](FSDB.md) · [小型仿真验收](dev/fsdb/README.md)

## 0.23.0 生成事务断言，核对逐拍证据

当设备已经把占用位清零，依赖这一个位的断言可能漏掉重复分配。`transaction_chain(monitor={})` 会生成独立的 SystemVerilog 计数器和断言。把接受和最终退役的信号接入后，可以同时检查选槽、接受和合法同沿复用。没有索引或日志时也可以用 `python3 -IB lens.py monitor` 输出模板。

对一条拟议的传播链，先从 `trace_events` 取物理行号，再用 `transaction_chain(self_check=[...])` 核对时刻、握手、相邻事务身份和载荷。缺少跨域证据会保留疑点。用 `python3 -IB dev/ownership/check_path.py` 在本地跑四种结果。[接线、示例和判断边界](GUIDE.md#transaction-checks)

## 0.22.0 从第一笔异常追到终止握手

配置 `--capture` 和 `--chain-map` 后，索引就绪时的 `index_status` 会给出可以直接执行的 `capture.next_call`。从 `transaction_chain(review=true)` 查第一笔异常、实际消费和跨时钟域样本，再用 `transaction_chain(check=true)` 检查所有已记账事务。普通 `overview()` 也会在空间允许时附上候选链。

遇到首错已锁存、软件却过了很多拍才读到错误的情况，可以查看 `terminal_control`。它列出首错捕获、排空条件、仲裁和 FIFO 写使能的候选源码，区分直接采样与推断。无筛选的尾页为早期异常保留空间。需要更多原始行时，用具体时间或关键词过滤。[使用方法和限制](GUIDE.md#terminal-control)

## 0.21.0 从采样核对因果链

> 检查第一笔有风险的选槽是否真的引发交叠。把被选中请求的重放、自己的返回、消费者握手、状态更新和软件读数分开。哪些有日志支持，哪些还要查 RTL？

附加采样日志后，从现有 `transaction_chain` 工具选择两种查询。

| 需求 | 参数 | 重点看 |
|---|---|---|
| 检查某笔异常从哪里开始，哪一步缺证据 | `{"review":true}` | `scan_examples_only`、`selected`、`clock_samples`、`completeness` |
| 验证拟提交的时间或数值 | `{"review":true,"claims":{"consume_time":"22"}}` | `proof.claims` 中哪些矛盾或未知，`untested_times` 中还有哪些未核对 |
| 检查所有已记账请求，有多少反例 | `{"check":true}` | 六条规则的触发、违例、未知及首个反例 |

`review` 依据事件映射，消费和跨时钟阶段需要对应的采样。`check` 使用已记账的请求和拍序，能把同槽的不同请求分开。它不会运行任意 SystemVerilog 代码。见[可复现实例](GUIDE.md#chain-review)。

头文件新增 `macro_ref`、`config_define`、`type_ref`，可以从宏调用查定义位置，查看清单配置，并区分有多个同名候选的类型。升级后重新启动服务并刷新索引，旧格式 7 库首次刷新会补扫 HDL。旧事务快照缺少新计数，重新扫描后才能复用。

## 0.20.0 从头文件查类型、枚举和宏

> 帮我找 `pkt_t` 的定义、状态枚举 `WAIT_RSP` 属于哪个类型，再找出哪些文件引用了这个头文件。回答时给出原始路径和行号。

默认 `units` 模式会沿字面路径的 `include` 查找项目内的 `.svh` 和 `.vh`。支持嵌套引用、`-I`、`+incdir+`，无须把每个头文件列进 `.f`。用 `overview(file="inc/types.svh")` 看声明和宏预览，用 `find(kind="enum_member", name="WAIT_RSP")` 查所属类型。升级后重启服务并执行一次 `index_refresh`。已有格式 7 索引可继续用，首次刷新会重扫旧的 `units` 文件和头文件。

声明保留原始文件和行号。条件编译各分支都可能出现，不展开宏，也不把独立头文件的声明自动归入包含方。详见[头文件示例和边界](GUIDE.md#svh)。

## 0.19.0 从请求复用追到软件读数

> 设备返回的数据都正常，软件最后却读到了错误位。请找出第一笔真正交叠的请求、错误数据被接收的时刻，以及软件看到错误之前各级发生了什么。标出缺少采样的地方。

`transaction_chain` 现在分开列出危险选槽和真正的握手交叠。它把同一时刻的读、退役和返回放在一起，帮助核对非阻塞赋值的生效顺序。提供带域名、采样阶段和事务标签的跨时钟记录后，还能核对返回 FIFO、状态位图和软件读取。

[随包样例](dev/ownership/crossing.txt)中，23 ns 发生处理级更新，34 ns 目标域取出事件，同沿轮询仍看到旧忙位，40 ns 才读到错误位。[复现步骤和格式](GUIDE.md#从所有权追到软件读数)包含无真实采样时的判断边界。沿用格式 7 索引和原有工具名。

## 0.18.1 从异常现象查到具体请求

0.18.1 支持用 `accept_line` 和 `accept_time` 简写本笔请求的接受行和时间。模型拼错字段时会收到纠正提示。0.18.0 的完整字段名继续有效。

> 同一批数据偶尔读到旧值，总线响应正常。请找出是哪笔请求出了问题，列出支持和反驳这个判断的记录。

绑定文本或 JSONL 采样和 `--chain-map` 后，模型从 `debug_start` 或 `trace_events(tail=true)` 入手，也可以看到一条候选事务链。小日志会直接给出关键时刻。超过 1 MiB 的日志首次需要显式调用 `transaction_chain`。每次仍受扫描和响应大小限制。

同一个 ID 可以重复使用。用 `transaction_chain` 的 `claims` 核对接受行、地址和消费时刻，逐项查看支持、矛盾或未知。[随包示例](GUIDE.md#核对事务身份和时刻)故意填错一条接受行，演示如何发现串单。数据库仍为格式 7，无需重建。

## 0.17.0 沿事务追到真正的消费时刻

当总线返回正常而下游收到旧值，可以直接从 `transaction_chain()` 开始。模型无需提前知道信号名。工具按事务对齐请求、先前返回、重放和本笔返回。提供消费者事件映射后，还能核对下游握手、处理结果和错误报告。

> 数据偶尔不对，但总线响应都正常。请用 EdgeWeave 找到异常事务，区分数据读出和实际接收的时刻，指出哪一步有采样证据，哪一步需要回到 RTL 验证。给出能抓住第一次错误的断言，并检查合法的同拍释放。

[随包示例](dev/ownership/README.md#follow-a-replay-to-its-consumer)中，20 ns 读出旧值，21 ns 正确数据返回，22 ns 消费者接收旧值，24 ns 错误可见。只看到槽位退役时，工具会保留消费证据缺口。使用已完成的文本或 JSONL 采样，按需配置 `--event-map` 和 `--chain-map`。原有 schema 7 索引可继续使用。[使用方法](GUIDE.md#沿事务追踪消费与报错) · [性能与边界](dev/chain_bench.md)

## 0.16.0 从异常时间找到相关事务

只知道报错时刻，也能让 Claude Code 先找出相关事务。启动服务时用 `--capture` 指定写完的文本或 JSONL 日志。若希望下次启动接着查，加上 `--snapshot-dir` 和一个仅自己可访问的本地目录。默认只用内存。沿用 schema 7，升级后重启服务即可。

> 在 22 ns 第一次读到错误数据。请调用 transaction_at(time="22")，按 next_call 继续到有结果。优先检查报错前已经退役且重放值与返回值不同的事务。回查原始行，区分先前写入、实际重放和下游消费，并指出还缺什么证据。

[随包样例](dev/ownership/README.md#start-with-the-failure-time)中，工具把 22 ns 的退役关联到 20 ns 的重放和 21 ns 的返回。距离最近的事件未必是根因。首次使用仍需从头建立事务状态。详见[启用快照与按时间查询](GUIDE.md#从异常时间定位事务)和[跨进程基准](dev/checkpoint_bench.md)。

## 0.15.0 分段追踪超大仿真日志

当一笔事务的请求和返回相隔几十万行时，`transaction_trace` 现在可以接着上一段扫描。跨段保留在途事务、各拍数据和未结束的采样沿。重复查询与常用分类分页可复用结果。看到早重放时，模型可以直接跳回原始行，在附近检查断言。

在 Claude Code 中可这样提问。

> 从已挂载的仿真日志追踪第一笔错误数据。先确认采样字段，再调用 transaction_trace。按顶层 next_call 继续扫描，直到 scan.complete 或遇到无法继续的缺口。计数是累计值。用 witness.next_call 回到原始证据，核对真正的写入和消费时刻。说明还有哪些记录没覆盖。

每段最多 8 MiB 或 120,000 行，默认每次一段。游标仅在当前 MCP 连接内有效，日志变动后需重新绑定。CLI 可用 `--scan-all` 在同一进程扫完。沿用 schema 7，更新并重启服务即可。见[续扫说明](GUIDE.md#分段扫描大日志)和[可复现基准](dev/transaction_bench.md)。

## 0.14.0 跨周期追踪同一槽位的多笔事务

当模型只知道“返回都正常，消费者却读到旧数据”时，可先用 `trace_events` 看采样字段，再用 `transaction_trace` 从日志开头重建每笔请求的占用期。它按完整 ID 匹配返回，按流内顺序匹配重放和退役，按物理槽判断交叠。即使 RTL 的忙位提前清零，也会保留未退役的请求。

在[可运行示例](dev/ownership/README.md)中，槽 2 在 16 ns 退役一笔，仍有一笔在用。17 ns 忙位为 0，分配器再次选中它。20 ns 消费者读到 `0x7b`，21 ns 这笔请求才返回 `0x42`。看 `witness.timeline` 可逐条回查原始行。只看到重放还没有看到对应返回时，结论保留为待确认。

- 用 `--capture` 显式附加从空闲状态开始的单时钟文本或 JSONL 日志。已有字段可用 [`--event-map`](dev/ownership/fields.map) 映射。默认不读取日志。连接远程模型时，客户端可能将查询到的记录发给模型提供商。
- 先检查 `partial`、`issues` 和通道覆盖。数据相等只能作为来源线索，仍需核对实际写入和下游消费。VCD 只提供变化查询。
- 可沿用 0.7.0 至 0.13.0 的 schema 7 索引。升级后重启服务，显式限制工具的客户端按需放行 `transaction_trace`。详见[测试记录](VALIDATION.md)。

## 0.13.0 用实测记录核对断言

- 对能识别的资源分配逻辑，`cycle_trace`、`debug_start` 和 `snippet` 可以给出带行号的 SystemVerilog 断言候选。检查分配时所选的资源，允许同一拍真正释放的编号被复用。
- 默认不接触运行记录。用 `--capture` 显式指定一个已完成的 VCD、文本日志或 JSONL，模型可通过 `trace_events` 按时间和信号查记录。文本和 JSONL 还能用 `assertion_check` 对同一行的采样值统计反例、未知值和触发次数。
- [四槽示例](GUIDE.md#用运行记录核对断言)展示同拍复用和错误选槽的区别。沿用 0.7.0 到 0.12.0 的 schema 7 索引，更新后重启 MCP 即可。显式限制工具的客户端需按需放行新增工具。

## 0.12.0 核对错误传播路径

- **只有报错现象**时，`debug_start` 和 `snippet` 可附上 `fault_hint`，列出可能写入同一个状态寄存器的不同分支。应先区分首个错误数据和下游报错，再查能区分这些分支的条件。
- **知道状态信号**时，`fault_trace` 返回各处写入、条件优先级、局部常量和上游组合表达式。若波形或日志记录了该信号的值，可用 `observed` 比较编码。多个分支写同一码时会保留多个候选。
- 直连别名现在单独提示，还需核对位宽和符号。复用 0.7.0 至 0.11.0 的 schema 7 索引，重启服务后在客户端工具白名单中加入 `fault_trace`。见[可运行的告警示例](GUIDE.md#核对错误传播路径)和[验证记录](VALIDATION.md)。

## 0.11.0 跨周期状态追踪

- **只知道现象时**，`debug_start` 会检查队列释放和空闲位图的下标是否一致。若发现可疑组合，会在 `cycle_hint` 给出两处写入、条件和相关源码行，供模型逐项核对。
- **知道信号名时**，用 `cycle_trace(module="byte_stage", signal="full_q")` 查看寄存器在哪个沿采样、受什么条件控制，以及数据和下标从哪里来。先把目标文件提升到 `full`。静态路径可能包含停顿或未触发的分支，仍需用波形验证。
- 复用 0.7.0 至 0.10.0 的 schema 7 索引。替换代码并重启 MCP，若客户端限制工具列表，加入 `cycle_trace`。详见[操作说明](GUIDE.md#跨周期追踪)和[测试边界](VALIDATION.md)。

## 0.10.0 功能回顾

- **从首个错误字节找线索。** 例如“写入总数正确，但未对齐搬运后局部变零”。`debug_start` 会在已采样的赋值中优先核对移位前切片、拼接和余量更新。跨块错位和队列停滞也会检查地址步进和有条件的掩码清除。
- **核对位宽。** `snippet` 可附上 `width_hint`，指出切片和右移发生的行、可直接读出的位宽及邻近计算。提示只用本次返回的完整行。确认被截掉的位确实有效，才能解释故障。
- **及时给出首选解释。** 同一 stdio 连接在 `debug_start` 后按查询次数提供 `debug_checkpoint`。提示模型核对触发条件、首个偏差和反例，证据不足时指出缺口。`--debug-budget 0` 可关闭。常见参数错误还会给出可供检查的重试参数。
- 已有 0.7.0 至 0.9.0 的 schema 7 索引可复用。替换代码并重启 MCP 即可，该版托管模式为 15 个工具。详见[操作和限制](GUIDE.md#从首个异常收敛到一个可验证的解释)及[复测](VALIDATION.md)。

## 0.9.0 功能回顾

- **从现象找到写入语句。** `debug_start` 将中文或英文描述与局部表达式、门控条件一起比较，区分计数器装载与递增、掩码生成、片段拼接、缓存更新和状态选择。可以直接问“通道 5 连续收到两帧，为什么累计值只加了一次？”
- **核对同一信号的不同分支。** 把候选的 `other_write_lines` 传给 `snippet` 的 `also`，一次检查复位、装载和正常写入。级间连线也会提示同一网络的其他具名绑定行。重名定义不会合并这些行。
- **大型模块检索。** 从现有 SQLite 索引抽取信号名，补查名字中间的关键词、明确的通道或队列编号及对应写入点。`coverage` 说明采样范围。0.7.0、0.8.0 的数据库可直接使用，更新代码、重启 MCP 即可。
- 在 12 道新题中，前三项找到目标信号的题数从 0 增到 6，精确到指定写入行的题数从 0 增到 3。仍需复核其他写入条件。详见[独立评测与开发回归](VALIDATION.md#090-检索评测)和[排查步骤](GUIDE.md#核对大型模块中的写入点)。

## 0.8.0 功能回顾

- 只描述现象时，`debug_start` 把候选测试任务、检查行、UVM 连接和 RTL 更新点放在一起。遇到错误地址等延迟上报的值，可沿 `rhs_update` 先核对当初保存了什么。提供起始地址、长度和每拍字节数后，还能核算 4 KiB 边界。
- 已知两个端点时，`signal` 可以一次查一条跨实例组合路径。对示例工程调用 `signal(module="stream_top", signal="in_ready", to_signal="out_ready", depth=8, limit=40)`，六步经过 `u_first` 和 `u_second`。路径只表示源码上的依赖。
- `search_file` 支持随命中返回邻近行。`snippet` 一次可查看同一文件的六处位置，重叠区域只返回一次。配套 [Skill](skills/rtl-lens/SKILL.md) 提醒 Claude 对照握手、ID 与状态更新时刻。
- 从 0.7.0 升级可直接复用原库和分档设置，更新工具路径后重启 MCP 服务即可。该版托管模式提供 15 个工具。参见[调用示例](GUIDE.md#用几个检查点验证假设)和[两组检索结果与局限](VALIDATION.md#症状检索)。

## 0.7.0 功能回顾

- 在命令行用 `doctor` 检查环境，生成 Claude Code、Codex、Cursor 或 Gemini CLI 的 stdio 配置。用 `query` 在不启动模型的情况下查看同一份结果。
- `overview` 显示覆盖范围与无法解析的实例。也可以按模块看端口、参数、例化和时钟事件，按文件看大纲，按顶层导出 Markdown 树。
- `signal` 标出缺失定义、方向不明、直接常量等状态。可判断实例路径时给出相对波形路径候选。查询会报告实际核对过的文件范围，托管模式可选 `--auto-refresh`。
- `find` 支持 `axi*port`，`search_file` 可合并查找最多 8 个字面量。指定 UVM test 可以查组件树与 factory 候选。标准 MCP 接入增加结构化输出、资源和三个按需调试工作流，该版托管工具为 15 个。

[命令示例与可信度说明](GUIDE.md#查库与结果解读) · [可选调试 Skill](skills/rtl-lens/SKILL.md) · [公开 RTL 交叉核对](VALIDATION.md#公开-rtl-回归)

**从 0.6.0 升级**可以继续读取格式 7 的库。运行一次完整范围的 `index_refresh` 补全覆盖统计。复用的旧文件缺少参数和过程记录，卡片会显示 `null`。需要这些统计时，用新路径按所需档位建库，或在手动模式下加 `--rebuild`。**从 0.5.1 或更早版本升级**需用新的 `--db` 路径，旧格式可能含有常量误连或虚接口假定义。

## 不知道信号名，怎么查 bug？

在 Claude Code 里描述现象，或粘贴首条报错及前后几行。可以直接这么问。

> 压测时，下游反压几拍再释放，接收端偶尔少一个数据。请用 rtl-lens 找到最早可能出错的位置。比较 RTL 覆盖数据和 monitor 漏采两种解释，列出代码证据和能区分它们的最少波形。

Claude 可以先调用 `debug_start`，唯一必填项是 `symptom`。工具查找候选端口、寄存器、赋值条件、带标签的断言和 UVM 报告点，Claude 再根据证据缩小范围、追踪驱动并提出验证办法。只有一段报错时，`UVM_FATAL [CFG]` 也能用来定位[示例中的检查点](example/tb/stream_pkg.sv#L17-L18)。

[查看完整排查示例](DEBUGGING.md) · [了解搜索预算与遗漏风险](GUIDE.md)

### 从地址和首错位置入手

> 读寄存器 0x23A0 时，预期值和实际值只差一位。请先找地址定义和读回检查，解释差异属于哪个字段，然后查这个字段在哪里更新。区分源码能证明的行为和需要波形确认的时序。

`debug_start` 能把十六进制地址与源码中不同位宽、带前导零或下划线的同值常量关联起来。它还会寻找测试参数中的十进制数。数字相同可能只是巧合，先检查命中的场景。若需要扩大搜索，可让 Claude 用 `search_file` 省略 `file`，在已索引的 HDL 文件间分页查找字面串。单点 `snippet` 允许请求前后各 512 行，按字节预算保留以目标行为中心的连续片段。

`find(kind="module", name="*")` 可列出模块。`search_file` 会对较大的请求自动分页，单页最多 40 条。请勿将真实工程、缓存库或会话记录放进公开仓库。

## 从一条反压信号开始

> 为什么 `stream_top.in_ready` 会受到 `out_ready` 影响？沿两个实例追踪，给出每一步的源码位置。

在[随附设计](example/rtl/stream_top.sv#L15-L25)中，`u_first` 和 `u_second` 是同一个 `byte_stage` 模块的两个实例。每级的[就绪条件](example/rtl/byte_stage.sv#L15)都是 `!full_q || out_ready`。代入各自的端口连接，就能得到两条关系。

```text
in_ready  = !u_first.full_q  || mid_ready
mid_ready = !u_second.full_q || out_ready
```

所以两级都满时，下游的 `out_ready` 会一路影响输入端。只要其中一级有空位，输入端就可以继续接收。下面的自检会核对这两个实例的端口映射，也会单独检查 [UVM monitor 到 scoreboard 的连接](example/tb/stream_pkg.sv#L59-L61)。

## 快速试用

在 Bash 中运行。离线环境可下载 [ZIP](https://github.com/Vinceduan-Verilog/rtl-lens/archive/refs/heads/main.zip)，解压后从仓库根目录执行自检。

```bash
git clone https://github.com/Vinceduan-Verilog/rtl-lens.git
cd rtl-lens
python3 -I -B lens.py doctor --client claude --root "$PWD/example" --db "$HOME/rtl-lens-demo.db"
python3 -I -B selftest.py
```

自检使用临时数据库启动真实 MCP 进程，不需要 Claude 账号。Python 需带 `sqlite3` 模块，SQLite 版本至少为 3.8.2。成功时会打印以下结果。

```text
PASS  in_ready -> mid_ready -> out_ready | mon.ap -> sb.observed | Ruby + Perl
```

### 接入 Claude Code

在同一个终端继续。先用示例注册，确认 [Claude Code 的本地 stdio 服务](https://code.claude.com/docs/en/mcp) 能连接。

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

在 Claude Code 里输入 `/mcp` 查看状态，然后直接提问。

> 用 rtl-lens 检查索引，空库就建库。追踪 stream_top.in_ready 到 out_ready，深度用 7。按需要补全父子模块的索引。再找出 stream_env 中 monitor 的数据发给了谁，附文件和行号。

### 换成你的工程

在自己的工程根目录注册一次。替换下面的路径，删除不需要的参数。每个工程和编译配置使用独立的新库，优先放节点本地磁盘。添加 `--dry-run` 可以先预览注册命令。

```bash
cd /path/to/soc
python3 -I -B "$TOOL/register_claude.py" \
  --db "/local_scratch/$USER/rtl-lens/soc-v09.db" \
  -f sim/soc.f --source uvm --scripts generators
```

默认按项目根目录解析清单里的相对路径。以清单所在目录为基准时加 `--paths list`。没有清单可以用 `--source rtl --source tb`。**同时省略 `-f` 和 `--source` 会遍历整个工程根目录。**

## 大文件怎样查

| 想解决的问题 | 索引深度 | Claude 可调用的工具 |
|---|---|---|
| 定义在哪个文件？几百万行里有没有这个实例？ | `units` | `find`、`search_file`、`snippet` |
| 顶层包含哪些子模块？同类实例有多少？ | `map` | `hierarchy`，大规模例化建议用 `grouped=true` |
| 谁驱动了这个信号？哪些条件会改变它？ | `full` | `signal`，沿具名端口向上游或下游追踪 |
| monitor 连到了哪里？谁设置了配置项？ | `full` | `uvm`，可查 `connect`、`config_set`、`config_get`、`create` 等 |
| 哪个脚本可能生成了这份 RTL？ | 模块定义与脚本索引 | `origin`、`scripts`，关联文件清单和 Ruby / Perl 读写线索 |

托管模式默认提供 **17 个工具**，附加 VCD 后 18 个，附加文本或 JSONL 后 22 个。`index_refresh` 在后台建立和刷新索引，`index_status` 报告进度。`index_focus` 每次提升一个文件，可以从 `units` 直接到 `full`。已有深度会保留。按需提升默认限制为单文件 256 MiB，可用 `--focus-mib` 调整。仅需查询预建库时可使用[只读模式](GUIDE.md)。

0.9.0 在 Windows x86-64、Python 3.12 上的一次合成测试中，顶层有 **350 万行、100 万处例化**。轻量索引后，分两页找到文件尾部实例用时 74.02 ms。顶层从 `map` 升到 `full` 用时 54.56 s，主库约 561 MiB。索引期间同库查询返回任务状态。详见[测试负载、内存与复测命令](VALIDATION.md)。

## 使用边界

- **静态分析**保留条件编译分支。宏、参数和 generate 没有完整展开。位选择、位置连接、动态 UVM override 和配置优先级仍需结合编译或仿真结果确认。
- **覆盖范围**取决于文件清单和索引深度。先看 `overview` 的告警。查不到驱动时，检查父子模块是否都已进入 `full`。
- **数据处理**在本地进行。服务器不会运行被分析的脚本或主动联网。文件清单支持环境变量，请只分析可信工程。MCP 返回的路径和源码片段可能进入模型上下文，使用前请确认客户端的数据策略并保护好索引目录。

## 测试

```bash
python3 -I -B selftest.py --all
python3 -I -B mcp_bench.py --instances 10000 --files 30
```

完整回归覆盖分块解析、跨层追踪、UVM、Ruby / Perl、文件变化、取消恢复、并发写入保护和 MCP 连接。

[Linux CI](https://github.com/Vinceduan-Verilog/rtl-lens/actions/workflows/ci.yml) · [MIT 许可证](LICENSE)
