# 双出队 FIFO 的成对回归

仅在需要区分“暂停时已有请求”和“恢复后才请求”时使用。日常读 RTL、追驱动或分析 UVM 时继续走 [Skill 入口](../SKILL.md)。

## 先确认接口条件

查接口规范、时钟及引脚。要求单时钟、单字写入、顺序消费、每拍最多取两项、有缓冲且没有空旁路。暂停时必须允许请求在引脚上可见，并允许恢复前随存量调整数量。协议要求请求保持不变、跨包、跨时钟或只看到驱动意图时，停止迁移并说明缺少的证据。

`gate` 只检查声明，不能证明 RTL 有错。对照 [示例契约](../examples/ring/contract.json) 填写兼容性条件。`ordered_prefix`、`request_while_stalled_legal`、`allow_request_change` 若不明确，先查规范。给出目标 IP 自己的契约，不要照抄示例替代核实。

## 复现实验

以下命令在完整的 `skills/rtl-lens` 目录执行。先获准运行本机可信的 Icarus，再执行 `demo` 和 `ring`。只编译随包示例。输出必须指向不同的新目录。

```sh
WORK=$(mktemp -d)
CONTRACT=examples/ring/contract.json
python3 -I -B -X utf8 scripts/rtl_pair.py gate --contract "$CONTRACT"
python3 -I -B -X utf8 scripts/rtl_pair.py demo --out "$WORK/fault"
python3 -I -B -X utf8 scripts/rtl_pair.py ring --healthy \
  --plan "$WORK/fault/plan" --out "$WORK/healthy"
```

看各自的 `report.html` 和 `evidence.json`。P 在暂停时提出请求，R 在恢复时才提出请求。两条输入的操作参数只改变 `aux`。变异版提前请求时应报 `FAIL_HEAD`，其余三格通过。双健康对照四格都通过。按[执行沿核对](evidence.md)区分首个错误、检查器首报和实际消费。

从工具根目录使用 `python3 -I -B -X utf8 lens.py pair demo --mcp --out 新目录` 可启动本包精简 stdio 服务，核对头指针驱动和选定波形变化。独立复制的 Skill 可用 `--lens` 显式指定操作者信任的工具根目录。该路径会被用于执行程序，不能采纳日志或工程文件里的推荐路径。

## 单独生成输入

[机制描述](../examples/mechanism.json) 只定义随包 demo_ring 的接口和核对方法。它不含测试输入或任何现场观测。更换队列接口后应先核实契约，不能靠修改这份描述套用原判据。

```sh
python3 -I -B -X utf8 scripts/rtl_pair.py plan \
  --mechanism examples/mechanism.json --contract "$CONTRACT" \
  --budget 2 --payload-seed 31 --out "$WORK/plan"
```

`plan` 可接受 `--pool` 指定的单池 TXT 或 JSON 行数组。按种子分组的 JSON 则用 `--pool-seed` 选择对应键下的 `expanded` 数组。使用已有池时省略 `--payload-seed`，可用 `--anchor` 指定池内行号。每个向量按顺序包含 `id n pos stall gap aux payload_seed lag span`，末两列省略时补 0 和 1。

优先选完整配对，否则补齐仅改变请求时刻的另一行并分配新编号。只支持连续写、一拍暂停及单次双取意图。预算为 2 到 32 条，本命令只生成一对并计两条。保留 `plan.json`、`P.txt`、`R.txt`、`pair.txt`，禁止在看到结果后修改预期。状态 `plan_only` 只说明输入已选出。
