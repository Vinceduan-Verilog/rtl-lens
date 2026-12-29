# 断言与专项复核

先区分异步取消和采样使能。`disable iff` 的普通表达式可以看到本拍更新后的状态。若组合门控沿前为 0、沿后变成 1，可能取消本应检查的拍。只在规范要求异步取消时使用该写法。同步资格放到采样前件，并保留真正的异步复位。用同场断言、前件覆盖、`$sampled` 和当拍值核实首报，不以波形光标位置代替仿真器的断言报告。

需要验证时，核对真实模块作用域、时钟、复位、使能和独立参考。已开放验证工具时，单行事件谓词用 `assertion_check`，多行事务统计用 `transaction_chain(check=true)`。跨沿属性另行编译与仿真。前件末沿 E，`|->` 同沿、`|=>` 下一同钟采样沿，另计显式延迟。区分前件命中、预期失败和仿真实际首报。缺历史、跨复位或时钟不明时不推首报。

例如，检查同一采样行中独立记录的总线接纳事件是否满足握手。若首行记录内部 pop 把数据移入空闲保持寄存器，而总线仍受背压，把 pop 代入 bus_accept 就会误报。先确认例化路径和采样相位。

```json
{"event":"SAMPLE","predicate":"!bus_accept || (valid && ready)"}
```

核对位宽和符号。跨沿取原槽当前值用 `q[$past(sel)]`，原值用 `$past(q[sel])`。若 E 决定下一拍增量，条件和值都取 E。用连续两笔不同身份的合法事务排查 `live_delta_gate`。另验背压、合法重选和并发完成，故障与健康对照只改一个条件。静态编译通过不能证明断言有效。

只有要求复核正式报告时，才用可信 CLI 的 `python3 -I -B lens.py review-answer --capture run.log --checker-db design.db draft.md`，或在提供该参数的 full 连接用 `transaction_chain` 单独传 answer_review。精简连接即使开放验证工具也不回传答稿。MCP 用精确 module，CLI 报告中另写一行 `断言模块 byte_stage` 并替换为真实模块名。附日志行号和独立 sv 围栏内的完整时钟属性。生成块首行可用 `// generate: rows[i].cols[j]`，动作块不能访问 property 私有变量。核对 compilation 的模式、诊断及所有警告。只改有证据的矛盾。

以下是兼容模式下全宽对齐 INCR 的密集帧复测参数示例。按提交顺序核对掩码、重叠和未写字节。

```json
{"answer_review":{"brief":true,"draft":"L8 接纳写入。","lines":[8],"verification_plan":{"address":"0x19","length_bytes":4,"beat_bytes":16,"frames":3,"gap_bytes":4,"awaddr":["0x10","0x20","0x20"],"wstrb":["0x1e00","0x1e","0x1e00"]}}}
```
