# UVM 运行态

从报告 ID 或已知 test 进入。用 `uvm` 找报错条件，核实实际 test、实例、phase 和调用实参。同名报告按文件和作用域区分。下例查随包工程的 CFG 报告。如果 `tb/stream_pkg.sv` 只建了 units 索引，空结果不能排除第 18 行的报错点。可直接读该行，或提升到 full 后查结构化事实。

```json
{"kind":"report","name":"CFG"}
```

- 未收到包时，沿 monitor 采样使能、write、`uvm(kind="connect")`、订阅端和比较器追。区分没有采样、端口未连、队列没读和比较条件被关闭。给出最后一个已证实的位置和第一处观测缺口。
- 配置不符时，用 `uvm(name="channel_id")` 一次查同一键的 `config_set` 和 `config_get`，换成实际键名。核对路径、类型、生效顺序、get 失败后的默认值和 virtual interface 绑定。
- 有具体测试类再用 `uvm(test="my_test",view="topology")` 看构造候选，怀疑 factory 覆盖再查 `view="effective_type"`。这两种视图仅可另带 limit。条件创建、通配路径和动态 override 需要运行拓扑、factory 记录或实际日志确认。
