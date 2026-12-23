"""Bounded source-path queries on named connections and combinational assignments."""

from collections import deque, namedtuple
import json
import re
import sqlite3

from lex_sv import IDENT
from navigate import _LITERAL, names

# Each stack frame is (parent type, instance name, instance fact ID). When a
# query starts below the top, the original occurrence acquires a longer path
# every time we climb above our previous root.
_Node = namedtuple("_Node", "module signal stack origin")
_LIMITS = {"depth", "limit", "node_limit", "query_timeout", "output_limit",
           "clipped_expression", "clipped_binding"}
_BOUNDARIES = {"clock_or_storage", "initial_or_final"}
_UNKNOWN_EXPR = re.compile(r"[\x60\\\[\].]|::")
_BOUNDARY = (
    "One candidate in indexed sources, not elaborated. Same-type endpoints refer to the "
    "same occurrence. Other types match any connected occurrence. Wave paths are relative "
    "to a module type. No bit resolution or generate expansion. Stops can affect other branches. "
    "Absence is inconclusive."
)


class _Cut(Exception):
    pass


def _label(module, signal):
    return module + "." + signal


def _path(stack, signal):
    return ".".join([frame[1] for frame in stack] + [signal])


def _size(result):
    return len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode("utf8"))


class _Path:
    def __init__(self, walk, module, signal, to_module, to_signal):
        self.walk = walk
        self.r = walk.r
        self.start = _Node(module, signal, (), ())
        self.goal = (to_module, to_signal)
        self.stops, self.needs_full = set(), set()
        self.examined = 0
        self.readers = walk.readers

    def _charge(self):
        if self.examined >= self.walk.limit:
            self.stops.add("limit")
            raise _Cut
        self.examined += 1

    def _ready(self, module):
        if not IDENT.fullmatch(module) or len(module) >= 256:
            self.stops.add("unsupported_context")
            return False
        status, full = self.walk._module(module)
        if status != "unique":
            self.stops.add("missing_module" if status == "missing" else "ambiguous_module")
        elif not full:
            self.needs_full.add(module)
            self.stops.add("needs_full")
        else:
            return True
        return False

    def _parameter(self, module, name):
        return (
            self.r.db.execute(
                "SELECT 1 FROM fact WHERE scope=? AND kind IN ('parameter','localparam') AND name=? LIMIT 1",
                (module, name),
            ).fetchone()
            is not None
        )

    def _dependencies(self, row):
        controls = row.get("controls", ())
        target = row.get("target")
        if target in ("always_ff", "always_latch") or any(k == "event" for k, _ in controls):
            self.stops.add("clock_or_storage")
            return {}
        if target in ("initial", "final", "declaration"):
            self.stops.add("initial_or_final")
            return {}
        if target not in ("assign", "always_comb", "always") or (controls and target == "assign"):
            self.stops.add("unsupported_context")
            return {}
        refs = {}
        for role, expr in [("rhs", row.get("detail", ""))] + [("guard", v) for _, v in controls]:
            # Keep the source-only mode conservative around partial selectors,
            # macros, scoped references, clipped expressions and function calls.
            if _UNKNOWN_EXPR.search(expr) or re.search(r"[\w$]\s*\(", expr):
                self.stops.add("complex_expression")
                continue
            for net in names(expr):
                refs.setdefault(net, (role, expr))
        return refs

    def _local(self, node):
        m, s = node.module, node.signal
        for row in self.walk._drivers(m, s, self.walk.limit - self.examined):
            self._charge()
            if not self.walk._active(row):
                continue
            refs = self._dependencies(row)
            if self.readers:
                refs = {row["name"]: refs[s]} if s in refs else {}
            for i, (net, (role, expr)) in enumerate(refs.items()):
                if i:
                    self._charge()
                if net == s:
                    continue
                if len(net) >= 256 or not IDENT.fullmatch(net):
                    self.stops.add("unsupported_context")
                    continue
                if self._parameter(m, s if self.readers else net):
                    continue
                yield (
                    node._replace(signal=net),
                    dict(
                        kind="driver",
                        target=row["target"],
                        file=row["file"],
                        line=row["line"],
                        basis=dict(definition="unique", relation=role),
                        detail=expr,
                        **({"config_state": row["config_state"]} if "config_state" in row else {}),
                    ),
                )

    def _binding(self, inst, owner, row, directions):
        if not self.walk._active(row, inst):
            return None
        child, parent = inst["target"], inst["scope"]
        if not self._ready(child) or not self._ready(parent):
            return None
        if len(directions) != 1 or not directions.issubset({"input", "output"}):
            self.stops.add("unknown_direction")
            return None
        context = inst.get("detail", "")
        if context and not (context.startswith("#(") and context.endswith(")")):
            self.stops.add("unsupported_context")
            return None
        if not row.get("detail") or _LITERAL.fullmatch(row["detail"]):
            return None
        if any(
            not IDENT.fullmatch(n) or len(n) >= 256
            for n in (inst["name"], row["detail"], row["target"])
        ):
            self.stops.add("complex_binding")
            return None
        if self._parameter(parent, row["detail"]):
            return None
        # Check a single alternate preprocessor arm. More copies remain ambiguous.
        others = self.r.facts(
            "f.scope=? AND f.kind='instance' AND f.name=? AND f.id<>?",
            [parent, inst["name"], owner],
            2,
        )
        if (
            len(others) > 1
            or any(self.walk._active(other) for other in others)
            or self.r.db.execute(
                "SELECT 1 FROM fact WHERE owner=? AND kind='bind' AND target=? LIMIT 1 OFFSET 1",
                (owner, row["target"]),
            ).fetchone()
        ):
            self.stops.add("ambiguous_binding")
            return None
        return dict(
            kind="bind",
            instance=inst["name"],
            file=row["file"],
            line=row["line"],
            **({"config_state": row["config_state"]} if "config_state" in row else {}),
            basis=dict(
                definition="unique",
                peer_definition="unique",
                relation="named_port",
                direction=next(iter(directions)),
            ),
        )

    def _children(self, node):
        m, s = node.module, node.signal
        for row, inst, owner, dirs in self.r._child_ports(
            m,
            s,
            self.readers,
            self.walk.limit - self.examined,
            self.walk.notes,
            self.walk._direction,
        ):
            self._charge()
            edge = self._binding(inst, owner, row, dirs)
            if edge:
                frame = (m, inst["name"], owner)
                child = inst["target"]
                yield (
                    _Node(child, row["target"], node.stack + (frame,), node.origin),
                    dict(edge, child=child),
                )

    def _parents(self, node):
        m, s, stack, origin = node
        dirs = self.walk._direction(m, s)
        if not dirs.intersection({"inout", "ref", "output" if self.readers else "input"}):
            return
        # Bound the number of physical sites consulted even when the formal is
        # open, positional, or absent from a million generated instances.
        if stack:
            sites = self.r.facts("f.id=? AND f.kind='instance'", [stack[-1][-1]], 1, numbered=True)
        else:
            sites = self.r.facts(
                "f.kind='instance' AND f.target=?",
                [m],
                self.walk.limit - self.examined + 1,
                numbered=True,
            )
        for inst in sites:
            self._charge()
            owner, parent = inst["seq"], inst["scope"]
            if not self._ready(parent):
                continue
            rows = self.r.facts("f.kind='bind' AND f.owner=? AND f.target=?", [owner, s], 1)
            if not rows:
                if self.r.db.execute(
                    "SELECT 1 FROM fact WHERE owner=? AND kind='bind' AND (target='*' OR target GLOB '#*') LIMIT 1",
                    (owner,),
                ).fetchone():
                    self.stops.add("non_named_binding")
                continue
            row = rows[0]
            edge = self._binding(inst, owner, row, dirs)
            if edge:
                frame = (parent, inst["name"], owner)
                new_origin = origin if stack else (frame,) + origin
                yield (
                    _Node(parent, row["detail"], stack[:-1], new_origin),
                    dict(edge, parent=parent),
                )

    def _edges(self, node):
        yield from self._local(node)
        yield from self._children(node)
        yield from self._parents(node)

    def _search(self):
        start_ready, goal_ready = self._ready(self.start.module), self._ready(self.goal[0])
        if not (start_ready and goal_ready):
            return
        queue = deque([(self.start, [])])
        seen = {self.start}
        while queue:
            node, steps = queue.popleft()
            if len(steps) == self.walk.depth:
                self.stops.add("depth")
                continue
            for dest, edge in self._edges(node):
                if dest in seen:
                    continue
                edge.update(
                    at=_label(node.module, node.signal),
                    to=_label(dest.module, dest.signal),
                    hop=len(steps) + 1,
                )
                if (dest.module, dest.signal) == self.goal and (
                    dest.module != self.start.module or dest.stack == dest.origin
                ):
                    return dest, steps + [edge]
                if len(seen) >= 48:
                    self.stops.add("node_limit")
                    raise _Cut
                seen.add(dest)
                queue.append((dest, steps + [edge]))

    def run(self):
        match = None
        try:
            match = self._search()
        except _Cut:
            pass
        except sqlite3.OperationalError as exc:
            if str(exc) != "interrupted":
                raise
            self.stops.add("query_timeout")

        self.stops.update(self.walk.stops)
        if any(n.startswith(("Positional port", "Wildcard ports")) for n in self.walk.notes):
            self.stops.add("non_named_binding")
        if any(n.startswith("Further bindings") for n in self.walk.notes):
            self.stops.add("limit")
        result = dict(
            view="signal_path",
            direction="readers" if self.readers else "drivers",
            start=_label(self.start.module, self.start.signal),
            goal=_label(*self.goal),
            depth=self.walk.depth,
            examined=self.examined,
            steps=[],
            boundary=_BOUNDARY,
            needs_full=sorted(self.needs_full)[:6],
            notes=[s[:200] for s in sorted(self.walk.notes)[:4]],
            stops=sorted(self.stops),
            truncated=bool(self.stops & _LIMITS),
        )
        if match:
            end, steps = match
            result.update(
                status="found",
                steps=steps,
                wave_root=end.stack[0][0] if end.stack else end.module,
                start_path=_path(end.origin, self.start.signal),
                end_path=_path(end.stack, end.signal),
            )
        elif self.stops & _LIMITS:
            result["status"] = "interrupted"
        elif self.stops - _BOUNDARIES:
            result["status"] = "unknown"
        elif self.stops:
            result["status"] = "interrupted"
        else:
            result["status"] = "no_path"

        # Leave space for freshness and managed hints. Never return half a path.
        if _size(result) > 10000:
            for row in result["steps"]:
                row.pop("detail", None)
        if _size(result) > 10000:
            result.update(status="interrupted", steps=[], stops=["output_limit"], truncated=True)
            for key in ("wave_root", "start_path", "end_path"):
                result.pop(key, None)
        return result


def find_path(walk, module, signal, to_module, to_signal):
    if to_signal is None:
        raise ValueError("to_module requires to_signal")
    if to_module is None:
        to_module = module
    if any(
        not isinstance(v, str) or not IDENT.fullmatch(v) or len(v) >= 256
        for v in (module, signal, to_module, to_signal)
    ):
        raise ValueError("Path endpoints require base identifiers shorter than 256 characters")
    if (module, signal) == (to_module, to_signal):
        raise ValueError("Choose two distinct signal endpoints")
    if not 1 <= walk.depth <= 10 or not 1 <= walk.limit <= 40:
        raise ValueError("Expected path depth in 1..10 and limit in 1..40")
    return _Path(walk, module, signal, to_module, to_signal).run()
