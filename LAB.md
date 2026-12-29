# 沿迹 0.48.0 的本地波形排障

本版接续 0.47.0 的传输调试候选。旧配置中的手动窗口和 `wave_plan` 继续有效。请使用同一离线包中的 Skill、MCP 与读取器。旧读取器无法核实模块类型，重建后才能按类型消除端口歧义。可以并行保留原 Skill 和原索引，切换客户端入口即可回退。

## 最短流程

1. 明确工程范围，给疑似写者所在文件建立 full 索引。在客户端用 `debug_start` 传递现象，检查 RTL 候选和已有片段。
2. 只读一小段。示意请求为 `wave_read(module="queue",signal="payload",auto=true,at="120ns")`。若已绑定同次 VCS 日志且错误时间唯一，可省略 at。按需补 scope。检查写者、时钟、实际读取宽度、沿前值、身份与覆盖范围。
3. 在[本机 Verdi 复查](dev/verdi_review.md)中直接重放读取参数，或复用已保存的 JSON 结果。只有命令行显式传入 `--launch` 才打开 GUI。

## 在有 Verdi 的 Linux 主机试用

从解压目录运行。Python 核心不依赖商业工具。只有原生 FSDB 路径使用站点已有的 FsdbReader 和 C++17 编译器。

```bash
TOOL="$(pwd -P)"
WORK=$(mktemp -d)
python3 -I -B -X utf8 selftest.py
READER=$(bash native/fsdb/build.sh "$WORK/rtl-lens-fsdb")
python3 -I -B -X utf8 lens.py serve --profile lean --root "$PROJECT" \
  -f "$FILELIST" --db "$WORK/project.db" \
  --capture "$LOG" --fsdb "$WAVE" --fsdb-reader "$READER" --fsdb-max-signals 8
```

PROJECT 为可信工程根目录，FILELIST 为工程内相对路径，WAVE 指向一份已经关闭的物理 FSDB，LOG 指向同次运行日志。没有日志就移除 --capture 和它的参数。最后一条命令是 stdio 进程入口。使用客户端时由客户端启动它。命令行只想预览注册时，保留上面的 TOOL、WORK、READER 并使用下面的脚本。

```bash
python3 -I -B -X utf8 "$TOOL/register_claude.py" --dry-run --name rtl-lens-lab \
  --root "$PROJECT" -f "$FILELIST" --db "$WORK/project.db" \
  --capture "$LOG" --fsdb "$WAVE" --fsdb-reader "$READER" --fsdb-max-signals 8
```

需要 Skill 时将完整的 `skills/rtl-lens` 复制到隔离项目的 `.claude/skills/rtl-lens`，保留子目录。新会话先检查工具列表。已有工程不要覆盖原 Skill，试验索引使用独立路径。工程代码与波形由使用者在本机选择，工具返回的片段可能进入客户端模型上下文。

## 范围和限制

- 只给异常时用 `debug_start(symptom=原话,excerpts=true)`。默认 units 先按接口方向和症状给出升档候选。只提升目标文件后再查。检索优先级是线索，不提供已确认的因果关系。
- 乱序、下游反压与同拍响应的排障步骤见[传输排障](skills/rtl-lens/references/transport.md)。向量位只有在明确选择对应的完整声明范围后才可用作握手条件。时序断言见[验证复核](skills/rtl-lens/references/verification.md)。
- 默认严格版和原有 `--bounded-ports` 保持可用。新增 `--bounded-deps` 单独构建，在小型文件上核对更多物理依赖。延后映射只适用于非空普通文件不超过 64 MiB、最大 ID 不超过 4096 的情况。加载后核对同批物理 ID 数量不超过 16。这个检查不能提前限制 SDK 内存使用。详见 [FSDB.md](FSDB.md)。
- 读取时检查 `through_tick`、`widths`、`recovery`。若省略上下游条件，只能说明已返回的信号。若单个组合信号仍超过依赖上限，保留观测缺口。遇到 mapping_limit 时先查哪些独立寄存器仍可读。缩短窗口无法降低文件的最大 ID。
- 核对实测请看[仿真日志与时基](skills/rtl-lens/references/transactions.md)。即使仿真器退出码为零，也应独立检查 Fatal、结束标记和实际事务数。
- 站点工具及真实工程不随包提供。小样例能确认工具连接和判定，不足以估算超大 SoC 的负载。
