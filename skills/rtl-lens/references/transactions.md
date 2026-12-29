# 从失败点追一笔事务

遇到乱序返回、反压时多路交错、读写同时报错或向量握手，先读[传输排障](transport.md)。先找能区分两种解释的最小观测，再决定是否读波形。

拿到仿真结果时，分别核对退出码、首条错误、完整结束标记、实际执行数量和自检结果。退出码为 0 仍可能有 Fatal。把文件名和行号保留在原始症状里。检查报错条件的每个分支，不能用最后一行代替首次越界。

对齐日志和波形前，核对时间单位、时间精度、时钟初相与漂移。`$time` 是按当前时间单位取整的值。即使显示单位是 ps，也可能丢掉小数 ns。优先以真实时钟沿、通道、ID 和有效握手绑定同一笔记录。找不到唯一对应关系就保留未知，不要给所有日志硬加固定偏移。

- 先看已附加的数据格式和映射。JSONL、带映射的文本或 VCD 用 `trace_events(start="10",end="20",terms="ready valid")` 缩窗，可省略不适用的筛选项。时刻用原单位的十进制字符串，VCD 用原始 tick。terms 任一词匹配日志行或 VCD 信号名。
- 未映射的普通文本可用 `trace_events(timeline=true)`。有物理行号时用 `lines=[3,8,23]` 看原行，密集片段再单独用 `beats=true`。按 L 号归并各流，fixed 应用于该流每条记录，columns 对应竖线右侧的值，左侧多个 L@时刻共享这些值。
- 超过 8 MiB 的日志尾窗没有绝对行号。不要请求 lines 或 beats。用时间和 terms 缩小当前窗口，区分开头与 `tail=true` 的尾部。中间没有扫到的区间不能排除异常。
- 检查单位、前后态、partial 和 truncated。指定行中，missing_lines 表示未命中，unavailable_lines 表示当前范围无法核实，omitted_lines 表示已命中但返回空间不足。只补需要的省略行，有 next_call 时沿其参数续查。same_time_lines 只说明时刻相同。不能把 omitted 或未测周期当成正常，也不能补拍。
- 已解码时按错误时刻用 `transaction_at`，或用 `transaction_trace` 核对身份。跨段追踪用 `transaction_chain(review=true)`，已按时刻、槽位或临时映射查过时，保留同一连接，带原 time 和已有 slot。按 next_call 原样续查。相近时刻或同值不能证明同一事务。状态码可用 `fault_trace`，未提供时用 `signal` 看写者。
- 分开核对每个接口的 valid、ready、身份和数据。内部出队可能只把数据移入保持寄存器，总线消费另看握手。区分最早内部偏差、第一次外显与实际报错。跨域分清写入、同步、可见、阻塞、消费及 NBA 后态。有 `cdc_identity.routes` 时按实例和载荷逐条核实。复位、冲刷、ID 复用后重新确认归属。无连续同钟采样不能用行号差推周期。关联软件读回时另核基址、偏移、位宽、字段和比较期望。

## 从症状到 FSDB

1. 用 `debug_start` 的片段找能区分解释的写者。没有本地驱动时沿端口找上游。核准目标后复用 `waveform.auto_call`，或直接用 `wave_read(module,signal,auto=true,at="12.5ns")`。无确切时刻可传 symptom 或由已绑定的带单位失败日志选窗。已知 scope 就传，实例或时刻有歧义再查候选和日志，无需例行探测。
2. 已知采样沿就同次传 clock、edge。判握手时加已核实的高有效 accept 条件。对照 `source.writer_excerpts`，用 `before` 核对使能、下标和输入，用 `at` 看同 tick 最终状态。检查 widths、through_tick、stops 和 recovery。候选时钟、门控及 VCD 跳变不能证明沿前接纳。
3. 报错滞后时，按方向、通道、ID 和槽位追到该笔的写入沿，以 start、end 替代 at。已有原值就补缺失的写者或消费条件。选线、数组及读取失败见[传输排障](transport.md)。
