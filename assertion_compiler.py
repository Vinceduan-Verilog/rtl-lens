"""Isolated in-memory pyslang worker. No elaboration inputs other than the request."""

import json
import re
import sys


# Permit only a few exact line directives. No user includes, macro expansions or definitions.
_CONDITION = r"(?:ifn?def|elsif)[ \t]+[A-Za-z_][A-Za-z0-9_]*|else|endif"
_LOCAL = re.compile(
    r"^[ \t]*\x60(?:timescale[ \t]+(?:1|10|100)[munpf]?s[ \t]*/[ \t]*(?:1|10|100)[munpf]?s"
    r"|default_nettype[ \t]+(?:wire|none)|" + _CONDITION + r")[ \t]*(?://[^\x60\n]*)?\r?$", re.M
)
_COND = re.compile(r"\x60(?:" + _CONDITION + r")\b")
_RISK = {"IndexOOB", "RangeOOB", "RangeWidthOOB", "CannotIndexScalar", "MultiBitEdge",
         "Redefinition", "RedefinitionDifferentType", "DuplicateDefinition"}
_INCOMPLETE = {"UnknownModule", "UnknownPackage", "UnknownInterface", "UnknownClassOrPackage",
               "HierarchicalRefUnknownModule", "MaxGenerateStepsExceeded",
               "ConstEvalExceededMaxSteps", "TooManyErrors"}
_SYMBOL = {"UndeclaredIdentifier", "TypoIdentifier", "NotAValue"}
_ERROR_LIMIT = 32


def _windows_limit():
    """Set the worker's commit limit before importing the optional native extension."""
    import ctypes as ct

    class ExtendedLimit(ct.Structure):
        # JOBOBJECT_EXTENDED_LIMIT_INFORMATION, including the nested basic limits.
        _fields_ = [
            ("user_times", ct.c_uint64 * 2), ("flags", ct.c_uint32),
            ("working_sets", ct.c_size_t * 2), ("processes", ct.c_uint32),
            ("affinity", ct.c_size_t), ("classes", ct.c_uint32 * 2),
            ("io_counters", ct.c_uint64 * 6), ("process_memory", ct.c_size_t),
            ("job_memory_and_peaks", ct.c_size_t * 3),
        ]

    kernel = ct.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = ct.c_void_p
    info = ExtendedLimit(flags=0x100, process_memory=512 << 20)  # JOB_OBJECT_LIMIT_PROCESS_MEMORY
    job = ct.c_void_p(kernel.CreateJobObjectW(None, None))
    # The handle stays open for the lifetime of this single-use subprocess.
    if (not job or not kernel.SetInformationJobObject(job, 9, ct.byref(info), ct.sizeof(info))
            or not kernel.AssignProcessToJobObject(job, ct.c_void_p(-1))):
        raise OSError("Cannot apply worker limits.")


def _limits():
    if sys.platform == "win32":
        _windows_limit()
    elif sys.platform.startswith("linux"):
        import resource

        for key, cap in ((resource.RLIMIT_CORE, 0), (resource.RLIMIT_AS, 512 << 20),
                         (resource.RLIMIT_CPU, 3), (resource.RLIMIT_FSIZE, 0)):
            limits = resource.getrlimit(key)
            limit = min([cap] + [v for v in limits if v != resource.RLIM_INFINITY])
            resource.setrlimit(key, (limit, limit))


def _safe(text):
    return "\0" not in text and "\x60" not in _LOCAL.sub("", text)


def _tree(sl, text, sm=None, name="target.sv"):
    sm = sm or sl.SourceManager()
    sm.setDisableLocalIncludes(True)
    sm.setDisableProximatePaths(True)
    pp = sl.parsing.PreprocessorOptions()
    pp.maxIncludeDepth = 0
    parser = sl.parsing.ParserOptions()
    parser.maxRecursionDepth = 256
    return sl.syntax.SyntaxTree.fromText(text, sm, name=name, options=sl.Bag([pp, parser]))


def _context(sl, module, source):
    """Insert only before the real endmodule token of the unique requested top."""
    if not source or not _safe(source):
        return None
    tree = _tree(sl, source)
    if any(d.isError() for d in tree.diagnostics):
        return None
    root = tree.root
    items = root.members if root.kind == sl.syntax.SyntaxKind.CompilationUnit else [root]
    modules = [m for m in items if m.kind == sl.syntax.SyntaxKind.ModuleDeclaration]
    if len({m.header.name.rawText for m in modules}) != len(modules):
        return None
    hits = [m for m in modules if m.header.name.rawText == module and not m.endmodule.isMissing]
    if len(hits) != 1:
        return None
    # SourceLocation offsets are bytes, even after a multibyte comment.
    raw = source.encode("utf8")
    offset = hits[0].endmodule.location.offset
    if not raw.startswith(b"endmodule", offset):
        return None
    return raw[:offset].decode() + "\n", "\n" + raw[offset:].decode()


def _compile(sl, tree, module, start, end, dependencies):
    cfg = sl.ast.CompilationOptions()
    cfg.maxConstantSize = 65536
    cfg.maxGenerateSteps = cfg.maxInstanceArray = 2048
    cfg.maxInstanceDepth = cfg.maxConstexprDepth = 32
    cfg.maxConstexprSteps = 65536
    cfg.maxEnumValues = 4096
    cfg.errorLimit = _ERROR_LIMIT
    if module:
        cfg.topModules = {module}
    comp = sl.ast.Compilation(sl.Bag([cfg]))
    comp.addSyntaxTree(tree)
    buffer = tree.root.sourceRange.start.buffer
    for i, source in enumerate(dependencies):
        comp.addSyntaxTree(_tree(sl, source, tree.sourceManager, f"dependency{i}.sv"))
    diagnostics = list(comp.getAllDiagnostics())
    sites = set()

    # Binding alone misses AssertionNoClock. Count source sites, not elaborated
    # instances of a generate loop. Ignore pre-existing RTL and cover properties.
    def record(assertion):
        node = assertion.astNode
        pos = node.sourceRange.start.offset
        if (node.sourceRange.start.buffer == buffer and start <= pos < end
                and node.kind == sl.ast.StatementKind.ConcurrentAssertion
                and node.assertionKind == sl.ast.AssertionKind.Assert):
            clock = assertion.semanticLeadingClock
            if clock is not None and clock.kind != sl.ast.TimingControlKind.Invalid:
                sites.add(pos)

    analysis = None
    if not comp.hasFatalErrors and not any(d.isError() for d in tree.diagnostics):
        options = sl.analysis.AnalysisOptions()
        options.maxLoopAnalysisSteps = options.maxCaseAnalysisSteps = 16384
        analysis = sl.analysis.AnalysisManager(options)
        analysis.addAssertionListener(record)
        analysis.analyze(comp)
        diagnostics.extend(analysis.getDiagnostics())
    # Some diagnostic arguments refer to AST types. Keep their native owners
    # alive until after the final diagnostic has been formatted.
    return diagnostics, len(sites), (comp, analysis)


def _symbol(diagnostic, raw, start):
    """Use the original token, never the suggested spelling or a formatted message."""
    loc = diagnostic.location
    args, spans = diagnostic.args, diagnostic.ranges
    if (not args or not isinstance(args[0], str)
            or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,39}", args[0])
            or len(spans) != 1 or spans[0].start != loc or spans[0].end.buffer != loc.buffer):
        return {}
    offset, stop = loc.offset - start, spans[0].end.offset - start
    if not 0 <= offset < stop <= len(raw) or raw[offset:stop] != args[0].encode("ascii"):
        return {}
    # Columns are one-based Unicode character positions within the proposed line.
    prefix = raw[raw.rfind(b"\n", 0, offset) + 1:offset]
    return dict(identifier=args[0], column=1 + len(prefix.decode("utf8")))


def _action_locals(sl, tree, sites):
    """Match a direct property invocation and a unique declaration in the same scope."""
    kind = sl.syntax.SyntaxKind

    def check(node):
        action = node.action.sourceRange
        hits = [item for pos, item in sites if action.start.offset <= pos < action.end.offset]
        if not hits or node.parent.kind != kind.ConcurrentAssertionMember:
            return
        expr = node.propertySpec.expr
        if expr.kind != kind.SimplePropertyExpr or expr.expr.kind != kind.SimpleSequenceExpr:
            return
        ref = expr.expr.expr
        if ref.kind == kind.InvocationExpression:
            ref = ref.left
        if ref.kind != kind.IdentifierName:
            return
        declarations = [member for member in getattr(node.parent.parent, "members", ())
                        if member.kind == kind.PropertyDeclaration
                        and member.name.rawText == ref.identifier.rawText]
        if len(declarations) != 1:
            return
        names = {d.name.rawText for var in declarations[0].variables
                 for d in var.declarators if d.kind == kind.Declarator}
        for item in hits:
            if item["identifier"] in names:
                item["scope"] = "property_local_action"

    tree.root.visit(lookup_table={kind.AssertPropertyStatement: check})


def _loop_context(sl, tree, module, context, names, path=None):
    """Find one existing nested loop chain containing every unresolved name."""
    kind = sl.syntax.SyntaxKind
    head, tail = context
    raw = head[:-1].encode("utf8")
    loops = {name: [] for name in names}
    if path is not None and (len(path) != len(names) or {i for _, i in path} != names):
        return None
    requested = {i: label for label, i in path or ()}

    def collect(node):
        name = node.identifier.rawText
        if name not in loops or node.sourceRange.start.offset >= len(raw):
            return
        owner = node.parent
        while owner is not None and owner.kind != kind.ModuleDeclaration:
            owner = owner.parent
        if owner is None or owner.header.name.rawText != module:
            return
        block = node.block
        if requested and (block.kind != kind.GenerateBlock or not block.beginName
                          or block.beginName.name.rawText != requested[name]):
            return
        span = None
        if block.kind == kind.GenerateBlock and not block.end.isMissing:
            span = (block.sourceRange.start.offset, block.end.location.offset)
        loops[name].append(span)

    tree.root.visit(lookup_table={kind.LoopGenerate: collect})
    if not all(len(spans) == 1 and spans[0] for spans in loops.values()):
        return None
    spans = [matches[0] for matches in loops.values()]
    if path and [loops[index][0] for _, index in path] != sorted(spans):
        return None
    offset = min(end for _, end in spans)
    if max(begin for begin, _ in spans) >= offset or not raw.startswith(b"end", offset):
        return None
    return raw[:offset].decode() + "\n", "\n" + raw[offset:].decode() + tail[1:]


def _check(sl, block, module, context, dependencies, complete, *, probe=False):
    code = block["text"]
    if block["standalone"]:
        mode, head, tail = "module", "", "\n"
    elif context:
        mode, (head, tail) = "indexed", context
    else:
        mode, head, tail = "fragment", "module rtl_lens_snippet;\n", "\nendmodule\n"
    tree = _tree(sl, head + code + tail)
    start = len(head.encode("utf8"))
    raw = code.encode("utf8")
    end = start + len(raw)
    indexed = mode == "indexed"
    diagnostics, analyzed, _owners = _compile(
        sl, tree, module if indexed else "", start, end, dependencies if indexed else ()
    )
    sm = tree.sourceManager
    buffer = tree.root.sourceRange.start.buffer
    engine = sl.DiagnosticEngine(sm)
    errors, context_errors, warnings, sites = [], [], [], []
    gap = analyzed != block["count"] or mode == "fragment" and bool(module)
    source_gap = indexed and not complete
    first = block["first"]
    line_offset = first - head.count("\n") - 1
    for diagnostic in diagnostics:
        loc = diagnostic.location
        external = loc.buffer != buffer
        candidate = not external and start <= loc.offset <= end
        fail = diagnostic.isError()
        name = str(diagnostic.code).partition("(")[2].rstrip(")")
        if not candidate and not fail and name not in _RISK:
            continue
        # The original syntax was checked before insertion. A missing ';' or
        # 'end' can be diagnosed on the following endmodule token or at EOF.
        boundary = (not external and mode != "module" and loc.offset > end
                    and name in ("ExpectedStatement", "ExpectedToken", "UnexpectedEndDelim"))
        if candidate or boundary:
            where = block["where"]
            line = first + code.count("\n") if boundary else sm.getLineNumber(loc) + line_offset
            msg = " ".join(engine.formatMessage(diagnostic).split())[:120]
            message = "".join(c for c in msg if c.isprintable())
        else:
            where, line = "source", sm.getLineNumber(loc)
            if not external and loc.offset > end:
                line -= 2 + code.count("\n")
            if indexed:
                source_gap = True
            message = "Check the selected source and its dependencies."
        entry = dict(where=where, line=max(1, line), code=name, message=message,
                     severity="error" if fail else "warning")
        if fail:
            if candidate and name in _SYMBOL:
                entry.update(_symbol(diagnostic, raw, start))
                if "identifier" in entry:
                    sites.append((loc.offset, entry))
            if (where == "source" or name in _INCOMPLETE
                    or mode == "fragment" and name in (
                        "UndeclaredIdentifier", "TypoIdentifier", "AssertionNoClock",
                        "UnknownClassOrPackage", "UnknownSystemName", "UnknownType"
                    )):
                context_errors.append(entry)
            else:
                errors.append(entry)
        elif name in _RISK:
            gap = True
            warnings.insert(0, entry)
        else:
            warnings.append(entry)
    if source_gap:
        context_errors.extend(errors)
        errors.clear()
    context_errors.sort(key=lambda x: x["code"] != "AssertionNoClock")
    status = ("failed" if errors else "inconclusive"
              if gap or source_gap or context_errors else "passed")
    alternate = None
    if errors and sites and not any(d.isError() for d in tree.diagnostics):
        _action_locals(sl, tree, sites)
        # Invalid action arguments can prevent analysis of the original assertion.
        # Only a complete, warning-free analysis at the new site can resolve that gap.
        if (probe and indexed and analyzed <= block["count"] and not context_errors and not warnings
                and len(errors) == len(sites) < _ERROR_LIMIT and not _owners[0].hasFatalErrors
                and all("scope" not in item for _, item in sites)):
            alternate = _loop_context(sl, tree, module, context,
                                      {item["identifier"] for _, item in sites},
                                      block.get("loop_path"))
    return mode, status, analyzed, errors, context_errors, warnings, alternate


def _batch(sl, payload, *, checkpoint=None):
    module = payload["module"]
    context = _context(sl, module, payload["source"])
    dependencies = payload["dependencies"]
    complete = payload["complete"]
    if not all(_safe(source) for source in dependencies):
        complete, dependencies = False, []
    conditional = any(_COND.search(s) for s in (payload["source"], *dependencies))
    modes, states, errors, gaps, warnings = set(), [], [], [], []
    count = analyzed = 0
    alternate = None
    for block in payload["blocks"]:
        if not _safe(block["text"]):
            continue
        conditional |= bool(_COND.search(block["text"]))
        mode, status, sites, invalid, external, notes, alternate = _check(
            sl, block, module, context, dependencies, complete,
            probe=complete and not conditional and len(payload["blocks"]) == 1,
        )
        modes.add(mode)
        states.append(status)
        count += block["count"]
        analyzed += sites
        errors.extend(invalid)
        gaps.extend(external)
        warnings.extend(notes)
    status = ("failed" if errors else "inconclusive"
              if "inconclusive" in states or not states else "passed")
    mode = next(iter(modes)) if len(modes) == 1 else "mixed" if modes else "none"
    diagnostic_list = errors + gaps + warnings
    result = dict(status=status, mode=mode, compiler="pyslang " + sl.__version__, defaults=True,
                  checked=len(states), analyzed=analyzed, assertions=count,
                  diagnostics=diagnostic_list[:3])
    if conditional:
        result["conditional"] = True
    if len(diagnostic_list) > 3:
        result["diagnostics_omitted"] = len(diagnostic_list) - 3
    if not states:
        result["reason"] = "Unsupported preprocessing or macros."
    elif status == "inconclusive":
        if "indexed" in modes and not complete:
            result["reason"] = "Incomplete dependency set or unsupported preprocessing."
        elif "fragment" in modes:
            result["reason"] = "Provide the indexed module or a complete self-contained checker."
        else:
            result["reason"] = "Check dependencies, warnings and inactive generate branches."
    if alternate:
        # Keep the full module-end failure if the optional probe hits a worker limit.
        if checkpoint:
            checkpoint(result)
        _, trial, trial_sites, _, _, trial_warnings, _ = _check(
            sl, payload["blocks"][0], module, alternate, dependencies, complete
        )
        if trial == "passed" and trial_sites == count:
            result["binding_scope_analyzed"] = trial_sites
            if trial_warnings:
                result["binding_scope_warnings"] = dict(
                    count=len(trial_warnings),
                    codes=sorted({item["code"] for item in trial_warnings})[:3],
                )
            else:
                result["binding_scope_only"] = True
            for item in errors:
                item["scope"] = "generate_index"
    return result


def _checkpoint(result):
    data = json.dumps(result, ensure_ascii=True).encode("ascii")
    sys.stdout.buffer.write(b"failed:" + data + b"\n")
    sys.stdout.buffer.flush()


def _main():
    _limits()
    payload = sys.stdin.buffer.read(2 << 20)
    try:
        import pyslang as sl
        if sl.__version__.split(".", 1)[0] != "11":
            raise ImportError
    except (ImportError, OSError, AttributeError):
        return dict(status="unavailable", reason="Optional pyslang 11 unavailable.")
    return _batch(sl, json.loads(payload), checkpoint=_checkpoint)


if __name__ == "__main__":
    sys.stdout.buffer.write(json.dumps(_main(), ensure_ascii=True).encode("ascii"))
