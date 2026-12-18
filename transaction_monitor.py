"""Emit a simulation-only, independent local ownership monitor. No RTL or file access."""

import re
from copy import deepcopy

DEFAULT_BINDINGS = {
    "slots": 16,
    "clock": "clk",
    "reset_n": "rst_n",
    "pick": "pick_fire",
    "pick_slot": "pick_slot",
    "accept": "accept_fire",
    "accept_slot": "accept_slot",
    "retire": [{"fire": "retire_fire", "slot": "retire_slot"}],
}

_KEYWORDS = """
accept_on alias always_comb always_ff always always_latch and assert assign assume automatic
before begin bind bins binsof bit break bufif0 bufif1 buf byte chandle case casex casez cell
checker class clocking cmos config const constraint context continue covergroup cover coverpoint
cross deassign defparam default design disable dist do edge else endcase endchecker endclass
endclocking endconfig endfunction endgenerate endgroup endinterface end endmodule endpackage
endprimitive endprogram endproperty endsequence endspecify endtable endtask enum event eventually
expect export extends extern final first_match for force foreach forever forkjoin fork function
genvar generate global highz0 highz1 if ifnone iff ignore_bins illegal_bins implements implies
import inout incdir include initial input inside instance int integer interconnect interface
intersect join_any join join_none large let liblist library local localparam logic longint
macromodule matches medium modport module nand negedge nettype new nexttime nmos noshowcancelled
nor notif0 notif1 not null or output package packed parameter pmos posedge primitive priority
program property protected pull0 pull1 pulldown pullup pulsestyle_ondetect pulsestyle_onevent
pure randc randcase rand randsequence rcmos real realtime ref reg reject_on release repeat
restrict return rnmos rpmos rtranif0 rtranif1 rtran s_always s_eventually s_nexttime s_until
s_until_with scalared sequence shortint shortreal showcancelled signed small soft solve specparam
specify static string strong0 strong1 strong struct super supply0 supply1 sync_accept_on
sync_reject_on table tagged task this throughout time timeprecision timeunit tranif0 tranif1
tran tri0 tri1 triand tri trior trireg type typedef uwire union unique0 unique unsigned until
until_with untyped use var vectored virtual void wand wor wait wait_order weak0 weak1 weak while
wildcard wire with within xnor xor
"""
_RESERVED = frozenset(_KEYWORDS.split())
_INDEX = r"(?:0|[1-9][0-9]{0,5})"
_REF = r"[A-Za-z_][A-Za-z_0-9]{0,31}(?:\[" + _INDEX + "(?::" + _INDEX + r")?\])?"
_SIGNAL = {"type": "string", "pattern": "^" + _REF + "$", "maxLength": 47}
_PROPS = {
    **{
        k: _SIGNAL
        for k in (
            "clock",
            "reset_n",
            "pick",
            "pick_slot",
            "accept",
            "accept_slot",
            "flush",
            "pause",
            "busy",
        )
    },
    "slots": {"type": "integer", "minimum": 1, "maximum": 4096},
    "max_owners": {"type": "integer", "minimum": 1, "maximum": 2147483647},
    "retire": {
        "type": "array",
        "minItems": 1,
        "maxItems": 4,
        "items": {
            "type": "object",
            "properties": {"fire": _SIGNAL, "slot": _SIGNAL},
            "required": ["fire", "slot"],
            "additionalProperties": False,
        },
    },
}
MONITOR_SCHEMA = {
    "description": "Use {} for a template or supply every required binding. Local names "
    "may have a constant index or range. Use one real retirement pulse per lane.",
    "type": "object",
    "properties": _PROPS,
    "additionalProperties": False,
    "anyOf": [{"maxProperties": 0}, {"required": list(DEFAULT_BINDINGS)}],
}


def _signal(name):
    if (
        type(name) is not str
        or not re.fullmatch(_REF, name)
        or name.startswith(("rl_", "RL_", "rtl_lens_ownership"))
        or name.partition("[")[0] in _RESERVED
    ):
        raise ValueError("Expected a local signal with optional constant index or range.")


def validate_monitor(b):
    """Validate an explicit monitor request, including the empty template request."""
    if type(b) is dict and not b:
        return
    if type(b) is not dict or set(b) - _PROPS.keys() or DEFAULT_BINDINGS.keys() - b.keys():
        raise ValueError("Use {} or complete transaction monitor bindings.")
    for key, value in b.items():
        if key in ("slots", "max_owners"):
            if type(value) is not int or not 1 <= value <= _PROPS[key]["maximum"]:
                raise ValueError("Invalid monitor " + key + ".")
        elif key == "retire":
            if type(value) is not list or not 1 <= len(value) <= 4:
                raise ValueError("Use 1..4 retirement lanes.")
            for lane in value:
                if type(lane) is not dict or lane.keys() != {"fire", "slot"}:
                    raise ValueError("Each retirement lane needs fire and slot.")
                _signal(lane["fire"])
                _signal(lane["slot"])
            pulses = {re.sub(r"\[([0-9]+):\1\]", r"[\1]", lane["fire"]) for lane in value}
            if len(pulses) != len(value):
                raise ValueError("Repeated retirement pulse.")
        else:
            _signal(value)


def _checks(clock, rules, covers):
    # Use identical sampled predicates for both assertion dialects.
    lines = ["`ifdef __ICARUS__", f"  always @(posedge {clock}) begin"]
    for label, predicate in rules.items():
        lines.append(f'    assert ({predicate}) else $error("RTL_LENS {label} %m");')
    lines += ["  end", "`else"]
    for label, predicate in rules.items():
        lines.append(f"  rl_{label}: assert property (@(posedge {clock}) {predicate});")
    for label, predicate in covers.items():
        lines.append(f"  rl_cov_{label}: cover property (@(posedge {clock}) {predicate});")
    lines.append("`endif")
    return "\n".join(lines)


def _emit(b):
    clock = b["clock"]
    slots = b["slots"]
    slot_bits = max(1, (slots - 1).bit_length())
    limit = b.get("max_owners", 65535)
    flush = b.get("flush", "1'b0")
    pause = b.get("pause", "1'b0")
    events = [("p", b["pick"], b["pick_slot"]), ("a", b["accept"], b["accept_slot"])]
    events += [(f"d{i}", x["fire"], x["slot"]) for i, x in enumerate(b["retire"])]
    widths = [f"$bits({s}) == 1" for s in (clock, b["reset_n"], flush, pause)]
    aliases, valid, drops = [], [], []
    for tag, fire, slot in events:
        widths += [
            f"$bits({fire}) == 1",
            f"$bits({slot}) >= {slot_bits} && $bits({slot}) <= 32",
        ]
        aliases += [
            f"  wire rl_{tag} = {fire};",
            f"  wire [31:0] rl_{tag}s = 32'($unsigned({slot}));",
        ]
        valid.append(f"((rl_{tag} === 0) || ((rl_{tag} === 1) && (rl_{tag}s < 32'd{slots})))")
        if tag.startswith("d"):
            drops.append(f"32'(rl_{tag} && rl_{tag}s == rl_i)")
    busy = ""
    rules = {
        "control": "rl_ctrl_ok",
        "initialized": "rl_clear || rl_ready",
        "event_valid": "!rl_run || rl_valid",
        "underflow": "!rl_eval || !(|rl_under)",
        "overflow": "!rl_eval || !(|rl_over)",
        "pick_free": "!rl_check || !rl_p || !rl_left[rl_ps]",
        "accept_free": "!rl_check || !rl_a || !rl_left[rl_as]",
    }
    if "busy" in b:
        busy = f"  wire [RL_N-1:0] rl_busy = {b['busy']};\n"
        widths.append(f"$bits({b['busy']}) == RL_N")
        rules["busy_held"] = "!rl_check || !(|(rl_live & ~rl_busy))"
    covers = {
        "pick": "rl_check && rl_p",
        "accept": "rl_check && rl_a",
        "release": "rl_check && |rl_live && |(rl_live & ~rl_left)",
        "handoff": "rl_check && rl_p && rl_live[rl_ps] && !rl_left[rl_ps]",
    }
    signals = "\n".join(aliases)
    layout = " &&\n        ".join(widths)
    inputs = " &&\n        ".join(valid)
    releases = " +\n        ".join(drops)
    return f"""// Simulation only. Insert once inside the module after its signal declarations.
// Sample at posedge before NBA. Reset/flush clears local history, pause holds it.
if (1) begin : rtl_lens_ownership
  localparam int RL_N = {slots};
  localparam logic [31:0] RL_MAX = 32'd{limit};
  initial if (!({layout})) $fatal(1, "RTL_LENS binding width");
  wire rl_reset_n = {b["reset_n"]};
  wire rl_flush = {flush};
  wire rl_pause = {pause};
{signals}
{busy}  wire [RL_N-1:0] rl_live, rl_left, rl_under, rl_over;
  bit rl_ready = 0;
  wire rl_clear = (rl_reset_n === 0) || (rl_flush === 1);
  wire rl_ctrl_ok = rl_clear || (^{{rl_reset_n, rl_flush, rl_pause}} !== 1'bx);
  wire rl_run = rl_ready && rl_ctrl_ok && !rl_clear && !rl_pause;
  wire rl_valid = ({inputs}) === 1'b1;
  wire rl_eval = rl_run && rl_valid;
  wire rl_check = rl_eval && !(|rl_under);
  wire rl_update = rl_check && !(|rl_over);

  // A broken history stays invalid until the next known empty boundary.
  always @(posedge {clock}) begin
    if (rl_clear) rl_ready <= 1;
    else if (!rl_ctrl_ok || (rl_run && !rl_update)) rl_ready <= 0;
  end

  // Remove every real retirement before either check. Count even illegal accepts.
  for (genvar rl_i = 0; rl_i < RL_N; rl_i++) begin : rl_slot
    logic [31:0] rl_count;
    wire [31:0] rl_drop = {releases};
    wire rl_add = rl_a && rl_as == rl_i;
    assign rl_live[rl_i] = rl_count != 0;
    assign rl_left[rl_i] = rl_count > rl_drop;
    assign rl_under[rl_i] = rl_count < rl_drop;
    assign rl_over[rl_i] = rl_add && rl_count == RL_MAX && rl_drop == 0;
    always @(posedge {clock}) begin
      if (rl_clear) rl_count <= 0;
      else if (rl_update) rl_count <= rl_count - rl_drop + 32'(rl_add);
    end
  end

{_checks(clock, rules, covers)}
`ifdef RTL_LENS_TRACE
  always @(posedge {clock}) begin
    if (rl_check && rl_p)
      $display("RTL_LENS pick %0.1f %0d %b %b %m", $realtime, rl_ps, rl_left[rl_ps], rl_live[rl_ps]);
    if (rl_check && rl_a)
      $display("RTL_LENS accept %0.1f %0d %b %b %m", $realtime, rl_as, rl_left[rl_as], rl_live[rl_as]);
  end
`endif
end
"""


def emit_monitor(bindings=None):
    """Return source as data. Binding names are never interpreted as SV expressions."""
    if bindings is not None:
        validate_monitor(bindings)
    template = not bindings
    selected = DEFAULT_BINDINGS if template else bindings
    if template:
        validate_monitor(selected)
    source = _emit(selected)
    if len(source) > 8192:
        raise ValueError("Monitor too large. Use shorter local signal aliases.")
    return {
        "language": "SystemVerilog",
        "placement": "module_body",
        "template": template,
        "bindings": deepcopy(selected),
        "source": source,
        "assumptions": [
            "Map local signals before compilation. Use a single clock and stable pre-edge inputs.",
            "Start with sampled reset_n low or flush high. Either discards all local owners.",
            "Pause freezes every event. Omit it when any channel can still drain.",
            "One pick and one accept per edge. Only actual final retirements release slots.",
            "Supply unsigned 0-based slots up to 32 bits and busy[slots-1:0] if available.",
            "Counts per slot assume correct retirement identities. No ID, replay or data check.",
            "Invalid history requires a new reset/flush. Check covers or define RTL_LENS_TRACE.",
        ],
    }
