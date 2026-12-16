"""Compile request vocabulary once. Preserve the priority of earlier hints."""

import re

_CAMEL = re.compile(r"([a-z])([A-Z])")
_BREAK = re.compile(r"[^a-z0-9]+")


class Keywords:
    def __init__(self, words):
        self.terms = list(dict.fromkeys(words))
        self.order = {word: i for i, word in enumerate(self.terms)}
        self.compounds = [w for w in self.terms if "_" in w]
        self.suffixes = tuple(w for w in self.terms if len(w) >= 3 and "_" not in w)
        self.lengths = sorted({len(w) for w in self.suffixes})

    def first(self, value, *, local=False):
        if not self.terms or not value:
            return ""
        text = (_CAMEL.sub(r"\1_\2", value) if not value.islower() else value).lower()
        if local:
            # A single identifier. Keep $ and trailing digits significant.
            fields = text.split("_")
        else:
            fields = _BREAK.split(text)
            fields += [p.rstrip("0123456789") for p in fields if p and p[-1].isdigit()]
        best = self.order.get(text, len(self.terms))
        for field in fields:
            if not best:
                return self.terms[0]
            rank = self.order.get(field)
            if rank is not None and rank < best:
                best = rank
            if field.endswith(self.suffixes):
                # Test only the lengths in this vocabulary, not every hint.
                for n in self.lengths:
                    if n >= len(field):
                        break
                    rank = self.order.get(field[-n:])
                    if rank is not None and rank < best:
                        best = rank
        if not local:
            for w in self.compounds:
                if self.order[w] >= best:
                    break
                if w in text:
                    best = self.order[w]
                    break
        return self.terms[best] if best < len(self.terms) else ""
