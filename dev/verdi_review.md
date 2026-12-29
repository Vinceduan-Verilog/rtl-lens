# 从 wave_read 打开 Verdi 复查

在保存波形的 Linux 主机上运行 `verdi-review`。默认生成复查目录并打印一条可复制的命令。只有显式追加 `--launch` 才会启动已安装的 Verdi。MCP 的 `wave_read` 只返回读数，不能启动 GUI 或指定输出路径。

## 从一次读取直接打开

下面沿用 [FSDB 示例](fsdb/README.md) 的 `root`、`work`、已关闭的 `capture.fsdb` 和站点自行构建的可信读取器 `READER`。使用项目时换成对应的只读索引、波形、读取器和信号。请在可信的 Linux 环境里加载 Verdi，确保 `PATH`、许可证和显示服务可用。

```bash
python3 -I -B "$root/lens.py" index --root "$root/dev/fsdb" \
  --source capture.sv --mode full --db "$work/capture.db"

python3 -I -B "$root/lens.py" verdi-review \
  --db "$work/capture.db" --fsdb "$work/capture.fsdb" --fsdb-reader "$READER" \
  --read '{"module":"capture","signal":"q","auto":true,"at":"25ps"}' \
  --out "$work/review-25ps" --launch
```

示例中 25 ps 是检查保持行为的候选时刻。核对上升沿前 `en=0`，`data=0x7e`，`q=0x25`，边沿后 `q` 仍为 `0x25`。选窗时刻本身不能证明故障或根因。

- 省略 `--launch` 可以先核对生成的文件。每次指定全新目录，父目录必须存在。
- `--read` 接受一个 `wave_read` 参数对象。可重复传入多个对象，参数完全相同的请求只调用一次。读取走现有索引、源文件新鲜度检查和 FSDB 资源限额，不执行项目脚本，不建立临时索引。
- 已知实例和窗口时可用 `--read '{"module":"capture","signal":"q","scope":"tb.dut","start":"10ps","end":"35ps","clock":"clk","edge":"posedge","select":["clk","q","en","data"]}'`。
- 同次仿真的日志有明确时间单位时，可用 `--capture "$work/run.log" --read '{"module":"capture","signal":"q","auto":true}'`。请自行确认日志、波形与 RTL 修订匹配。读数缺失、实例或时刻无法确定时停止，必要时补上准确的 `scope` 和 `at`。

## 从已保存的结果生成

对于多维打包端口，部分 Verdi 窗口只显示最外层范围。若显示的范围小于观测位宽且整除总位宽，复查脚本会先确认完全相同的信号路径，再在窗口起点以保留前导零的二进制格式核对总位宽。命令不可用、位宽不符或返回内容无法识别时停止，不把名字相似的对象当作匹配。

同一份波形也可复用 `lens.py query --json` 的原始结果，或保存的 MCP 工具结果、JSON-RPC 成功响应。每个文件只放一个 UTF-8 对象。无需再提供 SDK、索引或日志。

```bash
python3 -I -B "$root/lens.py" query --db "$work/capture.db" \
  --fsdb "$work/capture.fsdb" --fsdb-reader "$READER" --json wave_read \
  '{"module":"capture","signal":"q","scope":"tb.dut","start":"10ps","end":"35ps","clock":"clk","edge":"posedge"}' \
  > "$work/hold.json"

python3 -I -B "$root/lens.py" verdi-review \
  --fsdb "$work/capture.fsdb" --wave "$work/hold.json" --out "$work/review-hold"
```

批量复查可再加 `--wave "$work/next.json"`。`--wave` 和 `--read` 互斥。复查只接受实际返回观测数据的 `wave_read`。计划、未观测的恢复提示和错误不参与合并。

`capture_id` 依据同机文件路径、设备、文件编号、大小和时间戳发现误选或变化。它不能校验响应真伪或证明完整文件内容。复制、移动或换机后应重新读取。缺少标识的旧结果只允许单份生成预览，会打印警告且禁止 `--launch`。批量的捕获标识、时间单位和同名信号位宽必须一致。

## 复查目录

| 文件 | 用途 |
| --- | --- |
| `review.txt` | 命令、每个窗口的作用域、信号和位宽、时钟边沿、截断提示、候选源码位置与重点时刻 |
| `review.json` | 归一化的窗口及其时间线刻度、信号表、标记和游标。完整波形值仍在 FSDB 或原始响应中 |
| `review.tcl` | 只打开命令行显式选择的 FSDB，根据 `scope` 和 `widths` 加载已观测信号，设置单位、命名标记、游标和视窗 |
| `launch.log` | 只在 `--launch` 启动时记录子进程输出。启动成功只表示创建了进程 |

Linux 脚本在打开前检查文件类型、设备、文件编号、大小及秒级修改和状态变更时间。原地改写且同秒同大小的文件仍可能漏检，请始终使用已关闭、保持不变的波形。打开后核对文件与窗口时间单位、实际显示的信号、命名标记设置结果和游标读回值。裸向量名可匹配 Verdi 补出的同宽范围，显式范围和层级名按大小写精确匹配。任何检查失败都会报告 `EdgeWeave review failed`。保留窗口变量 `$w`，所有检查和指令均完成后 `$ew_review_ok` 才为 `1`。可在 Verdi 的 Tcl 控制台复核以下信息。

```tcl
puts $ew_review_ok
wvGetFileTimeUnit -win $w
wvGetWindowTimeUnit -win $w
wvGetDisplaySignals -win $w -all
wvGetViewTimeRange -win $w
wvGetCursor -win $w
```

多个窗口共享视窗，显示范围从最早的 `start_tick` 到最晚的 `through_tick`。每个窗口的观测范围单列，间隙和截断后的尾段没有对应观测。起点是初值，变化位于 `(start_tick, through_tick]`。单刻度不执行零宽缩放。边沿上的握手结论来自边沿前电平，同刻度内的模拟器调度顺序仍需另查。

每批最多 16 份输入，单份 `--read` 最多 16 KiB，`--wave` 最多 128 KiB。单窗最多 16 根信号、512 个返回刻度，全批最多 128 根不同信号。最多显示 16 个不同的命名标记。范围内的自动选窗时刻优先，其次为握手、同刻度变化或歧义、首尾及其余事件。时间按整数转换，例如 `10ps` 下的第 25 刻度显示为 250 ps，转换后超出安全整数范围会拒绝生成。

输出含本地路径和设计信息，请保存在可信私有目录中。报告中的源码路径仅供人核对。不会把响应中的文件名、脚本、后续调用或启动参数传给 Verdi。运行时使用站点已有安装及许可证，发行包不包含商业 SDK、仿真器或波形。
