# 从失败点追一笔事务

- 先看已附加的数据格式和映射。JSONL、带映射的文本或 VCD 用 `trace_events(start="10",end="20",terms="ready valid")` 缩窗，可省略不适用的筛选项。时刻用原单位的十进制字符串，VCD 用原始 tick。terms 任一词匹配日志行或 VCD 信号名。
- 未映射的普通文本可用 `trace_events(timeline=true)`。有物理行号时用 `lines=[3,8,23]` 看原行，密集片段再单独用 `beats=true`。按 L 号归并各流，fixed 应用于该流每条记录，columns 对应竖线右侧的值，左侧多个 L@时刻共享这些值。
- 超过 8 MiB 的日志尾窗没有绝对行号。不要请求 lines 或 beats。用时间和 terms 缩小当前窗口，区分开头与 `tail=true` 的尾部。中间没有扫到的区间不能排除异常。
- 检查单位、前后态、partial 和 truncated。指定行中，missing_lines 表示未命中，unavailable_lines 表示当前范围无法核实，omitted_lines 表示已命中但返回空间不足。只补需要的省略行，有 next_call 时沿其参数续查。same_time_lines 只说明时刻相同。不能把 omitted 或未测周期当成正常，也不能补拍。
- 已解码时按错误时刻用 `transaction_at`，或用 `transaction_trace` 核对身份。跨段追踪用 `transaction_chain(review=true)`，已按时刻、槽位或临时映射查过时，保留同一连接，带原 time 和已有 slot。按 next_call 原样续查。相近时刻或同值不能证明同一事务。状态码可用 `fault_trace`，未提供时用 `signal` 看写者。
- 分开核对每个接口的 valid、ready、身份和数据。内部出队可能只把数据移入保持寄存器，总线消费另看握手。区分最早内部偏差、第一次外显与实际报错。跨域分清写入、同步、可见、阻塞、消费及 NBA 后态。有 `cdc_identity.routes` 时按实例和载荷逐条核实。复位、冲刷、ID 复用后重新确认归属。无连续同钟采样不能用行号差推周期。关联软件读回时另核基址、偏移、位宽、字段和比较期望。
- 先从 RTL 选写者、消费者和门控，再补触发前后的少量波形。FSDB 按需用 wave_info、wave_scopes、wave_plan 缩小范围。wave_read 指定 module、signal、scope、start、end，检查握手时再明确 clock、edge 及高有效的 accept。读取失败不扩为全读。若 load 失败且已证实输入端口在加载后才映射，请操作者用小型封存文件核验独立的 --bounded-ports 构建。超过 64 MiB 或最大 ID 超过 4096 时不支持延后端口。VCD 跳变不能证明沿前值。
