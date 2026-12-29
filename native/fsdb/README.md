# Verdi FSDB 直读助手

在有 Verdi 的 Linux x86-64 主机上编译。助手每个进程只处理一次请求，不创建 VCD、FST、波形索引或副本。使用站点安装的 FsdbReader 头文件和动态库。交付中不含 Synopsys SDK、预编译程序或波形。

只支持仿真结束后固定不变的单一物理 FSDB。请勿选择虚拟 FSDB 或引用其他分卷的索引文件。文件变更复核只覆盖选定路径，助手不会自动识别或跟踪其引用的其他文件。

## 编译

从 RTL Lens 源码根目录运行。需要 Bash、支持 C++17 的编译器、zlib 开发文件，以及同一套 Verdi 安装里的 `ffrAPI.h`、`libnffr.so` 和 `libnsys.so`。编译脚本依次检查 FsdbReader 下的 `linux64/` 和 `LINUX64/`，选择同时包含两个动态库的目录。

```bash
export VERDI_HOME=/opt/synopsys/verdi
reader=$(bash native/fsdb/build.sh) || exit 1
printf '%s\n' "$reader"
```

默认产物为 `native/fsdb/build/rtl-lens-fsdb`。将打印的绝对路径用于 RTL Lens 的 `--fsdb-reader`。若源码目录只读，运行 `bash native/fsdb/build.sh "$HOME/bin/rtl-lens-fsdb"`。编译器可用 `CXX` 指定。安装布局不同可设置 `FSDB_READER_HOME` 指向 FsdbReader 目录，默认使用 `$VERDI_HOME/share/FsdbReader`，未设置 `VERDI_HOME` 时尝试 `NOVAS_HOME`。动态库目录写入程序的运行时搜索路径。Verdi 升级或搬迁后请重编译，避免通过 `LD_LIBRARY_PATH` 混入其他版本。

编译时报接口或链接错误，应先检查本机 `ffrAPI.h`、`fsdbShr.h` 和动态库是否匹配。缺少加载前选窗能力时不支持查询，不要删除选窗检查来规避编译错误。

<a id="bounded-ports"></a>
## 输入端口在加载后才映射

默认构建在加载前逐个确认请求的 ID。部分版本的 FsdbReader 会接受输入端口，却只在加载后把对应物理 ID 列入集合。若已通过本地样例和 Verdi 确认这一现象，可单独编译。

```bash
reader=$(bash native/fsdb/build.sh --bounded-ports) || exit 1
```

默认另存为 `native/fsdb/build/rtl-lens-fsdb-bounded`，也可使用 `bash native/fsdb/build-bounded.sh /absolute/path/to/reader`。此构建还需要 `ffrGetMaxVarIdcode` 和 `ffrIsMiddleOrComputedVar`。服务器没有自动切换或重试逻辑。

- 仅当指定 ID 已成功显式添加，且在加载前未出现在信号列表中，才检查额外条件。文件必须是非空普通文件且 ≤64 MiB，最大 ID 为 1 到 4096。拒绝越界、计算或中间变量。
- 加载前后均须确认窗口有效。仅加载一次。检查物理选择集非空且数量不超过 16 和“去重请求数加延后核对数”中较小者。直接 ID 必须保留。每个延后端口需能以原请求 ID 取得带数据的遍历句柄，全部通过才写出协议头。
- 数量上限是加载后的复核，无法预先保证 SDK 内部实际读取或分配的规模。保留子进程资源限制。大文件上的延后端口不适用，优先在 RTL 追到直接驱动并用 Verdi 独立核对。普通直接 ID 没有新增的 64 MiB 上限。

## 端口依赖与映射上限

已确认端口依赖多个物理 ID 时，可用 `bash native/fsdb/build.sh --bounded-deps` 单独生成 `native/fsdb/build/rtl-lens-fsdb-deps`。此构建在加载后允许最多 16 个物理 ID，超出返回 `dependency_limit`。仍需逐个核对直接 ID 和延后端口，文件大小、最大 ID、变量类型和选窗限制不变。

仅此构建在加载前区分 `mapping_limit`。当非空普通文件 ≤64 MiB、文件最大 ID 超过 4096、请求 ID 有效且显式添加成功，但该 ID 未出现在列表中时，助手只完成同批剩余请求的添加与成员检查，随后拒绝整批请求。它不会枚举全文件 ID、额外探测中间或计算变量、设窗、加载或重试。即使请求 ID 为 1 也可能触发此限制。直接出现在列表中的 ID 仍可单独查询。

此时退出码为 1，stdout 为空，stderr 为 `mapping_limit<TAB>MASK` 后接 LF。MASK 是十进制位掩码，范围为 1 到 65535。最低位对应第一个请求，同一 ID 的所有别名按原始请求位置分别置位。例如第 2、3、5 项受限时 MASK 为 22。掩码仅描述加载前无法核验的请求，不能证明端口映射关系或其他请求的波形值。声明已标为计算变量、添加失败、文件大小不符、ID 越界和实际加载失败仍按原错误处理。默认构建和 `--bounded-ports` 对超出映射范围的请求仍返回 `load`。

## 在内网核验

先用一份已结束仿真、时间范围和取值已知的小型数字 FSDB。以下示例假定有 `tb.dut.clk`、`tb.dut.data[3:0]`，记录覆盖 0 到 90 tick。把路径、信号和时间换成样例里的真实值。直接运行二进制没有 Python 层的资源限制，示例借用仓库里的执行入口设置 1024 MiB 虚拟地址空间、30 秒 CPU 时间和 8 MiB 文件上限，再用 Linux `timeout` 限制实际用时。

```bash
wave=/absolute/path/to/small.fsdb
probe() {
    timeout -k 2s 30s python3 -IB fsdb_guard.py 1024 30 8388608 "$reader" "$wave" "$@"
}
probe info
probe scopes data tb
probe 0 90 16 tb.dut.clk 'tb.dut.data[3:0]'
probe 25 25 1 tb.dut.data
probe 0 90 1 tb.dut.clk
probe 0 90 1 tb.dut.missing_signal
```

1. 在 Verdi 中核对时基、开始和结束时间、实例名、总线方向、X/Z 和每个变化的原始 tick。选一根首次赋值晚于起点的信号，确认不会将未来值填回起点。
2. 用连续录制、包含多次同刻变化的记录核对单点查询，起点应取最后一个可见值。再将起点移到该时刻之前，检查保留的同刻记录顺序。能否观察到毛刺取决于原始 dump。
3. 用确有多个变化的时钟检查截断标志。缺失路径应以非零码退出。查不到信号时检查 dump 的实际层次、索引和完整向量范围。
4. 另选包含停录区间的样例。确认碰到停录起点或终点时返回 `dump_off`，恢复后仍无新记录的信号不能显示停录前的旧值。
5. 将 `/usr/bin/time -v` 放在上述 `timeout` 前，逐次改变时间窗和信号数，记录峰值 RSS。真实 SDK 的编译兼容性、时间窗边界、起点值和内存峰值均需在目标机验证。

## 接口

参数按 argv 独立传入。所有时间都是原始无符号 64 位十进制 tick。输出是 ASCII，每行以 LF 结束，字段之间为单个 TAB。只有退出码为零且完整通过协议校验的结果可用。非零退出时丢弃全部 stdout。助手的错误行包含错误码，如 `missing`、`ambiguous`、`width`、`window`、`load`、`read`、`range`。可选的第二字段通常是零基信号序号，只有 `mapping_limit` 使用上述位掩码。SDK 自身的诊断可能含路径，运行时不转发给调用方。

| argv（省略程序名） | 行格式 | 行为 |
|---|---|---|
| `FILE info` | `RTLENS_FSDB_INFO_1 UNIT MIN MAX` | 只读文件元信息，未知边界用 `-`。UNIT 支持 1、10、100 倍的 fs、ps、ns、us、ms 或 s |
| `FILE owners MODULE [PREFIX.]LEAF` | `RTLENS_FSDB_OWNERS_1`、每行 `S PATH`、末行 `DONE CUT` | 0.48 新增。只看声明，按模块类型和名字匹配，基名可定位数组词所属实例。若候选缺少类型，返回 `RTLENS_FSDB_SCOPES_1`，必须另查实例。旧助手拒绝此命令后，客户端只使用原有的精确名字查询 |
| `FILE scopes LEAF [SCOPE_PREFIX]` | `RTLENS_FSDB_SCOPES_1`，若干行 `S SCOPE`，最后 `DONE CUT` | 只遍历声明。前缀按完整层级匹配，最多返回 16 个去重候选。候选只表明存在声明 |
| `FILE elements SCOPE BASE` | `RTLENS_FSDB_ELEMENTS_1`，若干行 `E SCOPE.BASE[INDEX]`，最后 `DONE CUT` | 0.25 新增。精确实例内最多 16 个带数字下标的声明，保留多维。只读声明树，必须重新编译助手 |
| `FILE START END MAX_CHANGES PATH...` | `RTLENS_FSDB_1 UNIT`，依次输出每根信号的记录组，最后 `DONE` | 限 1 到 16 个完整路径，START ≤ END，MAX_CHANGES 为每根 1 到 256 条 |

每组从 `S INDEX WIDTH INITIAL` 开始，后接零到多行 `V INDEX TICK BITS`，以 `E INDEX CUT` 结束。INDEX 从 0 开始，对应请求顺序。位串按声明的高有效位在前，保留前导零，只允许 `0/1/x/z`。INITIAL 表示 START 处已知的最后值，缺证据用 `-`。后续记录满足 START < TICK ≤ END，同一时刻可有多条。没有跨信号的同刻顺序保证。CUT 为 1 表示还有记录，0 表示未触发输出截断。宽信号较多时会按位宽调低每根的记录上限，使总输出小于 8 MiB。

## 范围和内存

- 只接受大小写敏感的点分层级。scope 最长 384 字符，叶名最长 128 字符。普通标识符可带十进制索引，如 `tb.gen[1].u.arr[2]`。完整向量可写成 `data` 或匹配声明的 `data[31:0]`。不展开通配符、不切片、不做后缀猜测。同一路径存在冲突声明时查询失败。不同路径共享同一 ID 时只加载一次。
- 支持普通 Verilog 数字变量，宽度 1 到 4096 位，每位一个四态编码字节。实数、强度、VHDL 特有编码、转义标识符、结构体内部字段、事务流和未展开的聚合类型不在支持范围内。
- 加载前通过 `ffrHasDumpOffRange` 和 `ffrGetDumpOffRange` 检查文件级停录区间。查询与任何停录区间相交（含两端），或已知存在停录但区间信息无法核验时，返回 `dump_off`。助手只能识别文件实际记录的停录信息。
- 若查询之前有过停录，每根信号独立核对初值。只有在最后一次恢复之后、START 之前有明确时间戳的值，才接受该信号的初值。SDK 可能把历史值的时间截到窗口左边界，因此仅有 START 上的值时也会保守返回 `-`，包括某些单点查询。START 之后的记录仍按顺序返回。要查看刚好落在 START 的变化，可在连续录制区间内把起点前移一个 tick。
- 声明查询和信号定位会遍历层次元数据，助手只保留当前作用域和有界的候选或请求列表。值查询先核对所有匹配的 ID，设置并检查时间窗，随后仅调用一次 `ffrLoadSignals()`。老格式、设窗失败、状态不符均停止，无扩大范围重试。
- Reader 可按完整 flush session 读取数据，并建立导航数据库。窄窗口仍可能消耗较多内存。MAX_CHANGES 只管输出，不限制 SDK 内存。实际使用请保留 RTL Lens 的独立子进程、时间和资源限制。

## 参考

接口及返回值依据 Synopsys《FSDB Reader》T-2022.06 的第 26–28、67、73–78、87–91、98–102、111、116–122、134–146、152 页核对。第 67、89 页说明停录区间，第 120–121 页说明选窗和写盘批次，第 152 页讨论导航数据库。以安装版本随附的头文件和手册为准。

停录区间字段与 [GTKWave 的 Reader 调用](https://github.com/gtkwave/gtkwave/blob/master/contrib/fsdb2vcd/fsdb2vcd_fast.cc#L481-L510) 交叉核对。Verdi X-2025.06 的大写目录和 Linux 链接参数参考 [wavegrep 的 Makefile](https://github.com/shravya-juluru/wavegrep/blob/main/Makefile#L7-L14)。

回调字段、数字时间标签布局及四态字节顺序另与公开的 [Tencent wave-mcp FsdbReader 调用代码](https://github.com/Tencent/wave-mcp/blob/main/third_party/fsdb2fst/fsdb2fst.cpp) 交叉核对。助手直接读取选择范围内的信号，不依赖该项目。
