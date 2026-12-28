# 在 Linux 上验收 FSDB 直读

用 [capture.sv](capture.sv) 生成独立的小波形，先核对读数和时刻，再接入真实工程。验收脚本只索引这个示例，启动本地 stdio MCP 服务并查询。它不会调用仿真器、项目脚本、Claude 或外部模型。

## 先在没有 SDK 的机器上检查原生接口

在仓库或离线 ZIP 根目录运行 `python3 -I -B dev/fsdb/mock/check.py`，分别验证严格和受限端口两种构建。wheel 仅带真实站点的小样例与验收脚本。需要可用的 C++17 编译器，默认命令为 `g++`，也可以把 `CXX` 设成编译器的完整路径。脚本在临时目录编译生产版 `reader.cpp`，用合成树、四态值和故障场景检查窗口、数组、加载次序和协议。模拟头需要专用编译宏，生产构建不使用此目录。该测试无法确认站点 SDK 的接口、ABI、实际读盘量和峰值内存。

## 1. 生成测试波形

从离线包或仓库根目录运行。先加载站点提供的 VCS 和 Verdi 环境，确保 FSDB 的 PLI 已接入。下面示例假设 `vcs` 已能识别 `$fsdbDumpfile` 和 `$fsdbDumpvars`，使用独立临时目录存放仿真产物。

```bash
set -e
root=$(pwd -P)
work=$(mktemp -d)
echo "$work"
(
  cd "$work"
  vcs -full64 -sverilog -debug_access+all +define+RTL_LENS_FSDB \
      -top tb "$root/dev/fsdb/capture.sv" -o simv
  ./simv
  test -s capture.fsdb
)
```

若系统任务未定义，请按站点的 VCS 与 Verdi 版本启用 FSDB PLI。保留顶层名 `tb`、实例 `dut` 和 `1ps/1ps` 时标。仿真在 41 ps 结束，应打印 `PASS capture, hold, resume`。等进程退出并关闭波形文件后再读。

仅检查 RTL 行为时，可另用 Icarus 运行以下两行。默认关闭 FSDB 系统任务，这条路径不产生波形，也不验证读取器。

```bash
iverilog -g2012 -s tb -o "$work/test.vvp" "$root/dev/fsdb/capture.sv"
vvp "$work/test.vvp"
```

## 2. 在同一终端构建读取器并校验

需要 Python 3.8+、支持 C++17 的编译器以及目标机的 FsdbReader 开发文件。设置 `VERDI_HOME` 或 `FSDB_READER_HOME`，从根目录执行。已构建时可直接指定可信读取器的绝对路径。

```bash
bash native/fsdb/build.sh
python3 -IB dev/fsdb/check_fsdb.py \
  --fsdb "$work/capture.fsdb" \
  --fsdb-reader "$root/native/fsdb/build/rtl-lens-fsdb"
```

默认先用严格版。若已确认端口的 ID 延后映射，可按[端口限制](../../native/fsdb/README.md#bounded-ports)单独构建，并把上面命令的读取器参数改为打印出的新路径。小型测试台在 V-2023.12-SP2 上使用了受限端口版。两种构建均需要站点自己的 SDK。

脚本会在临时目录构建完整索引，依次检查工具发现、`wave_plan` 的 5 条候选信号、`wave_info` 的时间单位、`wave_scopes` 的实例名、`wave_read` 的三组查询。校验失败时返回非零退出码。全部通过时应显示 `PASS example waveform and MCP contract`。

| 上升沿 | en | data | 上一时刻 q | 本时刻最终 q |
| --- | --- | --- | --- | --- |
| 15 ps | 1 | 0x25 | 0x00 | 0x25 |
| 25 ps | 0 | 0x7e | 0x25 | 0x25 |
| 35 ps | 1 | 0xb4 | 0x25 | 0xb4 |

- 查询 10 到 35 ps，核对起点值和三次上升沿。波形的同一时刻最终值不能证明模拟器调度区间。
- 只读 `q`，以原始 tick 查询 15 到 35 ps。15 ps 的赋值计入初值，35 ps 的变化计入结果一次。
- 只读 `clk`，每条信号限制 2 次变化。预期 `partial`、`change_limit`，且 `through_tick` 早于 35 ps。这是脚本刻意触发的截断。

每次 RPC 的耗时包含本地 stdio 往返。Linux 下脚本每约 5 ms 尝试采样服务直接子进程的 `VmHWM`，单独报告服务进程自身的 `VmHWM`。子进程读数仅是下界，短命进程或受限的 `/proc` 可能显示 `n/a`。`--fsdb-mib` 默认限制单个读取器的虚拟地址空间为 4096 MiB。此例无法验证大型设计的总内存、读盘量或延迟，请在目标作业配额下另做代表性窗口的实测。

## 3. 与 Verdi 独立导出逐点复查

以下命令使用同一份已关闭的 capture.fsdb。示例在出现上述延后端口映射的站点使用受限版。严格版已通过时可直接用严格版路径。

```bash
READER=$(bash native/fsdb/build.sh --bounded-ports)
fsdbreport "$work/capture.fsdb" -bt 10ps -et 35ps -s \
  /tb/dut/clk -a CLK /tb/dut/rst_n -a RESET /tb/dut/en -a ENABLE \
  /tb/dut/data -a DIN /tb/dut/q -a Q -of h -csv -o "$work/reference.csv"
python3 -I -B -X utf8 dev/fsdb/check_fsdb.py --profile lean \
  --fsdb "$work/capture.fsdb" --fsdb-reader "$READER" --verdi-csv "$work/reference.csv"
```

核对 CSV 中单位为 1 ps 的 10、15、20、25、30、35 六行。仅 Q 为两位十六进制，DIN 取八位二进制。测试台在两个时钟边沿之间不修改输入，因此 10、20、30 ps 处的最终值分别对应下一上升沿前值。此对应关系仅对该测试台成立。缺行、额外行、时基不符或任一值错都会失败。若站点输出格式不同，先按实际工具格式确认各列，不能忽略不符项。
