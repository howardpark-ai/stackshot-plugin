"""shell_reader.py — reads a Bash command the way bash does, for a hook that checks one before it runs (board-repo-guard.py).

code(g, cmd) gives the commands as events: ("seg", words, redirects), ("push",) at a ( and ("pop",) at a ). Where Reader cannot follow the
text, it gives ("doubt",) and then every reading the text could have, lex()'s word split included. g holds the guard's strip_heredocs, base,
ASSIGN, SHELLS and WRAPPERS. readings() adds the guard's own word split, Places follows the working directory, runs() and inner() look behind
wrappers and into nested shells, and bounded() ends the reading before the hook's time limit does.

What the guard does not see: a command in a script or in text fed to a shell (a heredoc, a pipe), one a program is told to run (`find -exec`,
`su -c`, `trap`, a wrapper not in the guard's list), and a command name that comes out of a variable's value or a `$(…)`'s output."""
import itertools
import re
import shlex
import threading

SHELL_WORDS = {"if", "elif", "then", "else", "do", "while", "until", "!", "{", "}"}
BUDGET = 5.0                                     # seconds to read one command; the hook's own timeout is 10
UNREAD = "a command too hard to read"            # what a guard's scan gives instead of a verdict: nested too deep, or out of time


def lex(g, cmd):
    """Events of the command by a plain word split: a comment swallows the rest, so code() uses it only on text it has already flattened."""
    cmd = g.strip_heredocs(cmd).replace("\\\n", " ").replace("\n", " ; ")
    try:
        lx = shlex.shlex(cmd, posix=True, punctuation_chars=True)
        lx.whitespace_split = True
        toks = list(lx)
    except ValueError:
        toks = []
        for part in re.split(r"([;&|()<>]+)", cmd):
            toks += [part] if part and all(c in "();<>|&" for c in part) else part.split()
    events, words, redirs, pending = [], [], [], None

    def flush():
        nonlocal words, redirs
        if words or redirs:
            events.append(("seg", words, redirs))
        words, redirs = [], []

    for t in toks:
        if t and all(c in "();<>|&" for c in t):
            if ">" in t:
                if words and words[-1].isdigit():
                    words.pop()                     # the fd of `2>`
                pending = "dup" if t.endswith(">&") else "out"
                continue
            if "<" in t:
                pending = "in"
                continue
            flush()
            pending = None
            for c in t:
                if c == "(":
                    events.append(("push",))
                elif c == ")":
                    events.append(("pop",))
            continue
        if pending == "dup" and DESCRIPTOR.fullmatch(t):
            pending = None
        elif pending in ("out", "dup"):
            redirs.append(t)
            pending = None
        elif pending == "in":
            pending = None
        else:
            words.append(t)
    flush()
    return events


# The pieces of bash that Reader follows. Text that fits none of them is doubt, never "nothing to see".
DESCRIPTOR = re.compile(r"[0-9]+|-")
OPERATOR = re.compile(r"&>>|&>|<<<|<&|>&|>>|>\||<>|;;&|;;|;&|&&|\|\||\|&|[;&|<>]")
HEREDOC = re.compile(r"""<<(-?)[ \t]*(?:'([^'\n]*)'|"([^"\n\\$`]*)"|(\\?)([\w.,:%@+=/-]+))(?=[\s;&|<>()]|\Z)""")
PLAIN = re.compile(r"""[^\s'"\\$`()<>;&|\[]+""")
BRACKET = re.compile(r"""\[(?:[^\s;&|<>()#'"\\`$\[\]]|\$\w)*\]""")                                  # a[1], [a-z]
ARITH = re.compile(r"""\(\((?:[^()'"`\\$#\n]|\$(?:\{#?)?\w|\$#)*\)\)""")                             # ((…)) with no ( ), quote or comment in it
ARRAY = re.compile(r"""\((?:[^()<>;&|#'"\\`$\[]|\$\w|'[^']*'|"[^"\\`$]*")*\)""")
VARIABLE = re.compile(r"""\$\{(?![\s|(])(?:[^{}()<>'"`\\$\n]|\$\w)*\}|\$\$?(?!\\\n|[$({\[])""")       # ${…}, $$, or the $ of $x
BACKTICKS = re.compile(r"`([^`\\#]*)`")
ANSI = re.compile(r"""\$'((?:[^'\\]|\\[nrt'"?\\])*)'""")
LVALUE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)(?:\[[^\]]*\])?\+?=")
FD = re.compile(r"[0-9]+|\{[A-Za-z_][A-Za-z0-9_]*(?:\[.*\])?\}")
FUNCTION = re.compile(r"(?:function )?[\w.:-]+")
NO_ARGS = re.compile(r"\([ \t]*\)")
EXPANSION = re.compile(r"\$\(\)|\$\{[^}]*\}|\$(?:[A-Za-z_]\w*|[0-9@*#?$!-])?")                          # in a word: this may come out empty
UNCLOSED = re.compile(r"\$\(\)|\$(?:[A-Za-z_]\w*|[0-9@*#?$!-])?")                                         # the same after the last }
DEFAULT = re.compile(r"\$\{\w*[@*#?!$-]?(?:\[(?:[^\]${}]|\$\w)*\])?:?[-=+]")                               # ${x:-  its text may be the command
BEFORE_BODY = {"function", "coproc", "for", "select"}               # `function f {`, `for i do`: the body starts without a `;`


class Doubt(Exception):
    """The text is outside the part of bash that Reader follows."""


class Reader:
    """One pass over a command that finds what bash would run, in events of lex()'s form. The commands of a `$(…)`, `<(…)`, backtick pair or
    unquoted heredoc body come before the command that holds them. Text is left out only when its end is certain: a comment at its newline, a
    heredoc body at a line equal to its tag. Anything it does not follow raises Doubt."""

    def __init__(self, text):
        self.s, self.i, self.events = text, 0, []
        self.heredocs, self.held = [], False                        # opened, body not yet read; held: an enclosing command has such
        self.level, self.mark, self.kept = 0, 0, 0                  # open ( and $( ; where the running command starts; the events before it
        self.last_in = max((m.start() for m in re.finditer(r"\bin\b", text)), default=-1)

    def commands(self, close=""):
        """Reads up to `close`: ")" of a subshell or a substitution, or "" for the end of the text."""
        s = self.s
        words, redirs, want = [], [], ""                            # want: the next word is the target of a redirection
        word, bare, test = None, True, False                        # the open word; it holds no quote or expansion; inside [[ ]]

        def add(text, plain=False):
            nonlocal word, bare
            bare = plain and (word is None or bare)
            word = (word or "") + text

        def end_word():
            nonlocal words, redirs, want, word, test
            if word is None:
                return
            w, word = LVALUE.sub(r"\1=", word), None
            if want:
                if want != "in" and not (want == "dup" and DESCRIPTOR.fullmatch(w)):
                    redirs.append(w)
                want = ""
                return
            if bare:
                if w == "=~" or (w == "case" and self.i <= self.last_in):
                    raise Doubt                                     # a regex and a case pattern have their own quoting and parentheses
                if w in ("do", "{") and BEFORE_BODY & set(words):
                    end_command()
                if w in ("[[", "]]"):
                    test = w == "[["
            words.append(w)

        def end_command():
            nonlocal words, redirs
            end_word()
            if want:
                raise Doubt
            if words or redirs:
                self.events.append(("seg", words, redirs))
            words, redirs = [], []

        while True:
            i, c = self.i, s[self.i:self.i + 1]
            if not c:
                end_command()
                if close or self.heredocs:
                    raise Doubt
                return
            if c in " \t":
                end_word()
                self.i += 1
            elif c == "\n":
                end_command()
                self.i += 1
                self.bodies()
                self.settle()
            elif c == "#" and word is None:
                if test:
                    raise Doubt
                end = s.find("\n", i)
                self.i = len(s) if end < 0 else end                 # a backslash does not continue a comment
            elif c == close:
                end_command()
                self.i += 1
                return
            elif s.startswith("\\\n", i):
                if s[i - 1:i] not in " \t\n" and s[i + 2:i + 3] not in " \t\n":
                    raise Doubt                                     # it may join two halves of a word or an operator
                self.i += 2
            elif c == "\\":
                add(s[i + 1:i + 2])
                self.i += 2
            elif c == "'":
                end = s.find("'", i + 1)
                end = len(s) if end < 0 else end                    # never closed: bash rejects the command
                add(s[i + 1:end])
                self.i = end + 1
            elif s.startswith("$'", i):
                m = self.match(ANSI)
                add(re.sub(r"\\(.)", lambda e: {"n": "\n", "r": "\r", "t": "\t"}.get(e[1], e[1]), m[1]))
            elif c == '"' or s.startswith('$"', i):
                self.i += 1 + (c == "$")
                add(self.expansions('"'))
            elif c in "$`":
                add(self.expansion())
            elif s.startswith(("<(", ">("), i):
                self.i += 2
                self.substitution()
                add("$()")
            elif c in ";&|<>":
                heredoc, op = HEREDOC.match(s, i), OPERATOR.match(s, i)[0]
                if op[0] in "<>" and word is not None and bare and FD.fullmatch(word):
                    word = None                                     # the 2 of `2>`
                if not heredoc and "<" not in op and ">" not in op:
                    end_command()
                    self.i += len(op)
                    self.settle()
                    continue
                end_word()
                if test or want or (op == "<" and s.startswith("<<", i) and not heredoc):
                    raise Doubt
                if heredoc:
                    dash, single, double, slash, plain = heredoc.groups()
                    tag = next(t for t in (single, double, plain) if t is not None)
                    self.heredocs.append((tag, plain is None or bool(slash), bool(dash)))
                    self.i = heredoc.end()
                else:
                    want = "in" if op in ("<", "<<<", "<&") else "dup" if op == ">&" else "out"
                    self.i += len(op)
            elif c == "(":
                if word is not None and bare and LVALUE.fullmatch(word):
                    self.match(ARRAY)
                    continue
                if word is not None and not bare:
                    raise Doubt
                end_word()
                if NO_ARGS.match(s, i) and FUNCTION.fullmatch(" ".join(words)):
                    words, self.i = [], s.index(")", i) + 1         # `name()`
                    continue
                arith = s.startswith("((", i)
                if want or test or set(words) - SHELL_WORDS - {"time", "coproc", "for" if arith else ""}:
                    raise Doubt                                     # not where a command starts: an extended glob, for one
                if arith:
                    self.match(ARITH)
                    continue
                end_command()
                self.i += 1
                self.nested()
            elif c == "[" and word is None and re.match(r"\[\[?(?=[ \t\n]|\Z)", s[i:i + 3]):
                add("[[" if s.startswith("[[", i) else "[", True)
                self.i += len(word)
            elif c == "[":
                add(self.match(BRACKET)[0], True)
            else:
                add(self.match(PLAIN)[0], True)                     # a `)` that closes nothing or a control character is no match

    def match(self, piece):
        m = piece.match(self.s, self.i)
        if not m:
            raise Doubt
        self.i = m.end()
        return m

    def settle(self):
        """What was read so far is certain; a later doubt starts here."""
        if not self.level:
            self.mark, self.kept = self.i, len(self.events)

    def nested(self):
        self.level += 1
        self.events.append(("push",))
        self.commands(")")
        self.events.append(("pop",))
        self.level -= 1

    def substitution(self):
        """The commands of a `$(`, `<(` or `>(` whose opening was just read. A heredoc in it is its own."""
        outer, held = self.heredocs, self.held
        self.heredocs, self.held = [], held or bool(outer)
        self.nested()
        if self.heredocs:
            raise Doubt
        self.heredocs, self.held = outer, held

    def expansion(self):
        """Reads the `$…` or backtick pair here; the word text that stands for it."""
        s, i = self.s, self.i
        if s[i] == "`":
            self.inner(self.match(BACKTICKS)[1])
            return "$()"
        if s.startswith("$((", i):
            self.i += 1
            self.match(ARITH)
            return "0"
        if s.startswith("$(", i):
            self.i += 2
            self.substitution()
            return "$()"
        return self.match(VARIABLE)[0]

    def expansions(self, close):
        """Reads text where only `$`, a backtick and a backslash act: a double-quoted string up to `close`, or a whole heredoc body ("")."""
        s, out = self.s, []
        while self.i < len(s):
            c, two = s[self.i], s[self.i:self.i + 2]
            if c in "$`":
                out.append(self.expansion())
                continue
            self.i += 1
            if c == close:
                break
            if c == "\\":
                self.i += 1
                c = "" if two == "\\\n" else two[1:] if two[1:] in '$`"\\' else two
            out.append(c)
        return "".join(out)

    def inner(self, text, body=False):
        """Text that bash reads on its own: between backticks, or the body of an unquoted heredoc."""
        r = Reader(text)
        r.level = 1
        r.expansions("") if body else r.commands()
        self.events += [("push",), *r.events, ("pop",)]

    def bodies(self):
        """At a newline: the bodies of the heredocs opened before it."""
        if self.held:
            raise Doubt
        for tag, quoted, dash in self.heredocs:
            start = self.i
            while True:
                at = self.i
                if at >= len(self.s):
                    raise Doubt                                     # no line equals the tag, so this may be no heredoc at all
                # in an unquoted body a backslash joins two lines, the tag's too
                line = self.match(re.compile(r"[^\n]*" if quoted else r"[^\\\n]*(?:\\[\s\S][^\\\n]*)*"))[0]
                self.i += 1
                line = line if quoted else re.sub(r"\\([\s\S])", lambda e: "" if e[1] == "\n" else e[0], line)
                line = line.lstrip("\t") if dash else line
                if line == tag:
                    break
                if self.level and line.startswith(tag):
                    raise Doubt                                     # `EOF)` ends the body in some versions
            if not quoted:
                self.inner(self.s[start:at], body=True)
        self.heredocs = []


def without_expansions(text):
    """EXPANSION.sub("", text) in linear time: after the last }, a `${` would search to the end of the text in vain, each time anew."""
    end = text.rfind("}") + 1
    return EXPANSION.sub("", text[:end]) + UNCLOSED.sub("", text[end:])


def doubtful(g, text):
    """Events for text that Reader gave up on. Nothing in it can hide a command: quotes, escapes, comment marks and heredocs are taken away, a
    joined line is read joined and split, each `;`, `<` and the like is read as an operator and as plain text, an expansion as it stands, as
    nothing and as the default text written in it, and every word may start a command. One at a time: the slices of a long text fill memory."""
    texts = []
    for cut, by in ((r"\\\n", ""), (r"\\[\nnrt]", "\n")):
        joined = re.sub(cut, by, text)
        for t in dict.fromkeys((joined, DEFAULT.sub(" ", joined).replace("}", " ") if DEFAULT.search(joined) else joined)):
            full, bare = (re.sub(r"\$?['\"]|\\", "", x) for x in (t, without_expansions(t)))
            texts += [re.sub(r"[();]", r" \g<0> ", re.sub(r"[#`]", ";", full)), re.sub(r"[();&|<>#`]", " ", bare)]
    for flat in dict.fromkeys(texts):
        for line in flat.split("\n"):
            for ev in lex(g, line):
                yield ev
                if ev[0] == "seg":
                    for k in range(1, len(ev[1])):
                        yield "seg", ev[1][k:k + 100], []


def code(g, cmd):
    """Events of the command as bash reads it: exact where Reader follows it, and from the first command it does not follow on, every reading
    that text could have. So a guard may refuse too much here, but what bash runs is always among the events."""
    r = Reader(cmd)
    try:
        r.commands()
        return r.events
    except Exception:                                               # Doubt, or a nesting too deep for Python
        return itertools.chain(r.events[:r.kept], [("doubt",)], doubtful(g, cmd[r.mark:]))


# ---------------------------------------------------------------- what a guard uses

def readings(events, g, cmd):
    """The event lists a guard checks: `events`, its own word split, and code()'s where that differs."""
    yield events
    read = code(g, cmd)
    if read != events:
        yield read


class Places:
    """The states a command may run in: its working directory, or that and more. A change ends with the ( ) it stands in. One inside an `if`, a
    loop or braces may not have happened, so after the block the state before it is possible too; in doubt that holds for every change."""

    def __init__(self, start):
        self.now, self.outer, self.blocks, self.sure = [start], [], [], True
        self.behind = False                          # a shell word stands before the command given last

    def command(self, ev):
        """(words, redirects) of a simple command, without the shell words before it; None for another event."""
        if ev[0] == "seg":
            words, given, timed, self.behind = ev[1], [], [], False
            for i, w in enumerate(words):
                if w in SHELL_WORDS or w in ("time", "coproc") or (timed and w in ("-p", "--")):
                    self.behind = True
                    timed = timed or [w] * (w == "time")
                elif LVALUE.match(w):
                    given.append(w)
                else:
                    self.block(w)
                    return given + (timed if w not in ("cd", "pushd", "export") else []) + words[i:], ev[2]
                self.block(w)
            return given, ev[2]
        if ev[0] == "doubt":
            self.sure = False
        elif self.sure and ev[0] == "push":
            self.outer.append(self.now)
        elif self.sure and self.outer:
            self.now = self.outer.pop()
        return None

    def block(self, w):
        if not self.sure:
            return
        if w in ("if", "while", "until", "for", "select", "case", "{"):
            self.blocks.append(self.now)
        elif self.blocks and w in ("elif", "else", "fi", "done", "esac", "}"):
            self.now = self.blocks[-1] = list(dict.fromkeys(self.blocks[-1] + self.now))
            if w not in ("elif", "else"):
                self.blocks.pop()

    def move(self, to, hold=False):
        """A change of state. With `hold` one behind a shell word (`{ cd /tmp`) only adds: a guard that did not see it refused what follows."""
        after = [to(state) for state in self.now]
        self.now = list(dict.fromkeys(after if self.sure and not (hold and self.behind) else self.now + after))
        if len(self.now) > 999:                      # each change that may not happen doubles them
            raise MemoryError("too many places this command may run in")


def forms(g, words, heads=()):
    """The words a simple command may come out as: an expansion may be empty, or the text of its `${x:-text}`. Each of the two readings is given
    with only the command word freed of its expansions (`$()gh`), and with every word freed of them (`$OPTS gh issue list`). What follows the
    first of `heads`, the commands a guard knows, stays as written: `gh -R $REPO issue` is no `gh -R issue`. Behind a shell, eval or ssh that
    comes first, a word is left out when it may be nothing, and kept whole when not: its text is read as a command later."""
    if all(w and "$" not in w for w in words):
        return [words]
    opened, nested = [], INNER | g.SHELLS
    for w in words:
        text = DEFAULT.sub("", w).replace("}", "") if DEFAULT.search(w) else ""
        opened += text.split() if text and not LVALUE.match(w) else [text or w]
    out = []
    for form in (words, opened):
        bare = [w if LVALUE.match(w) else without_expansions(w) for w in form]
        n = next((i for i, w in enumerate(form) if not LVALUE.match(w)), len(form))
        k = next((i for i, w in enumerate(bare) if i >= n and (g.base(w) in heads or g.base(w) in nested)), len(bare))
        args = [w for w, b in zip(form[k + 1:], bare[k + 1:]) if b or g.base(bare[k]) not in nested]
        for f in (form[:n] + [w or form[n] for w in bare[n:n + 1]] + form[n + 1:], [w for w in bare[:k + 1] if w] + args):
            out += [f] if f and f not in out else []
    return out


def assigned(g, words):
    """([(name, value)] of the assignments before the command word, the words from it on)."""
    n = next((i for i, w in enumerate(words) if not g.ASSIGN.match(w)), len(words))
    return [g.ASSIGN.match(w).groups() for w in words[:n]], words[n:]


def runs(g, words, heads):
    """What a simple command may run, as (assignments, words from the command word on). Behind one of g's wrappers that is the first word in
    `heads`, the guard's own commands, and the first shell, eval or ssh."""
    out = []
    for form in forms(g, words, heads):
        given, rest = assigned(g, form)
        if rest and g.base(rest[0]) in g.WRAPPERS:
            for names in (heads, INNER | g.SHELLS):
                i = next((i for i, w in enumerate(rest) if i and g.base(w) in names), 0)
                if i:
                    out.append((given + [m.groups() for m in map(g.ASSIGN.match, rest[:i]) if m], rest[i:]))
        elif rest:
            out.append((given, rest))
    return out


INNER = {"eval", "ssh"}
SSH_VALUE = frozenset("-" + c for c in "BbcDEeFIiJLlmOoPpQRSWw")           # ssh options whose next word is their value


def ssh_call(args):
    """(destination, command line) of `ssh <args>`. Options may stand before and after the destination."""
    dest, i = "", 0
    while i < len(args):
        if args[i] == "--" and dest:
            i += 1
            break
        if args[i].startswith("-"):
            i += 2 if args[i] in SSH_VALUE else 1
        elif dest:
            break
        else:
            dest, i = args[i], i + 1
    return dest, " ".join(args[i:])


def inner(g, words):
    """[(command line, over ssh)] that a shell's -c, an eval or an ssh hands on."""
    head, args = g.base(words[0]), words[1:]
    if head in g.SHELLS:
        return [(text, False) for text in command_strings(args)]
    text = " ".join(args) if head == "eval" else ssh_call(args)[1] if head == "ssh" else ""
    return [(text, head == "ssh")] if text else []


def is_c_option(w):
    return w[:1] == "-" and w[1:].isalpha() and w.isascii() and "c" in w


def command_string(args):
    """The command string of a shell's `-c`: the first word after it that is no option, so `bash -c -x -- 'gh issue list'` gives `gh issue list`."""
    for i, w in enumerate(args):
        if not is_c_option(w):
            continue
        j, values = i + 1, sum(c in "oO" for c in w)          # `-o pipefail`: each o takes the next word
        while j < len(args):
            a = args[j]
            if values:
                values -= 1
            elif a in ("--", "-"):
                return " ".join(args[j + 1:j + 2])
            elif a.startswith(("-", "+")):
                values = 0 if a.startswith("--") else sum(c in "oO" for c in a)
            else:
                return a
            j += 1
    return ""


def command_strings(args):
    """command_string(), and the word right after the -c."""
    after = next((args[i + 1:i + 2] for i, w in enumerate(args) if is_c_option(w) and i + 1 < len(args)), [])
    return [t for t in dict.fromkeys([*after, command_string(args)]) if t]


def bounded(work, unread=UNREAD):
    """work(), or `unread` when it takes longer than BUDGET seconds or nests too deep for Python. A hook that runs into its own timeout lets the
    command through, and signal.alarm is missing on Windows, so the work runs in a thread and the process ends without it. That holds while no
    single regex runs long, since one call of re keeps every other thread waiting: a pattern here must be linear on any text."""
    done = []

    def run():
        try:
            done.append((work(), None))
        except (RecursionError, MemoryError):
            done.append((unread, None))
        except BaseException as e:
            done.append((None, e))

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(BUDGET)
    result, error = done[0] if done else (unread, None)
    if error:
        raise error
    return result


def unread_reason(what, tag):
    return (f"Refused: this command names {what}, and it is too long or nests shells too deep for this hook to read in time, so it may hold one "
            f"the hook refuses. Split it into shorter, simpler commands. {tag}")
