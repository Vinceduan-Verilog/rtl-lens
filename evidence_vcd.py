"""Read four-state VCD changes without elaborating the design or inferring edges."""

import re

_MAX_NAMES = 8192
_MAX_WIDTH = 2048
_MAX_TOKENS = 300000
_MAX_EVENTS = 120000
_BITS = re.compile("[01xXzZ]+")


def _tokens(lines, warn):
    remaining = _MAX_TOKENS
    for line, _, text in lines:
        if text is None:
            warn("VCD stopped at a missing physical line.")
            return
        for token in text.split():
            if remaining == 0:
                warn("VCD token budget exhausted. Later events may be missing.")
                return
            remaining -= 1
            yield line, token


def _body(tokens, warn):
    """Consume a whole directive. Keep only short declaration arguments."""
    words = []
    for _, tok in tokens:
        if tok == "$end":
            return words
        if len(words) < 8:
            words.append(tok)
    warn("Unterminated VCD directive.")
    return None


def _header(tokens, warn, unit):
    scopes = []
    names = {}
    count = 0
    for _, op in tokens:
        if not op.startswith("$"):
            warn("Invalid VCD header.")
            return None
        body = _body(tokens, warn)
        if body is None:
            return None
        if op in ("$comment", "$date", "$version"):
            continue
        if op == "$timescale":
            scale = "".join(body)
            if re.fullmatch(r"(?:1|10|100)[munpf]?s", scale):
                unit(scale)
            else:
                warn("Unknown VCD timescale. Raw ticks retained.")
        elif op == "$scope":
            if len(body) != 2 or len(scopes) >= 32 or len(body[1]) > 256:
                warn("Invalid or oversized VCD scope.")
                return None
            scopes.append(body[1])
        elif op == "$upscope":
            if not scopes or body:
                warn("Unmatched VCD upscope.")
                return None
            scopes.pop()
        elif op == "$var":
            if (
                len(body) not in (4, 5)
                or not re.fullmatch("[0-9]{1,6}", body[1])
                or not 1 <= int(body[1]) <= _MAX_WIDTH
                or len(body[2]) > 64
            ):
                warn("Malformed or unsupported VCD variable skipped.")
                continue
            symbol = body[2]
            path = ".".join(scopes + ["".join(body[3:])])
            if len(path) > 512 or count >= _MAX_NAMES:
                warn("VCD variable dictionary limit reached.")
                continue
            names.setdefault(symbol, []).append((path, int(body[1])))
            count += 1
        elif op == "$enddefinitions":
            if scopes or body:
                warn("Unbalanced VCD header.")
                return None
            return names
        else:
            warn("Unsupported VCD header directive skipped.")
    warn("Missing VCD enddefinitions.")
    return None


def changes(lines, warn, unit):
    """Return changes in file order, with raw VCD timestamps and no value interpolation."""
    tokens = _tokens(lines, warn)
    names = _header(tokens, warn, unit)
    if names is None:
        return
    time = ""
    remaining = _MAX_EVENTS
    dumping = False
    for line, tok in tokens:
        first = tok[0].lower()
        if first == "#":
            new = tok[1:]
            if not re.fullmatch("[0-9]{1,32}", new):
                warn("Malformed VCD timestamp. Following events omitted.")
                return
            if time and int(new) < int(time):
                warn("VCD timestamps out of order.")
            time = new
            continue
        if first == "$":
            if tok in ("$dumpvars", "$dumpall", "$dumpon", "$dumpoff"):
                dumping = True
            elif tok == "$end" and dumping:
                dumping = False
            elif tok == "$comment":
                if _body(tokens, warn) is None:
                    return
            else:
                warn("Unknown VCD directive. Following events omitted.")
                return
            continue
        if first in "01xz":
            symbol, bits = tok[1:], first
        elif first in "brs":
            nxt = next(tokens, None)
            if not nxt or nxt[1].startswith("#") and nxt[1] not in names:
                warn("Incomplete VCD vector. Following events omitted.")
                return
            if first != "b":
                warn("VCD real and string records skipped.")
                continue
            symbol, bits = nxt[1], tok[1:].lower()
        else:
            warn("Unsupported VCD syntax. Following events omitted.")
            return
        if symbol not in names or not _BITS.fullmatch(bits):
            warn("Undeclared or malformed VCD change skipped.")
            continue
        for signal, width in names[symbol]:
            if remaining == 0:
                warn("VCD change budget exhausted. Later events may be missing.")
                return
            remaining -= 1
            if len(bits) > width or (width > 1 and first != "b"):
                warn("VCD value width mismatch skipped.")
                continue
            row = dict(line=line, time=time, signal=signal, width=width, value=bits)
            if "x" not in bits and "z" not in bits:
                row["hex"] = hex(int(bits, 2))
            yield row
    if dumping:
        warn("Missing end of VCD dump directive.")
