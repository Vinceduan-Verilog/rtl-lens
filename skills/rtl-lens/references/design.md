# 限定范围，再追到改动点

按目标 IP 的真实文件清单查。托管库状态未知时用 `index_status(check=true)`，用 `project_files` 查同名文件和深度。仅在授权且空库或已过期时刷新。长任务可用 `index_status(wait_seconds=5)` 等待。预建只读库缺深度时说明缺哪个文件。

- 巨型工程先用 `units` 定位，`index_focus(file="rtl/top.v",tier="map")` 提升顶层后用 `hierarchy(module="top",grouped=true)`。追线或查 UVM 时只把相关文件提升到 `full`。超出单文件上限先搜有辨识度的字面量。
- 托管模式用 `search_file(text=["wr_en","rd_en"],context=3)` 最多合查八项。目录用 contains，精确文件用 file。`snippet` 最多七个附加位置，省略 file 继承主文件。合查每处 context 为 0..24。明确允许裁剪且工具支持时才加 `cap_context=true`。检查每个文件的 `context_adjustments`、truncated 和实际覆盖，向用户标明裁剪。需要完整大窗口时单点读取。
- 改使能时列出写入条件、直接消费者及要回归的边界。沿具名端口核实实例。宏、generate、位置连接、参数覆盖和同名 SVH 以真实编译配置为准。查生成物用 `origin(module="top")` 看 .f 清单关联，再用 `scripts` 找 Ruby 或 Perl 模板和写文件线索。只给候选与依据。

例如在随包 example 工程中，`snippet` 可合读两处实例和一个 UVM 报告点。跨文件结果还要看 sources。

```json
{"file":"rtl/stream_top.sv","line":15,"context":1,"windows":[{"line":21},{"file":"tb/stream_pkg.sv","line":18}]}
```

没有匹配的 MCP 时，在可信工具目录用已有独立库。仅获授权新建索引时执行第一条。换成实际根目录、清单、顶层和独立数据库路径。若还要查验证事实，建库时另加 `--detail tb/stream_pkg.sv`。更新时保留原范围及其他升档参数。

```sh
python3 -I -B lens.py index --root example -f design.f --mode units --structure rtl/stream_top.sv --db "$DB"
python3 -I -B lens.py query --db "$DB" hierarchy module=stream_top grouped=true
```
