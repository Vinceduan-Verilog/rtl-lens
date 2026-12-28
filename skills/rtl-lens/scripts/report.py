"""Compact Chinese evidence report. Plain local HTML without scripts or network assets."""
from html import escape
from pairs import ARMS, encoded

CSS = """
:root{color-scheme:light;--ink:#142c43;--muted:#45617b;--green:#00675e;--warn:#a13917;--line:#d6e3e9}
*{box-sizing:border-box} body{margin:0;background:#f2f5f7;color:var(--ink);font:15px/1.65 'Microsoft YaHei UI','PingFang SC',sans-serif}
main{max-width:1080px;margin:0 auto;padding:28px 30px 44px}
header{background:#102e42;color:white;padding:26px 30px 24px;border-top:5px solid #199384}
header p{color:#d9e6eb;margin:7px 0} h1{font-size:28px;line-height:1.32;margin:12px 0}
aside,.tag{letter-spacing:.06em;font-size:13px;font-weight:600}aside{color:#9ee1d3}
section{background:white;padding:19px 26px;margin-top:14px;border:1px solid var(--line)}
h2{font-size:18px;margin:0 0 9px} p{margin:7px 0} small,footer{color:var(--muted)}
table{width:100%;border-collapse:collapse;white-space:nowrap;font-variant-numeric:tabular-nums}
th,td{text-align:left;border-bottom:1px solid var(--line);padding:8px 10px;font-size:14px}
th{font-size:13px;background:#edf3f6;color:var(--muted)}.scroll{overflow:auto}
code{font:14px/1.55 Consolas,monospace;overflow-wrap:anywhere}
.pos,.tag{color:var(--green)}.neg{color:var(--warn);font-weight:700}
.hi{background:#fff1e9}.stop{background:#e7f6f3}
summary{cursor:pointer;padding:9px 0;color:var(--green);font-weight:600}
.hints{border-left:4px solid #138276;background:#f1faf8;padding:8px 14px;margin:13px 0}
.detail{font-size:13px;color:var(--muted)}.compact td{padding:6px 7px;font-size:13px}
mark{background:#ffd9be;color:#78260c;padding:0 5px}
footer{padding:14px 2px;overflow-wrap:anywhere;font-size:13px}
@media(max-width:700px){main{padding:10px}section,header{padding:16px}h1{font-size:23px}}
@media print{body{background:white;font-size:12px}main{padding:0}section,header{break-inside:avoid}details:not([open]){display:none}summary{display:none}}
"""


def val(v):
    return escape(str(v), quote=True)


def grid(head, rows, klass=""):
    out = ['<div class="scroll"><table class="' + klass + '"><thead><tr>']
    out.extend('<th>' + val(h) + '</th>' for h in head)
    out.append('</tr></thead><tbody>')
    for row, style in rows:
        out.append(f'<tr class="{style}">' + ''.join(f"<td>{x}</td>" for x in row) + '</tr>')
    out.append('</tbody></table></div>')
    return "".join(out)


def time_at(ps):
    return f"{ps / 1000:g} ns" if ps is not None else "无上升沿"


def sequence(words):
    return '<code>' + (" / ".join(map(val, words)) or "—") + '</code>'


def waveform(r):
    rows = []
    for e in r["events"]:
        style = "hi" if e["mismatch"] else "stop" if e["blocked"] else ""
        state = "未执行" if e["consumed"] is None else str(e["consumed"])
        line = f"L{e['pre_line']}" + (f" / L{e['edge_line']}" if e["edge_line"] else "")
        rows.append(([e['c'], time_at(e['pre_ps']), int(e["blocked"]), e["request"],
                      time_at(e["edge_ps"]), state, sequence(e["actual"]),
                      sequence(e["expected"]), line], style))
    return grid(("c", "沿前记录", "暂停", "请求", "执行时刻", "取走", "实际", "期望", "日志行"), rows, "compact")


def html(rec):
    groups = {a: [r for r in rec["runs"] if r["arm"] == a] for a in ARMS}
    base, fixed = groups["before-P"][0], groups["after-P"][0]
    b, a, good = base["pause"], base["resume"], fixed["resume"]
    t = rec["totals"]
    title = ("暂停时已有请求，恢复时队首提前了一项" if a["mismatch"] else
             "合法预取没有改变出队次序")
    tag = "独立五槽环形队列 · 人工变异" if a["mismatch"] else "独立五槽环形队列 · 双健康对照"
    verdict = (
        f"暂停时没有出队。{time_at(b['edge_ps'])} 沿前指针为 {b['pointer']}，同一时刻最终值为 {b['pointer_at_edge']}，输出已错。"
        f"检查器在 {time_at(a['pre_ps'])} 报错，测试台没有再执行 {time_at(a['pre_ps']+3000)} 的时钟沿。"
        if a["mismatch"] else "四格健康对照均通过。暂停时预取地址移动，逻辑队首和已消费序列不变。")
    pieces = ['<!doctype html><html lang="zh-CN"><meta charset="utf-8">',
              '<meta name="viewport" content="width=device-width,initial-scale=1">',
              '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">',
              '<title>' + title + ' · EdgeWeave 沿迹</title><style>' + CSS + '</style><main>',
              f'<header><aside>EdgeWeave 沿迹　 /　{tag}</aside><h1>{title}</h1><p>{verdict}</p>',
              f'<p>{len(rec["runs"])} 次判定　·　{t["pre"]} 次沿前检查　·　{t["edges"]} 个实际非复位上升沿　·　{t["changes"]} 条选定信号变化</p></header>']
    p, r = rec["vectors"]["P"], rec["vectors"]["R"]
    if "provenance" in rec:
        proof = {"compiled_locally": "包内设计本地编译及运行",
                 "behavior_and_parameters": "四格行为与 FAULT 参数一致，未独立鉴定编译来源"}[rec["provenance"]]
        pool = {"matched": "原池摘要和配对选择均已核回", "generated": "规则直接生成",
                "not_checked": "未提供原池，来源未复核"}.get(rec.get("pool_check"), "另见试验清单")
        binding = "预期与运行清单一致" if rec.get("expectation_bound") else "未提供预先声明的运行清单"
        pieces.append(f'<section><strong>{proof}</strong>　·　{pool}　·　{binding}</section>')
    pieces.append(f'<section><h2>独立接口核对</h2><p>permit_i 为低时暂停，want_i 的 00、01、11 分别请求 0、1、2 项。'
                  f'健康版的预取地址在暂停沿从 {fixed["pause"]["peek_before"]} 到 {fixed["pause"]["peek_at_edge"]}，未误判为消费。</p></section>')
    if rec.get("provenance") == "compiled_locally" and rec.get("plan_bundled"):
        pieces.append(' <section><a href="plan/pair.txt">两条实际输入</a>　·　<a href="plan/plan.json">选行依据</a></section>')
    if "mcp" in rec:
        count = sum(v["matched"] for v in rec["mcp"])
        line = rec["mcp"][0]["driver_line"]
        version = val(rec["mcp"][0]["info"]["server"]["version"])
        pieces.append(f'<section><h2>沿迹 MCP 复核</h2><p>本地 {version} 精简接口。'
                      f'四个独立连接核对 {count} 条变化，均指向 <code>queue.sv</code> 第 {line} 行的头指针驱动。'
                      '条件参数值由仿真确认。</p></section>')
    pieces.append('<section><h2>同一组输入，只移动请求时刻</h2>')
    pieces.append(grid(("输入", "编号", "字数", "队首位置", "暂停拍数", "写间隔", "请求偏移", "载荷种子", "延迟", "持续"),
                       [([name] + [(f"<mark>{v}</mark>" if i == 5 else v) for i, v in enumerate(row)], "")
                        for name, row in (("P 提前", p), ("R 恢复", r))]))
    pieces.append('<p class="detail">编号只关联日志。P 与 R 的动作参数仅 aux 不同。四格中每行代表一次独立仿真。</p>')
    head = ("版本 / 输入", "次数", "暂停请求", "暂停取走", "恢复取走", "恢复时的输出", "判定")
    lines = []
    old, new = ("变异版", "健康版") if a["mismatch"] else ("健康一", "健康二")
    for arm in ARMS:
        g = groups[arm]
        s = g[0]
        res = s["resume"]
        label = (old if arm.startswith("before") else new) + " / " + arm[-1]
        lines.append(([label, len(g), s["pause"]["request"], s["pause"]["consumed"],
                       res["consumed"] if res["edge_ps"] else "无执行沿", sequence(res["actual"]),
                       '<span class="neg">FAIL_HEAD</span>' if res["mismatch"] else '<span class="pos">PASS</span>'],
                       "hi" if res["mismatch"] else ""))
    pieces.append(grid(head, lines))
    pieces.append(f'<div class="hints">对照 R 也在解除暂停时请求两项。{new}在 {time_at(good["edge_ps"])} 实际取走两项。'
                  'OBS 的预计算值只用于核对意图，消费依据是实际时钟沿与引脚。</div></section>')
    if a["mismatch"]:
        pieces.append('<section><h2>三个时刻各能说明什么</h2>' + grid(("事件", "时刻", "物理证据", "可核实的结论"), [
            (["首次外显", time_at(b["edge_ps"]), f"VCD L{b['post_data_line']} / L{b['pointer_change_line']}",
              "同刻最终输出 " + sequence(b["output_final"])], "hi"),
            (["检查器首报", time_at(a["pre_ps"]), f"日志 L{a['pre_line']} / L{base['case_line']}",
              "请求 2 项，未执行消费沿"], ""),
            ([new+"消费", time_at(good["edge_ps"]), f"日志 L{good['edge_line']}", "两项按序取走"], "stop")]) +
            '<p class="detail">同刻的变化行号不代表模拟器内部事件区的先后顺序。行号来自提前请求组的两次对应运行。</p></section>')
    pieces.append('<section><h2>逐拍复查</h2>')
    for i, rr in enumerate(rec["runs"]):
        pieces.append('<details' + (" open" if not i else "") + '><summary>' +
                      val(rr["run"]) + "　" + val(rr["status"]) + '</summary>')
        pieces.append(waveform(rr))
        pieces.append(f'<p class="detail">{val(rr["scope"])}　·　CASE 行 {rr["case_line"]}　·　恢复数据取自 VCD 行 {rr["resume"]["vcd_data_line"]}。'
                      '“取走”只统计已执行沿。日志与波形摘要见 evidence.json。</p></details>')
    pieces.append('</section><footer>范围限定在已验证的端口、时钟和输入。独立队列为受控设计。'
                  '不能据此推断其他项目存在相同缺陷。本次命令未执行商业仿真或模型盲测。</footer></main></html>')
    return "\n".join(pieces)


def output_files(rec):
    return {"evidence.json": encoded(rec), "report.html": html(rec).encode("utf8")}
