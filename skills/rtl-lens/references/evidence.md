# 核对暂停拍、首报和消费沿

本页只适用于[随包五槽队列](../examples/ring/queue.sv) 和[对应测试台](../examples/ring/tb.sv)。其他设计可用 [signal 与局部波形](transactions.md) 先找出真实门控、写入和消费条件。

## 复核已保存的运行

从完整 Skill 目录执行。沿用[成对回归](transfer.md)中创建的 WORK 和 CONTRACT。只读输入，向新目录写入复核报告。生成计划时传了 `--pool`，这里也传同一个池。

```sh
python3 -I -B -X utf8 scripts/rtl_pair.py check --profile ring \
  --contract "$CONTRACT" --plan "$WORK/fault/plan" \
  --runs "$WORK/fault/runs" --expected fault --out "$WORK/review"
```

- 每组目录 `before-P`、`before-R`、`after-P`、`after-R` 各保留一份 `input.txt`、`sim.log` 和 `run.vcd`。运行前写入的 `runs/expectation.json` 绑定计划和预期。双健康对照用 `--expected healthy`。旧记录没有预期清单时，显式传入实验前设定的预期，省略时默认 `fault`。
- 核对两次运行的写入顺序与有效存量。暂停沿同时检查 `take_first_o` 和 `take_next_o`。预取地址 `peek_q` 允许移动，逻辑头 `head_q` 的提前移动会影响输出。观察到请求、输出变化或沿前意图均不能单独证明消费。
- 按日志 `PRE`、`EDGE`、`CASE` 和 VCD 对齐。故障终止时可能没有下一个执行沿。报告中 `consumed=null` 表示未执行，0 表示已执行但未取走数据。
- 每次仿真局部记录上限为 512 个非复位检查周期，VCD 上限 16 MiB，其他单文件上限 8 MiB。额外错误、未知日志行、时钟缺失、停录、跨复位或所需引脚含未知值都会阻止通过。保留原始错误信息。
- `verified` 表示四格符合声明的预期，其中可能包含预期故障。失败时检查退出码和原因。旧记录的复核无法独立证明编译来源，不能据此判断另一工程也存在同一故障。
