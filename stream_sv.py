"""Chunked Verilog indexing, with source line numbers kept across windows."""
import hashlib
import re

import lex_sv
import rtl_scan
import uvm_scan

# Read to a complete line. Oversized physical lines are rejected, never silently split.
BLOCK = 128*1024
MAX_LINE = 4*1024*1024
WINDOW = 32768
HARD = 524288
UNITS = ("module", "interface", "package", "program")
CLOSE = {"end"+k:k for k in UNITS}
KEEP = {"module","interface","program","package","generate","port","instance"}
DIRECTIVE = {"`include","`define","`ifdef","`ifndef","`elsif"}
# Shield comments and string literals from the very fast unit scanner.
SPECIAL = re.compile(r'//[^\n]*|/\*.*?(?:\*/|\Z)|"(?:[^"\\]|\\.)*(?:"|\Z)|\\[^\s]+',re.S)
DECL = re.compile(r'(?<![\w$])(?:(module|interface|program|package)\b\s+'
                  r'(?:(?:automatic|static)\s+)?(\\[^\s]+|[a-zA-Z_][\w$]*)|'
                  r'(endmodule|endinterface|endprogram|endpackage)\b)')
DEF = re.compile(r'(?m)^[ \t]*`define\b(?:[^\n\\]|\\[^\n]|\\\r?\n)*')


class InputTooLong(ValueError):
    pass


class Blocks:
    def __init__(self, path, warn, progress=None):
        self.path, self.warn = path, warn
        self.progress=progress
        self.offsets = []
        self.lines = 0
        self.hash = hashlib.sha256()
        self.invalid = False

    def __iter__(self):
        with self.path.open("rb") as f:
            while True:
                pos = f.tell()
                raw = f.read(BLOCK)
                if not raw:
                    break
                if not raw.endswith(b"\n"):
                    tail=f.readline(MAX_LINE+1)
                    if len(tail)>MAX_LINE:
                        raise InputTooLong("physical line exceeds streaming budget near line %d"%(self.lines+1))
                    raw += tail
                if b"\0" in raw:
                    raise InputTooLong("binary content")
                self.hash.update(raw)
                if self.progress:
                    self.progress(file_bytes=pos+len(raw))
                line = self.lines+1
                self.offsets.append((line,pos))
                self.lines += raw.count(b"\n")+int(not raw.endswith(b"\n"))
                text=raw.decode("utf-8-sig" if not pos else "utf-8",errors="replace")
                if not self.invalid and "\ufffd" in text:
                    self.invalid=True
                    self.warn("invalid UTF-8 characters replaced")
                yield text,line


def blank(match):
    return " "+"\n"*match.group().count("\n")


def cleaned(stream, units):
    """Strip comments across input blocks and shield macro bodies before splitting."""
    comment=macro=quoted=False
    for text,line in stream:
        prefix=""
        if comment:
            stop=text.find("*/")
            if stop<0:
                continue
            comment=False
            prefix=" "*1+"\n"*text.count("\n",0,stop+2)
            text=text[stop+2:]
        if quoted:
            text='"'+text
            quoted=False
        def sub(match):
            nonlocal comment,quoted
            val=match.group()
            if val.startswith("/*"):
                comment=not val.endswith("*/") or len(val)<4
                return blank(match)
            if val.startswith("//"):
                return " "
            if val.startswith('"'):
                quoted = len(val)==1 or not val.endswith('"')
                if quoted:
                    return blank(match)
                return blank(match) if units else val
            return val
        text = prefix + (SPECIAL.sub(sub,text) if any(w in text for w in ("/",'"',"\\"))
                         else text)
        if macro:
            cut=0
            for part in text.splitlines(True):
                cut+=len(part)
                if not part.rstrip("\r\n").endswith("\\"):
                    macro=False
                    break
            text="\n"*text.count("\n",0,cut)+text[cut:]
        if "`define" in text:
            def replace(m):
                nonlocal macro
                if m.end()==len(text) and m.group().rstrip("\r\n").endswith("\\"):
                    macro=True
                return blank(m)
            text=DEF.sub(replace,text)
        yield text,line
    if comment or macro or quoted:
        stream.warn("unterminated comment, string or macro at EOF")


def locations(stream):
    """Units only. Carry the previous declaration fragment to the next block."""
    opened=None
    rest=""
    for text,line in cleaned(stream,True):
        line-=rest.count("\n")
        text=rest+text
        stop=text.rfind(";",0,len(text))
        if stop<0 or len(text)-stop>4096:
            stop=len(text)
        else:
            stop+=1
        rest=text[stop:]
        if not any(kind in text for kind in UNITS):
            continue
        prev=0
        for m in DECL.finditer(text,0,stop):
            line+=text.count("\n",prev,m.start())
            prev=m.start()
            kind,name,end=m.groups()
            if kind:
                if name=="class" or opened:
                    continue
                opened=(kind,name,line)
            elif opened and CLOSE[end]==opened[0]:
                yield opened[0],"",opened[1],"","",opened[2],line
                opened=None
    for m in DECL.finditer(rest):
        end=m[3]
        if end and opened and CLOSE[end]==opened[0]:
            at=stream.lines-rest.count("\n")+int(rest.endswith("\n"))+rest.count("\n",0,m.start())
            yield opened[0],"",opened[1],"","",opened[2],at
            opened=None
    if opened:
        stream.warn("unclosed %s %s from line %d"%opened)
        yield opened[0],"",opened[1],"","incomplete",opened[2],stream.lines


def facts(tokens, lines, mode):
    for k,s,n,t,d,i,j in rtl_scan.extract(tokens,lines,structure=mode=="map"):
        if mode=="full" or k in KEEP:
            yield k,s,n,t,d,lines[i],lines[j]
    if mode=="full":
        for k,s,n,t,d,i,j in uvm_scan.extract(tokens):
            yield k,s,n,t,d,lines[i],lines[j]
    for i,v in enumerate(tokens):
        if v in DIRECTIVE and i+1<len(tokens):
            yield v[1:],"",tokens[i+1].strip('"'),"","",lines[i],lines[i+1]


# Block delimiters internal to one design unit. Explicit generate is transparent.
BEGIN = {"begin":"end","fork":"join","case":"endcase","casez":"endcase","casex":"endcase",
         "function":"endfunction","task":"endtask","class":"endclass","covergroup":"endgroup",
         "clocking":"endclocking","specify":"endspecify"}
END = set(BEGIN.values())|{"join_any","join_none"}
PARENS={"(":")","[":"]","{":"}"}
CLOSERS=set(PARENS.values())


class Sections:
    """Replay a synthetic unit header at safe statement boundaries."""
    def __init__(self, stream, mode):
        self.stream, self.mode = stream,mode
        self.t,self.l=[],[]
        self.unit,self.name,self.first="", "",0
        self.header=True
        self.skip=False
        self.stack=[]
        self.open_at=[]
        self.complete=0
        self.parens=[]
        self.cut=False
        self.chars=0
        self.prev=""

    def drain(self, final=False, replay=0):
        if not self.t:
            return
        t,l=self.t,self.l
        self.t,self.l=[],[]
        if self.unit:
            if not self.header:
                t=[self.unit,self.name,";"]+t
                l=[self.first]*3+l
            if replay:
                t=t+list(reversed(self.stack))
                l=l+[l[-1]]*len(self.stack)
            t.append("end"+self.unit)
            l.append(l[-1])
        for row in facts(t,l,self.mode):
            if self.unit and row[0]==self.unit and not row[1]:
                continue
            if row[5]<0:
                continue
            yield row
        self.header=False
        self.chars=0
        self.complete=0
        if replay:
            # A replay is only allowed after an isolated simple begin / case header.
            self.t=t[3:3+replay]
            self.l=[-1]*replay
            self.chars=sum(map(len,self.t))

    def continue_block(self):
        # Retire any complete siblings before the large block. Preserve active
        # headers and suppress repeated facts with a negative source line.
        if self.complete and self.complete<=self.open_at[0]:
            pos=self.complete
            tail,lines=self.t[pos:],self.l[pos:]
            self.t,self.l=self.t[:pos],self.l[:pos]
            yield from self.drain()
            self.t,self.l=tail,lines
            self.chars=sum(map(len,self.t))
            self.open_at=[n-pos for n in self.open_at]
        if self.open_at[-1]>512 or any(w not in ("end","endcase") for w in self.stack):
            return
        k=self.open_at[-1]+1
        if self.stack[-1]=="endcase":
            if self.t[k:k+1]!=["("]:
                return
            nesting=0
            while k<min(1024,len(self.t)):
                x=self.t[k]
                k+=1
                nesting+=(x=="(")-(x==")")
                if not nesting:
                    break
            if nesting:
                return
        elif self.t[k:k+1]==[":"]:
            k+=2
        if k<len(self.t):
            yield from self.drain(replay=k)

    def tokens(self, tokens, lines, base):
        for i,w in enumerate(tokens):
            ln=base+lines[i]-1
            if w in ("else",":") and not self.stack:
                self.complete=0
            if self.cut:
                self.cut=False
                if w not in ("else",":") and not self.stack and not self.parens:
                    yield from self.drain()
            if not self.unit and w in UNITS and self.prev not in ("virtual","extern","typedef","interface"):
                if self.t and not self.stack:
                    yield from self.drain()
                if not self.stack:
                    self.unit,self.first,self.header=w,ln,True
                    self.name=""
            if self.unit and not self.name and w not in (self.unit,"automatic","static"):
                self.name=w
            if self.unit and w=="end"+self.unit:
                if not self.skip:
                    yield from self.drain(True)
                yield self.unit,"",self.name,"","",self.first,ln
                self.__init__(self.stream,self.mode)
                continue
            if not self.skip:
                self.t.append(w)
                self.l.append(ln)
                self.chars+=len(w)
            if w in PARENS:
                if len(self.parens)<4096:
                    self.parens.append(PARENS[w])
            elif w in CLOSERS and self.parens and self.parens[-1]==w:
                self.parens.pop()
            elif not self.parens:
                if w in BEGIN and self.prev not in ("extern","typedef","virtual","pure"):
                    if len(self.stack)<4096:
                        self.stack.append(BEGIN[w])
                        self.open_at.append(len(self.t)-1)
                elif self.stack and w in END and (self.stack[-1]==w or
                         (self.stack[-1]=="join" and w.startswith("join_"))):
                    self.stack.pop()
                    self.open_at.pop()
                if w==";" or w in END:
                    if not self.stack:
                        if self.skip:
                            self.skip=False
                            self.header=False
                            self.chars=0
                            self.complete=0
                        elif self.header and self.unit and w==";":
                            yield from self.drain()
                        elif len(self.t)>=WINDOW or self.chars>2**20:
                            self.cut=True
                        else:
                            self.complete=len(self.t)
                    elif (not self.skip and len(self.t)>=WINDOW and self.unit and not self.header
                          and i+1<len(tokens) and tokens[i+1] not in ("else",":")):
                        yield from self.continue_block()
            if not self.skip and (len(self.t)>HARD or self.chars>8*1024*1024):
                self.stream.warn("unsplittable HDL region starting line %d exceeds window at %d; skipped until safe boundary" %
                                 (self.l[0],ln))
                self.t,self.l=[],[]
                self.skip=True
            self.prev=w

    def finish(self):
        if self.t and not self.skip:
            yield from self.drain(True)
        if self.unit:
            self.stream.warn("unclosed %s %s from line %d"%(self.unit,self.name,self.first))
            yield self.unit,"",self.name,"","incomplete",self.first,self.stream.lines


def extract(stream,mode):
    if mode=="units":
        yield from locations(stream)
        return
    section=Sections(stream,mode)
    for text,line in cleaned(stream,False):
        tokens,lines=lex_sv.tokenize(text)
        yield from section.tokens(tokens,lines,line)
    yield from section.finish()
