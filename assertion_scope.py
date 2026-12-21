"""Review transaction gating separately from timing and a caller's legal trace."""

import re

import assertion_inputs
import assertion_semantics as sem
import assertion_syntax
import assertion_timing


_NAME = r"[A-Za-z_][A-Za-z0-9_]{0,63}"
_FIELD = {"type": "string", "pattern": "^" + _NAME + "$"}
_BIT = {"type": "integer", "enum": [0, 1]}
SCHEMA = {
    "type": "object", "required": ["active"], "additionalProperties": False,
    "description": (
        "Expected transaction scope for the primary SVA. Name an unsigned one-bit active "
        "at the trigger edge (active_value defaults to 1), optionally a distinct high "
        "configuration enable, clock, edge and one-bit reset with reset_active. "
        "Include active in healthy.pre. A constructed idle control is synthetic."
    ),
    "properties": {
        "active": _FIELD, "active_value": _BIT, "enable": _FIELD, "clock": _FIELD,
        "edge": {"type": "string", "enum": ["posedge", "negedge"]},
        "reset": _FIELD, "reset_active": _BIT,
    },
    "dependentRequired": {"reset": ["reset_active"], "reset_active": ["reset"]},
}
_CLOCK = re.compile(r"@\s*\(\s*(posedge|negedge)\s+(\w+)\s*\)")
_CONFIG = {"cfg", "config", "configuration", "ctrl", "control", "en", "enable", "enabled",
           "feature", "mask", "mode", "option", "param", "params", "sel", "select"}
_EVENT = {"accept", "active", "busy", "commit", "done", "fire", "idle", "issue", "launch",
          "pending", "ready", "start", "valid"}


def validate(spec):
    if (not isinstance(spec, dict) or "active" not in spec
            or spec.keys() - SCHEMA["properties"].keys()):
        raise ValueError("Supply scope.active and optional transaction controls.")
    names = [spec[k] for k in ("active", "enable", "clock", "reset") if k in spec]
    if (any(not isinstance(k, str) or not re.fullmatch(_NAME, k) for k in names)
            or len(set(names)) != len(names)):
        raise ValueError("Use distinct, plain signal names in scope.")
    if ("reset" in spec) != ("reset_active" in spec):
        raise ValueError("Supply scope.reset and reset_active together.")
    if any(type(v) is not int or v not in (0, 1)
           for v in (spec.get("active_value", 1), spec.get("reset_active", 0))):
        raise ValueError("Use 0 or 1 for scope polarities.")
    if spec.get("edge", "posedge") not in ("posedge", "negedge"):
        raise ValueError("Use posedge or negedge in scope.edge.")


def _names(node):
    if node and node[0] == "name":
        yield node[1]
    elif node:
        for child in node[1:]:
            if isinstance(child, tuple):
                yield from _names(child)


def _config_like(name):
    # Names are a prompt to inspect the design, never an assignment of roles.
    parts = set(re.findall("[a-z]+", re.sub("([a-z])([A-Z])", r"\1_\2", name).lower()))
    return bool(parts & _CONFIG) and not parts & _EVENT


def _truth(node, facts, field=None, bit=None):
    """Use only RTL constants and the scalar fixed at this edge."""
    frame = {k: sem._Word(*facts[k]) for k in set(_names(node))
             if k in facts and facts[k][2] is not None}
    if field is not None:
        frame[field] = sem._Word(1, False, bit)
    replay = sem._Replay([{}, frame, {}])

    def forced(term):
        op = term[0]
        if op == "not":
            x = forced(term[1])
            return None if x is None else not x
        if op in ("&&", "||"):
            # A decisive term still applies when the other term is unknown.
            decisive = op == "||"
            values = [forced(child) for child in term[1:]]
            if decisive in values:
                return decisive
            return None if None in values else not decisive
        if op == "literal":
            return bool(sem._literal(term[1], None).bits)
        try:
            bits = replay.word(term, 1).bits
        except ValueError:
            return None
        return None if bits is None else bool(bits)

    result = forced(node)
    return None if replay.notes else result


def _gate(trigger, disable, spec, facts):
    fixed = _truth(trigger, facts)
    if fixed is not None:
        return "unconditional" if fixed else "never"
    names = {k for k in _names(trigger) if facts.get(k, (0, False, None))[2] is None}
    if not spec:
        if names and all(map(_config_like, names)):
            return "possible_config_only"
        return "unverified"
    field, value = spec["active"], spec.get("active_value", 1)
    if field not in names:
        if field in _names(disable):
            return "disable_only"
        return "config_only" if names == {spec.get("enable")} else "missing"
    on = _truth(trigger, facts, field, value)
    off = _truth(trigger, facts, field, 1 - value)
    if on is False:
        return "never" if off is False else "opposite"
    return "guarded" if off is False else "unverified"


def _reset(disable, spec, facts):
    if not disable:
        return "missing" if "reset" in spec else "implicit"
    fixed = _truth(disable, facts)
    if fixed is not None:
        return "always_disabled" if fixed else "never_disabled"
    if "reset" not in spec:
        return "present"
    field, value = spec["reset"], spec["reset_active"]
    if field not in _names(disable):
        return "missing"
    on = _truth(disable, facts, field, value)
    off = _truth(disable, facts, field, 1 - value)
    if off is True:
        return "always_disabled" if on is True else "opposite"
    return "guarded" if on is True else "unverified"


def _clock(text, spec, line, samples):
    declared = _CLOCK.search(text)
    if not declared:
        return "implicit"
    edge, name = declared.groups()
    if spec.get("clock", name) != name or spec.get("edge", edge) != edge:
        return "mismatch"
    if line is None:
        return "explicit"
    # Never borrow the polarity or clock from a different line at the same time.
    rows = [row for row in samples if row.get("line") == line]
    ref = assertion_timing._sample(rows[0]) if len(rows) == 1 and not rows[0].get("clipped") else None
    if not ref or ref[3] or not assertion_timing._pre(ref[2]):
        return "unverified"
    _, clock, polarity = ref[1]
    if clock != name or (polarity and polarity != ("rise" if edge == "posedge" else "fall")):
        return "mismatch"
    return "matched" if polarity else "unverified"


def _controls(spec, healthy, scanned):
    facts, arrays = scanned
    frames = sem._frames(healthy) if healthy is not None else []
    for role in ("active", "enable", "reset"):
        key = spec.get(role)
        if not key:
            continue
        if key in arrays or facts.get(key, (1, False, None)) != (1, False, None):
            raise ValueError
        for frame in frames:
            if any(k.startswith(key + "[") for k in frame):
                raise ValueError
            word = frame.get(key)
            if word and (word.lower_bound > 1 or word.signed):
                raise ValueError


def _idle(text, parsed, spec, healthy, scanned):
    """Status is at pre. The result can still be cancelled on the next edge."""
    disable, trigger, op, _ = parsed
    base = healthy or {}
    if not isinstance(base.get("pre"), dict):
        base = {"pre": base}
    frames = {k: dict(v) for k, v in base.items()}
    changes = {}

    def put(phase, key, value):
        row = frames.setdefault(phase, {})
        if key in row and sem._observation(row[key]).bits == value:
            return
        sized = any(key in f and sem._observation(f[key]).width for f in frames.values())
        row[key] = f"1'b{value}" if sized else value
        changes[f"{phase}.{key}"] = row[key]

    put("pre", spec["active"], 1 - spec.get("active_value", 1))
    if healthy is None:
        if "enable" in spec:
            put("pre", spec["enable"], 1)
        if "reset" in spec:
            put("pre", spec["reset"], 1 - spec["reset_active"])
            if op == "|=>":
                put("next", spec["reset"], 1 - spec["reset_active"])
    out = dict(status="unknown", result="unknown", changes=changes,
               synthetic=bool(changes), source="synthetic" if changes else "caller_healthy")
    sample, info = assertion_inputs.complete(text, frames, scanned=scanned)
    if sample is None or info.get("unresolved_layout"):
        return out
    try:
        replay = sem._Replay(sem._frames(sample))
        off = replay.word(disable, 1).bits if disable else 0
        gate = replay.word(trigger, 1).bits
        if off:
            out["status"] = "disabled"
        elif off == 0 and gate is not None:
            out["status"] = "triggered" if gate else "vacuous"
        out["result"] = sem._attempt(replay, *parsed)
    except ValueError:
        # Preserve provenance even for an unsupported history depth or operand.
        pass
    return out


def review(text, args, *, samples=(), scanned=None):
    """Report local risks. Never infer a legal trace, transaction ID or failure time."""
    spec = args.get("scope", {})
    healthy = args.get("healthy")
    scanned = scanned or ({}, {})
    if "scope" in args:
        validate(spec)
    try:
        parsed = assertion_syntax.parse(text)
        disable, trigger, op, _ = parsed
        if spec:
            _controls(spec, healthy, scanned)
        gate = _gate(trigger, disable, spec, scanned[0])
        reset = _reset(disable, spec, scanned[0])
        clock = _clock(text, spec, args.get("assertion", {}).get("line"), samples)
    except ValueError:
        return dict(status="unknown", actions=[
            "Check the primary implication and each unsigned one-bit control against RTL."
        ])
    actions = []
    out = dict(status="review_required", gate=gate, reset=reset, clock=clock, actions=actions)
    if gate in ("possible_config_only", "config_only"):
        actions.append("Configuration may persist in idle. Check for a sampled task start "
                       "or valid transaction window in the antecedent.")
    elif gate in ("opposite", "never"):
        actions.append("Check trigger polarity. Exercise a legal active transaction.")
    elif gate == "disable_only":
        actions.append("Review disable iff cancellation separately from sampled task gating.")
    elif gate not in ("guarded", "unverified") or (gate == "unverified" and spec):
        actions.append("Require the sampled task start or valid window on every trigger path.")
    if spec:
        idle = _idle(text, parsed, spec, healthy, scanned)
        out["idle"] = idle
        if idle["status"] == "triggered":
            actions.append("The idle probe triggers. Verify legal idle behavior and gate the "
                           "antecedent if required. No measured failure inferred.")
    if clock == "mismatch":
        actions.append("Reconcile the SVA clock and edge with the selected monitor and scope.")
    if reset not in ("implicit", "present", "guarded"):
        actions.append("Check disable iff against reset polarity and cancellation across edges.")
    if actions:
        out["status"] = "risk"
    if not spec:
        actions.append("Identify the sampled launch or active window. Supply scope.active "
                       "and healthy.pre for an idle probe.")
    elif out["idle"]["status"] == "unknown":
        actions.append("Supply healthy.pre gate inputs and reset, plus past/next as needed.")
    if clock in ("implicit", "unverified") or reset == "implicit":
        actions.append("Verify clock, edge and reset defaults before binding to monitor samples.")
    if op == "|=>":
        actions.append("Test adjacent tasks. Verify the next sample refers to the intended owner.")
    return out
