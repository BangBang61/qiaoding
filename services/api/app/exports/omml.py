"""Render formulas as native Word equations (OMML).

Reports currently carry formulas in two shapes:

* LaTeX spans the writer may emit: ``$Q=\\frac{q_i}{Q_i}$`` or ``$$...$$``.
* Standalone plain-text formula lines such as
  ``Q = w₁/W₁ + w₂/W₂ + … + wₙ/Wₙ`` (the form the risk chapter already uses).

This module converts both to Office Math Markup Language so Word shows an
editable equation instead of a run of characters.  Only a compact,
deterministic subset is supported.  Anything unrecognised is kept as literal
math text rather than dropped, so a conversion can never silently lose a
formula term.

The generated XML is an ``m:oMath`` fragment.  It declares both the ``m`` and
``w`` prefixes itself, so it can be appended to any ``w:p`` in a document
whose root already declares those namespaces.
"""
from __future__ import annotations

import re
from xml.sax.saxutils import escape

_MATH_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"
_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_NS_DECL = f'xmlns:m="{_MATH_NS}" xmlns:w="{_W_NS}"'

_CJK = re.compile(r"[⺀-鿿豈-﫿]")

_SUB_MAP = {
    "₀": "0", "₁": "1", "₂": "2", "₃": "3", "₄": "4", "₅": "5", "₆": "6",
    "₇": "7", "₈": "8", "₉": "9", "₊": "+", "₋": "-", "₌": "=", "₍": "(",
    "₎": ")", "ₐ": "a", "ₑ": "e", "ₒ": "o", "ₓ": "x", "ₔ": "ə", "ₕ": "h",
    "ₖ": "k", "ₗ": "l", "ₘ": "m", "ₙ": "n", "ₚ": "p", "ₛ": "s", "ₜ": "t",
}
_SUP_MAP = {
    "⁰": "0", "¹": "1", "²": "2", "³": "3", "⁴": "4", "⁵": "5", "⁶": "6",
    "⁷": "7", "⁸": "8", "⁹": "9", "⁺": "+", "⁻": "-", "⁼": "=", "⁽": "(",
    "⁾": ")", "ⁿ": "n", "ⁱ": "i",
}

_OPEN_FOR = {"(": ")", "[": "]", "【": "】", "（": "）"}
_CLOSE_FOR = {close: open_ for open_, close in _OPEN_FOR.items()}

_OP_MAP = {
    "＝": "=", "＋": "+", "－": "−", "＜": "<", "＞": ">", "-": "−",
    "–": "−", "—": "−", "*": "×", "⋅": "·", "／": "/",
}


def _run(text: str, *, upright: bool = False, cjk: bool = False) -> str:
    """One math run.  Latin single letters stay italic unless ``upright``."""
    if not text:
        return ""
    style = '<m:rPr><m:sty m:val="p"/></m:rPr>' if upright else ""
    fonts = ('<w:rFonts w:ascii="Cambria Math" w:hAnsi="Cambria Math"'
             + (' w:eastAsia="宋体"' if cjk else "") + "/>")
    return (f'<m:r>{style}<w:rPr>{fonts}</w:rPr>'
            f'<m:t xml:space="preserve">{escape(text)}</m:t></m:r>')


def _fraction(numerator: str, denominator: str) -> str:
    return f'<m:f><m:num>{numerator}</m:num><m:den>{denominator}</m:den></m:f>'


def _sub(base: str, content: str) -> str:
    return f'<m:sSub><m:e>{base}</m:e><m:sub>{content}</m:sub></m:sSub>'


def _sup(base: str, content: str) -> str:
    return f'<m:sSup><m:e>{base}</m:e><m:sup>{content}</m:sup></m:sSup>'


def _delimiter(inner: list[str], open_char: str) -> str:
    end_char = _OPEN_FOR.get(open_char, ")")
    return ('<m:d><m:dPr>'
            f'<m:begChr m:val="{escape(open_char)}"/>'
            f'<m:endChr m:val="{escape(end_char)}"/>'
            '</m:dPr><m:e>' + "".join(inner) + '</m:e></m:d>')


def _radical(operand: str, degree: str = "") -> str:
    if degree:
        return ('<m:rad><m:radPr/>'
                f'<m:deg>{degree}</m:deg><m:e>{operand}</m:e></m:rad>')
    return ('<m:rad><m:radPr><m:degHide m:val="1"/></m:radPr>'
            f'<m:deg/><m:e>{operand}</m:e></m:rad>')


def _nary(char: str, operand: str, sub: str | None = None,
          sup: str | None = None) -> str:
    props = f'<m:chr m:val="{escape(char)}"/><m:limLoc m:val="undOvr"/>'
    if sub is None:
        props += '<m:subHide m:val="1"/>'
    if sup is None:
        props += '<m:supHide m:val="1"/>'
    return ('<m:nary><m:naryPr>' + props + '</m:naryPr>'
            f'<m:sub>{sub or ""}</m:sub><m:sup>{sup or ""}</m:sup>'
            f'<m:e>{operand}</m:e></m:nary>')


def _wrap(nodes: list[str]) -> str:
    return f'<m:oMath {_NS_DECL}>' + "".join(nodes) + "</m:oMath>"


# ---------------------------------------------------------------------------
# Plain-text ("linear") formulas: Q = w₁/W₁ + w₂/W₂ + … + wₙ/Wₙ
# ---------------------------------------------------------------------------

def _normalize_op(char: str) -> str:
    return _OP_MAP.get(char, char)


def _linear_tokens(text: str) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    i, size = 0, len(text)
    while i < size:
        char = text[i]
        if char.isspace():
            i += 1
            continue
        if char in _SUB_MAP:
            tokens.append(("sub", _SUB_MAP[char]))
            i += 1
            continue
        if char in _SUP_MAP:
            tokens.append(("sup", _SUP_MAP[char]))
            i += 1
            continue
        if char in "_^":
            kind = "sub" if char == "_" else "sup"
            i += 1
            if i < size and text[i] == "{":
                close = text.find("}", i + 1)
                if close < 0:
                    tokens.append((kind, text[i + 1:]))
                    i = size
                else:
                    tokens.append((kind, text[i + 1:close]))
                    i = close + 1
            elif i < size:
                tokens.append((kind, text[i]))
                i += 1
            continue
        if char.isdigit():
            j = i
            while j < size and (text[j].isdigit() or text[j] == "."):
                j += 1
            tokens.append(("atom", text[i:j]))
            i = j
            continue
        if char.isascii() and char.isalpha():
            j = i
            while j < size and text[j].isascii() and text[j].isalpha():
                j += 1
            tokens.append(("atom", text[i:j]))
            i = j
            continue
        if _CJK.match(char):
            j = i
            while j < size and _CJK.match(text[j]):
                j += 1
            tokens.append(("text", text[i:j]))
            i = j
            continue
        if char in _OPEN_FOR:
            tokens.append(("open", char))
            i += 1
            continue
        if char in _CLOSE_FOR:
            tokens.append(("close", char))
            i += 1
            continue
        if char in "/÷／":
            tokens.append(("frac", char))
            i += 1
            continue
        if char in "Σ∑":
            tokens.append(("nary", "∑"))
            i += 1
            continue
        if char == "∏":
            tokens.append(("nary", "∏"))
            i += 1
            continue
        if char == "√":
            tokens.append(("sqrt", char))
            i += 1
            continue
        if char in _OP_MAP or char in "=<>≤≥≠≈±≡+×·,，、:：;；…":
            tokens.append(("op", _normalize_op(char)))
            i += 1
            continue
        tokens.append(("atom", char))
        i += 1
    return tokens


def _modifier_run(value: str) -> str:
    return _run(value, upright=not (value.isascii() and value.isalpha()))


def _attach(nodes: list[str], kind: str, value: str) -> None:
    content = _modifier_run(value)
    if not nodes:
        nodes.append(_run(value, upright=True))
        return
    base = nodes.pop()
    nodes.append(_sub(base, content) if kind == "sub" else _sup(base, content))


def _apply_modifiers(tokens: list[tuple[str, str]], i: int, node: str) -> tuple[str, int]:
    while i < len(tokens) and tokens[i][0] in ("sub", "sup"):
        kind, value = tokens[i]
        content = _modifier_run(value)
        node = _sub(node, content) if kind == "sub" else _sup(node, content)
        i += 1
    return node, i


def _read_limits(tokens: list[tuple[str, str]], i: int) -> tuple[str | None, str | None, int]:
    sub = sup = None
    while i < len(tokens) and tokens[i][0] in ("sub", "sup"):
        kind, value = tokens[i]
        if kind == "sub":
            sub = _modifier_run(value)
        else:
            sup = _modifier_run(value)
        i += 1
    return sub, sup, i


def _read_atom(tokens: list[tuple[str, str]], i: int) -> tuple[str | None, int]:
    if i >= len(tokens):
        return None, i
    kind, value = tokens[i]
    if kind == "open":
        inner, i = _parse_linear(tokens, i + 1, _OPEN_FOR[value])
        node = _delimiter(inner, value)
    elif kind == "nary":
        sub, sup, i = _read_limits(tokens, i + 1)
        operand = None
        if i < len(tokens) and tokens[i][0] not in ("op", "close", "frac"):
            operand, i = _read_atom(tokens, i)
        node = _nary(value, operand or "", sub, sup)
    elif kind == "sqrt":
        operand, i = _read_atom(tokens, i + 1) if i + 1 < len(tokens) else (None, i + 1)
        node = _radical(operand or "")
    elif kind == "atom" and value.lower() in ("sum", "sigma"):
        sub, sup, i = _read_limits(tokens, i + 1)
        operand = None
        if i < len(tokens) and tokens[i][0] not in ("op", "close", "frac"):
            operand, i = _read_atom(tokens, i)
        node = _nary("∑", operand or "", sub, sup)
    elif kind == "text":
        node = _run(value, upright=True, cjk=True)
        i += 1
    elif kind in ("atom", "op", "close"):
        node = _run(value, upright=(kind != "atom"))
        i += 1
    else:
        node = _run(str(value), upright=True)
        i += 1
    return _apply_modifiers(tokens, i, node)


def _parse_linear(tokens: list[tuple[str, str]], i: int,
                  stop: str | None = None) -> tuple[list[str], int]:
    nodes: list[str] = []
    while i < len(tokens):
        kind, value = tokens[i]
        if kind == "close" and stop is not None and value == stop:
            return nodes, i + 1
        if kind == "frac":
            if not nodes:
                nodes.append(_run("÷", upright=True))
                i += 1
                continue
            numerator = nodes.pop()
            if i + 1 < len(tokens):
                denominator, i = _read_atom(tokens, i + 1)
            else:
                denominator, i = None, i + 1
            if denominator is None:
                nodes.append(numerator)
                nodes.append(_run("÷", upright=True))
            else:
                nodes.append(_fraction(numerator, denominator))
            continue
        if kind in ("sub", "sup"):
            _attach(nodes, kind, value)
            i += 1
            continue
        node, i = _read_atom(tokens, i)
        if node:
            nodes.append(node)
    return nodes, i


def linear_to_omml(expression: str) -> str:
    """Convert a plain, single-line formula to an ``m:oMath`` fragment."""
    nodes, _ = _parse_linear(_linear_tokens(str(expression or "")), 0)
    return _wrap(nodes)


# ---------------------------------------------------------------------------
# LaTeX subset: $Q=\sum_{i=1}^{n}\frac{q_i}{Q_i}$
# ---------------------------------------------------------------------------

_SYMBOLS = {
    "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "epsilon": "ε",
    "varepsilon": "ε", "zeta": "ζ", "eta": "η", "theta": "θ", "vartheta": "ϑ",
    "iota": "ι", "kappa": "κ", "lambda": "λ", "mu": "μ", "nu": "ν", "xi": "ξ",
    "pi": "π", "rho": "ρ", "sigma": "σ", "tau": "τ", "upsilon": "υ",
    "phi": "φ", "varphi": "φ", "chi": "χ", "psi": "ψ", "omega": "ω",
    "Gamma": "Γ", "Delta": "Δ", "Theta": "Θ", "Lambda": "Λ", "Xi": "Ξ",
    "Pi": "Π", "Sigma": "Σ", "Upsilon": "Υ", "Phi": "Φ", "Psi": "Ψ",
    "Omega": "Ω", "sum": "∑", "prod": "∏", "int": "∫", "oint": "∮",
    "times": "×", "div": "÷", "cdot": "·", "pm": "±", "mp": "∓",
    "le": "≤", "leq": "≤", "ge": "≥", "geq": "≥", "ne": "≠", "neq": "≠",
    "approx": "≈", "equiv": "≡", "propto": "∝", "infty": "∞",
    "partial": "∂", "nabla": "∇", "degree": "°", "percent": "%",
    "rightarrow": "→", "leftarrow": "←", "leftrightarrow": "↔",
    "to": "→", "ldots": "…", "cdots": "⋯", "dots": "…",
    "{": "{", "}": "}", "_": "_", "%": "%", "&": "&", "#": "#",
}


def _latex_tokens(text: str) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    i, size = 0, len(text)
    while i < size:
        char = text[i]
        if char.isspace():
            i += 1
            continue
        if char == "\\":
            j = i + 1
            if j < size and text[j].isalpha():
                while j < size and text[j].isalpha():
                    j += 1
                tokens.append(("cmd", text[i + 1:j]))
                i = j
            else:
                tokens.append(("cmd", text[j] if j < size else ""))
                i = j + 1
            continue
        if char in "{}":
            tokens.append((char, char))
            i += 1
            continue
        if char in "^_":
            tokens.append((char, char))
            i += 1
            continue
        if char.isdigit():
            j = i
            while j < size and (text[j].isdigit() or text[j] == "."):
                j += 1
            tokens.append(("atom", text[i:j]))
            i = j
            continue
        if char.isalpha():
            tokens.append(("atom", char))
            i += 1
            continue
        if char == "/":
            tokens.append(("frac", char))
            i += 1
            continue
        if char in "=<>≤≥≠≈±+−-×÷·,;:!()[]|":
            tokens.append(("op", _normalize_op(char)))
            i += 1
            continue
        tokens.append(("atom", char))
        i += 1
    return tokens


def _latex_text_arg(tokens: list[tuple[str, str]], i: int) -> tuple[str, int]:
    """Capture the literal contents of ``\\text{...}`` as one upright run."""
    if i >= len(tokens) or tokens[i][0] != "{":
        return _run("", upright=True), i
    i += 1
    parts: list[str] = []
    while i < len(tokens) and tokens[i][0] != "}":
        kind, value = tokens[i]
        parts.append(_SYMBOLS.get(value, value) if kind == "cmd" else value)
        i += 1
    text = "".join(parts)
    return _run(text, upright=True, cjk=bool(_CJK.search(text))), min(i + 1, len(tokens))


def _latex_arg(tokens: list[tuple[str, str]], i: int) -> tuple[str, int]:
    if i >= len(tokens):
        return "", i
    if tokens[i][0] == "{":
        nodes, i = _latex_nodes(tokens, i + 1, "}")
        return "".join(nodes), i
    node, i = _latex_atom(tokens, i)
    while i < len(tokens) and tokens[i][0] in ("^", "_"):
        kind = tokens[i][0]
        content, i = _latex_arg(tokens, i + 1)
        node = _sub(node, content) if kind == "_" else _sup(node, content)
    return node or "", i


def _latex_operand(tokens: list[tuple[str, str]], i: int) -> tuple[str, int]:
    """Read the summand/integrand: one atom plus modifiers and one fraction."""
    node, i = _latex_atom(tokens, i)
    while i < len(tokens) and tokens[i][0] in ("^", "_"):
        kind = tokens[i][0]
        content, i = _latex_arg(tokens, i + 1)
        node = _sub(node, content) if kind == "_" else _sup(node, content)
    if i < len(tokens) and tokens[i][0] == "frac":
        denominator, i = _latex_arg(tokens, i + 1)
        node = _fraction(node, denominator)
    return node, i


def _latex_command(tokens: list[tuple[str, str]], i: int) -> tuple[str, int]:
    name = tokens[i][1]
    i += 1
    if name in ("frac", "dfrac", "tfrac"):
        numerator, i = _latex_arg(tokens, i)
        denominator, i = _latex_arg(tokens, i)
        return _fraction(numerator, denominator), i
    if name == "sqrt":
        degree = ""
        if i < len(tokens) and tokens[i] == ("atom", "["):
            i += 1
            parts: list[str] = []
            while i < len(tokens) and tokens[i] != ("atom", "]"):
                kind, value = tokens[i]
                parts.append(_SYMBOLS.get(value, value) if kind == "cmd" else value)
                i += 1
            i += 1
            degree = _run("".join(parts), upright=True)
        operand, i = _latex_arg(tokens, i)
        return _radical(operand, degree), i
    if name in ("sum", "prod", "int", "oint"):
        char = {"sum": "∑", "prod": "∏", "int": "∫", "oint": "∮"}[name]
        sub = sup = None
        while i < len(tokens) and tokens[i][0] in ("^", "_"):
            if tokens[i][0] == "_":
                sub, i = _latex_arg(tokens, i + 1)
            else:
                sup, i = _latex_arg(tokens, i + 1)
        operand = ""
        if i < len(tokens) and tokens[i][0] not in ("op", "}", "close"):
            operand, i = _latex_operand(tokens, i)
        return _nary(char, operand, sub, sup), i
    if name in ("text", "mathrm", "textrm", "operatorname", "mathbf", "mathit"):
        return _latex_text_arg(tokens, i)
    if name in _SYMBOLS:
        return _run(_SYMBOLS[name], upright=True), i
    if name in ("left", "right"):
        return "", i
    if name in ("quad", "qquad", ",", ";", ":", "!", " "):
        return _run(" ", upright=True), i
    # Unknown command: keep its name as text so no term is lost.
    return _run(name, upright=True), i


def _latex_atom(tokens: list[tuple[str, str]], i: int) -> tuple[str, int]:
    kind, value = tokens[i]
    if kind == "{":
        nodes, i = _latex_nodes(tokens, i + 1, "}")
        return "".join(nodes), i
    if kind == "cmd":
        return _latex_command(tokens, i)
    if kind == "atom":
        italic = value.isascii() and value.isalpha() and len(value) == 1
        return _run(value, upright=not italic), i + 1
    if kind == "op":
        return _run(value, upright=True), i + 1
    return _run(value, upright=True), i + 1


def _latex_nodes(tokens: list[tuple[str, str]], i: int,
                 stop: str | None = None) -> tuple[list[str], int]:
    nodes: list[str] = []
    while i < len(tokens):
        kind, value = tokens[i]
        if kind == stop:
            return nodes, i + 1
        if kind == "frac":
            if not nodes:
                nodes.append(_run("÷", upright=True))
                i += 1
                continue
            numerator = nodes.pop()
            denominator, i = _latex_arg(tokens, i + 1)
            nodes.append(_fraction(numerator, denominator))
            continue
        if kind in ("^", "_"):
            content, i = _latex_arg(tokens, i + 1)
            base = nodes.pop() if nodes else ""
            nodes.append(_sub(base, content) if kind == "_" else _sup(base, content))
            continue
        node, i = _latex_atom(tokens, i)
        if node:
            nodes.append(node)
    return nodes, i


def latex_to_omml(expression: str) -> str:
    """Convert a LaTeX math expression (without ``$`` delimiters)."""
    nodes, _ = _latex_nodes(_latex_tokens(str(expression or "")), 0)
    return _wrap(nodes)


# ---------------------------------------------------------------------------
# Detection helpers used by the DOCX renderers
# ---------------------------------------------------------------------------

_MATH_SPAN = re.compile(
    r"\$\$(.+?)\$\$|\$(.+?)\$|\\\((.+?)\\\)|\\\[(.+?)\\\]", re.S)
_DISPLAY_LATEX = re.compile(r"^\$\$(.+?)\$\$$|^\\\[(.+?)\\\]$", re.S)
_FORMULA_PREFIX = re.compile(r"^(公式|计算式)\s*[:：]\s*")
_TRAILING_TAG = re.compile(r"〔[^〕]+〕\s*$")
_BARE_FORMULA = re.compile(
    r"^[A-Za-z0-9\s_^{}()\[\]+\-−–—×÷·*/=＝<>＜＞≤≥≠≈±＋－,.:;：；…'′″%‰°"
    r"Σ∑√∫∏∞→←↔⇌↑↓↕℃₀-ₜ⁰-⁹（）]+$")
_SIGNAL = re.compile(r"[=＝Σ∑]")


def split_math(text: str) -> list[tuple[str, str]]:
    """Split text into ``('text', ...)`` / ``('math', latex)`` chunks."""
    value = str(text or "")
    result: list[tuple[str, str]] = []
    position = 0
    for match in _MATH_SPAN.finditer(value):
        if match.start() > position:
            result.append(("text", value[position:match.start()]))
        expression = next(group for group in match.groups() if group is not None)
        result.append(("math", expression))
        position = match.end()
    if position < len(value):
        result.append(("text", value[position:]))
    return result


def _source_to_omml(expression: str) -> str:
    return latex_to_omml(expression) if "\\" in expression else linear_to_omml(expression)


def _looks_like_formula(text: str) -> bool:
    value = _TRAILING_TAG.sub("", str(text or "")).strip().rstrip("。；;，,")
    if not (1 < len(value) <= 160) or not _SIGNAL.search(value):
        return False
    if "EF-" in value or "KB" in value:
        return False
    if not _BARE_FORMULA.match(value):
        return False
    if not re.search(r"[A-Za-z]", value):
        return False
    return bool(re.search(r"[=Σ∑+−×÷*/√<>≤≥]", value))


def formula_line(text: str) -> tuple[str, str] | None:
    """Return ``(label, omml)`` when a body line is a standalone formula.

    ``label`` is the leading ``公式：`` / ``计算式：`` text (empty for a bare
    equation).  ``None`` means the line is ordinary prose.
    """
    value = str(text or "").strip()
    if not value:
        return None
    display = _DISPLAY_LATEX.match(value)
    if display:
        expression = display.group(1) or display.group(2) or ""
        if not expression:
            return None
        return "", latex_to_omml(expression)
    prefix = _FORMULA_PREFIX.match(value)
    if prefix:
        expression = _TRAILING_TAG.sub("", value[prefix.end():]).strip()
        if not expression or not _SIGNAL.search(expression):
            return None
        return value[:prefix.end()].strip(), _source_to_omml(expression)
    expression = _TRAILING_TAG.sub("", value).strip()
    if not _looks_like_formula(expression):
        return None
    return "", linear_to_omml(expression)


__all__ = [
    "formula_line",
    "latex_to_omml",
    "linear_to_omml",
    "split_math",
]
