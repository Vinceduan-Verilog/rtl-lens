# 不知道信号名时怎样查 bug

[项目首页](README.md) · [工具参数](GUIDE.md) · [可复现测试](tests/test_diagnosis.py)

## 先描述观察结果

可以直接把下面这段话交给 Claude Code。知道测试名、异常时间、期望值或第一条报错时再补进去。

> 压测时，下游反压几拍再释放，接收端偶尔少一个数据。请用 rtl-lens 查。先根据现象和验证环境找观察点，再沿代码查可能出错的位置。分别考虑 RTL 覆盖数据、monitor 漏采和 scoreboard 配对错误。每个判断附文件与行号，最后给出最少需要看的波形和判据。

Claude 负责提出假设、选择搜索词、追踪上下游，再用代码或新的观测排除假设。RTL Lens 提供检索和静态证据。它没有内置另一个模型，也不会自动打开波形或运行仿真。

## 用两级流水线复现分析过程

1. **查入口。** Claude 检查 `index_status` 和 `overview`，必要时先建库。调用 `debug_start` 时可以只给 `{"symptom":"下游反压时接收端偶尔少一拍数据"}`。如果工程使用 `push`、`pop` 或 `credit`，Claude 可以从源码推断并加入 `terms`，用新的线索重试。
2. **对准采样点。** 查看 `signals` 中的端口、寄存器和赋值。对于样例，先用 `snippet` 查看 [两个流水级的实际端口连接](example/rtl/stream_top.sv#L15-L25)。在需要跨模块追踪时，依次对 `stream_top.sv` 和 `byte_stage.sv` 的实际相对路径调用 `index_focus`，深度选 `full`。每个任务结束后再查。
3. **核对赋值和使能。** 在[状态更新](example/rtl/byte_stage.sv#L19-L25)与[数据写入](example/rtl/byte_stage.sv#L27-L31)处检查时钟和条件。`signal` 可以从选中的寄存器查驱动，设置 `readers=true` 查谁使用了它。上游追踪遇到时序边界会停止。接着查 `cycle_trace(module="byte_stage", signal="full_q")`，检查更新条件和使能反馈。若 `debug_start` 返回了 `cycle_hint`，先核对它引用的组合下标与时序下标在同一沿前是否可能不同。详见[跨周期追踪](GUIDE.md#跨周期追踪)。
4. **独立核对验证环境。** 使用 `uvm` 的 `connect` 和 `send` 查询，再检查 [monitor 写出](example/tb/stream_pkg.sv#L21-L24)与 [scoreboard 连接](example/tb/stream_pkg.sv#L59-L61)。样例只展示静态关系，没有真实总线采样逻辑，不能证明 monitor 在某拍是否漏采。

## 哪个周期能区分两种 RTL 实现？

在随附的 `byte_stage` 中，`in_ready = !full_q || out_ready`。正常写入条件是 `in_ready && in_valid`。回归测试只在临时副本里故意将写入条件改为 `in_valid`。设一级寄存器已经存着 A，上游提供 B，并在未被接受时继续保持 B。下表按上升沿前的值推演，没有执行仿真。

| 周期 | 下游状态 | 该级能否接收 B | 正常实现 | 缺陷副本 |
|---|---|---|---|---|
| N | 反压，`out_ready=0` | 不能，`in_ready=0` | 沿后仍保留 A | 沿后把 A 覆盖为 B |
| N+1 | 解除反压，`out_ready=1` | 能，`in_ready=1` | 下游在该沿接收 A | 下游在该沿接收 B，A 已经丢失 |

最先能区分两者的是 **N 拍之后寄存器是否保持 A**。如果该级有效且下游没有接收，数据却改变，就沿实际写使能继续追。如果总线上每次成功握手的数据都正确，就转去比较 monitor 和 scoreboard 的记录。

| 假设 | 最少要核对的观测 | 什么结果会削弱这个假设 |
|---|---|---|
| RTL 在阻塞时覆盖数据 | 同一实例的时钟、复位、输入握手、输出握手、数据寄存器和写使能 | 每个阻塞周期都保持数据，释放时下游正确接收 A |
| monitor 漏采 | 接口成功传输周期、采样边沿和 analysis port 写出记录 | 每个有效传输都恰好写出一次，数据相同 |
| scoreboard 错误配对 | 每笔 transaction 的标识、通道、预期队列和实际出队顺序 | 两侧交易能按协议顺序一一对应 |

实际分析时先确认该接口的传输规则。对于允许撤销、重放、丢弃或 flush 的设计，需要把这些条件加入判据。

## 如果手头只有 UVM 错误

示例输入 `UVM_FATAL [CFG]` 能找到 [第 18 行的报错宏](example/tb/stream_pkg.sv#L17-L18)。附近的 `get` 请求 `channel_id`，环境在 [第 53 行](example/tb/stream_pkg.sv#L52-L55) 对 `mon` 调用 `set`。下一步检查实例路径、类型、执行顺序和实际 factory 选择。源码存在同名 `set` 只说明有候选写入点。

如果没有可信匹配，请提供首次出现偏差的一小段日志、期望和实际结果，或已知的测试场景。不必先手工列出可疑信号。
