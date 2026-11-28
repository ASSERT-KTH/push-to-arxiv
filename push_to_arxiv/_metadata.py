"""arXiv form metadata: title, authors, plain-text abstract, comments; abstract checks.

arXiv takes metadata only through its web form (or the SWORD API), never from a file
in the source tarball, so the step writes the fields ready to paste.
"""

from __future__ import annotations

import re

import pdfplumber

from ._context import Context, strip_comment
from ._finding import Finding
from ._links import urls_in

STEP = "metadata"
ABSTRACT_MAX = 1920  # arXiv's limit, in characters

_UNWRAP = re.compile(r"\\(?:emph|textbf|textit|texttt|textsc|textrm|textsf|mbox|text|"
                     r"underline|IEEEauthorblockN)\s*\{")
_DROP = re.compile(r"\\(?:thanks|footnote|label|inst|orcid|orcidID|email|affiliation|"
                   r"institution|IEEEauthorblockA)\s*(?:\[[^\]]*\])?\s*\{")
_CITE = re.compile(r"\\(?:cite\w*|ref|eqref|autoref|cref|Cref)\s*\{")


def braced(text: str, start: int) -> tuple[str, int]:
    """The content of the brace group opening at `start`, and the index after it."""
    depth = 0
    for i in range(start, len(text)):
        c = text[i]
        if c == "\\":
            continue
        if c == "{" and (i == 0 or text[i - 1] != "\\"):
            depth += 1
        elif c == "}" and text[i - 1] != "\\":
            depth -= 1
            if depth == 0:
                return text[start + 1:i], i + 1
    return text[start + 1:], len(text)


def _apply(pattern: re.Pattern[str], text: str, keep: bool) -> str:
    while m := pattern.search(text):
        inner, end = braced(text, m.end() - 1)
        text = text[:m.start()] + (inner if keep else "") + text[end:]
    return text


def command_args(text: str, name: str) -> list[str]:
    """Contents of every \\name[opt]{...} in text."""
    out = []
    for m in re.finditer(rf"\\{name}\s*(?:\[[^\]]*\])?\s*\{{", text):
        out.append(braced(text, m.end() - 1)[0])
    return out


def to_plain(tex: str) -> str:
    text = re.sub(r"\\\\(?:\s*\[[^\]]*\])?|\\newline\b", " ", tex)  # line breaks
    text = _apply(_DROP, text, keep=False)
    text = re.sub(r"\\href\s*\{([^}]*)\}\s*\{([^}]*)\}", r"\2 (\1)", text)
    text = re.sub(r"\\url\s*\{([^}]*)\}", r"\1", text)
    text = _apply(_UNWRAP, text, keep=True)
    for a, b in [("~", " "), ("\\%", "%"), ("\\&", "&"), ("\\_", "_"), ("\\#", "#"),
                 ("``", '"'), ("''", '"'), ("\\@", ""), ("\\ ", " ")]:
        text = text.replace(a, b)
    # font switches ({\\sc Name}) and the groups they leave behind
    text = re.sub(r"\\(?:sc|bf|it|em|tt|rm|sf|scshape|bfseries|itshape|upshape|normalfont)"
                  r"(?![A-Za-z])\s*", "", text)
    while True:  # bare groups, not command arguments: "{Episteme}" but not "\\cite{x}"
        text, n = re.subn(r"(?<![A-Za-z\\])\{([^{}]*)\}", r"\1", text)
        if not n:
            break
    return " ".join(text.split())


def leftover_macros(plain: str) -> list[str]:
    """LaTeX commands outside math that arXiv would show verbatim."""
    outside_math = re.sub(r"\$[^$]*\$", "", plain)
    return sorted(set(re.findall(r"\\[A-Za-z]+", outside_math)))


_NEWCOMMAND = re.compile(r"\\(?:newcommand|renewcommand|def)\s*\{?\\([A-Za-z]+)\}?\s*\{")


def expand_macros(fragment: str, text: str) -> str:
    """Expand the argument-free macros `text` defines (\\newcommand{\\name}{body})."""
    macros = {m.group(1): braced(text, m.end() - 1)[0] for m in _NEWCOMMAND.finditer(text)}
    for _ in range(3):  # macros using macros
        for name, body in macros.items():
            body = body.replace("\\xspace", "")
            def body_of(_m: re.Match[str], body: str = body) -> str:
                return body  # a function, so re.sub leaves the body's backslashes alone

            fragment = re.sub(rf"\\{name}(?![A-Za-z])(?:\{{\}})?", body_of, fragment)
    return fragment


def extract(text: str) -> dict[str, str]:
    """Title, authors and abstract (LaTeX) from the paper's text, macros expanded."""
    return {k: expand_macros(v, text) for k, v in _extract(text).items()}


def _extract(text: str) -> dict[str, str]:
    titles = command_args(text, "title")
    m = re.search(r"\\begin\{abstract\}(.*?)\\end\{abstract\}", text, re.DOTALL)
    abstract = m.group(1) if m else next(iter(command_args(text, "abstract")), "")
    names = []
    for block in command_args(text, "author"):
        block = re.split(r"\\\\", _apply(_DROP, block, keep=False))[0] \
            if "\\and" not in block else _apply(_DROP, block, keep=False)
        for part in re.split(r"\\and\b|\\AND\b|,", block):
            part = re.split(r"\\\\", part)[0]
            if name := to_plain(part).strip(" ,"):
                names.append(name)
    return {"title": titles[0] if titles else "", "abstract": abstract.strip(),
            "authors": ", ".join(names)}


def _paper_text(ctx: Context) -> str:
    order = [ctx.main] + [t for t in ctx.shipped_tex() if t != ctx.main]
    return "\n".join(
        "\n".join(strip_comment(line) for line in (ctx.src / t).read_text(errors="replace")
                  .splitlines())
        for t in order if (ctx.src / t).exists())


def step_metadata(ctx: Context) -> list[Finding]:
    text = _paper_text(ctx)
    meta = extract(text)
    findings = []
    title = to_plain(meta["title"])
    abstract = to_plain(meta["abstract"])
    if not title:
        findings.append(Finding(STEP, "no-title", "no \\title found", ctx.main))
    if not abstract:
        findings.append(Finding(STEP, "no-abstract",
                                "no abstract environment found; write the form's abstract by "
                                "hand", ctx.main, severity="warning"))
    if len(abstract) > ABSTRACT_MAX:
        findings.append(Finding(STEP, "abstract-too-long",
                                f"the abstract has {len(abstract)} characters; arXiv allows "
                                f"{ABSTRACT_MAX}", ctx.main))
    if _CITE.search(meta["abstract"]):
        findings.append(Finding(STEP, "abstract-cites",
                                "the abstract cites or cross-references; arXiv shows it "
                                "standalone, as `?`", ctx.main))
    if macros := leftover_macros(title):
        findings.append(Finding(STEP, "title-latex",
                                f"LaTeX left in the plain-text title: {', '.join(macros)}",
                                ctx.main, severity="warning"))
    if macros := leftover_macros(abstract):
        findings.append(Finding(STEP, "abstract-latex",
                                f"LaTeX left in the plain-text abstract: {', '.join(macros)}",
                                ctx.main, severity="warning"))
    if abstract and not urls_in(meta["abstract"]):
        body_links = urls_in(text)
        hint = (f"put {body_links[0]} in the abstract: arXiv's Code & Data tab and "
                "Papers with Code pick it up from there") if body_links else \
            "no code repository is linked anywhere in the paper"
        findings.append(Finding(STEP, "no-code-link", f"the abstract links no code; {hint}",
                                ctx.main, severity="warning"))

    pages = 0
    if ctx.pdf is not None:
        with pdfplumber.open(ctx.pdf) as pdf:
            pages = len(pdf.pages)
    figures = len(re.findall(r"\\begin\{figure\*?\}", text))
    tables = len(re.findall(r"\\begin\{table\*?\}", text))
    comments = ", ".join(f"{n} {w}{'s' if n != 1 else ''}" for n, w in
                         [(pages, "page"), (figures, "figure"), (tables, "table")] if n)
    ctx.out.mkdir(parents=True, exist_ok=True)
    path = ctx.out / f"{ctx.name}-arxiv-metadata.txt"
    path.write_text(
        f"# arXiv submission form fields for {ctx.name}: paste them at https://arxiv.org/submit\n"
        "# (arXiv reads metadata only from the form, not from the tarball). Check the authors.\n"
        f"Title: {title}\n"
        f"Authors: {meta['authors']}\n"
        f"Comments: {comments}\n"
        "License: CC BY 4.0 (widest reuse; arXiv's default license grants rights to arXiv only)\n"
        "Primary category: \n"
        "Cross-list categories: \n"
        "Journal-ref: \n"
        "DOI: \n"
        f"Abstract ({len(abstract)}/{ABSTRACT_MAX} characters):\n{abstract}\n"
    )
    ctx.outputs["metadata"] = path
    return findings
