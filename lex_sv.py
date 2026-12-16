"""Line-preserving lexical tokens. No preprocessing and no code execution."""
import re

_token = re.compile(
    r'\s+|//[^\n]*|/\*.*?(?:\*/|\Z)|"(?:[^"\\]|\\.)*"'
    r'|\\[^\s]+|[\x60$A-Za-z_][A-Za-z0-9_$]*'
    r"|(?:[0-9][0-9_]*'[sS]?[bBoOhHdD][a-fA-F0-9xXzZ_?]+|'[01xXzZ]|'[sS]?[bBoOhHdD][a-fA-F0-9xXzZ_?]+|[0-9][0-9_]*)"
    r'|<<<|>>>|===|!==|::|<=|>=|==|!=|\+\+|--|&&|\|\||<<|>>|->|\+=|-=|\*=|/=|%=|\^=|&=|\|=|\+:|-:|.',
    re.DOTALL)


def tokenize(text):
    tokens, lines = [], []
    line = 1
    for m in _token.finditer(text):
        v = m.group()
        if not v[0].isspace() and not (v[0] == "/" and len(v) > 1 and v[1] in "*/"):
            tokens.append(v)
            lines.append(line)
        if "\n" in v:
            line += v.count("\n")
    return tokens, lines
