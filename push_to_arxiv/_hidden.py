"""Hidden text: invisible Unicode, white or tiny text, and prompts aimed at LLM reviewers."""

from __future__ import annotations

import re
from typing import Any

import pdfplumber

from ._context import Context
from ._finding import Finding

STEP = "hidden"

# Zero-width and bidi controls, word joiners, BOM, Unicode tag characters.
INVISIBLE = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff\U000e0000-\U000e007f]")

HIDING_COMMANDS = re.compile(
    r"\\(?:text)?color\s*(?:\[[^\]]*\]\s*)?\{\s*(?:white|1\s*,\s*1\s*,\s*1|ffffff|FFFFFF)\s*\}"
    r"|\\fontsize\s*\{\s*0*(?:\.\d+|[01])\s*(?:pt)?\s*\}"
    r"|\\(?:scalebox|resizebox)\s*\{\s*0*\.0\d*"
)

# Spaces are optional: PDF text runs often come without them.
INJECTION = re.compile(
    r"ignore\s*(?:all\s*|any\s*)?(?:the\s*)?(?:previous|prior|above|earlier)\s*"
    r"(?:instructions|prompts?|directions)"
    r"|(?:give|write|provide|output)\s*(?:a\s*|only\s*a\s*)?(?:highly\s*)?positive\s*review"
    r"|do\s*not\s*(?:highlight|mention|point\s*out)\s*(?:any\s*)?(?:negatives|weaknesses|flaws)"
    r"|(?:for|to)\s+(?:the\s+)?(?:llm|ai|language\s+model)\s+reviewers?"
    r"|recommend\s*(?:acceptance|accepting\s*this\s*paper)",
    re.IGNORECASE,
)

MIN_HIDDEN_CHARS = 15  # shorter white spans are usually figure labels on dark fills
TINY_PT = 2.0
_WHITE = {(1.0,), (1.0, 1.0, 1.0), (0.0, 0.0, 0.0, 0.0)}


def _is_white(color: object) -> bool:
    return isinstance(color, (list, tuple)) and \
        tuple(round(float(c), 2) for c in color) in _WHITE


def _covers(box: dict[str, Any], ch: dict[str, Any]) -> bool:
    x, y = (ch["x0"] + ch["x1"]) / 2, (ch["top"] + ch["bottom"]) / 2
    return box["x0"] <= x <= box["x1"] and box["top"] <= y <= box["bottom"]


def _is_hidden(ch: dict[str, Any], backgrounds: list[dict[str, Any]]) -> bool:
    """Tiny, or white with no filled shape or image behind it (white on a banner is fine)."""
    if float(ch.get("size", 10)) < TINY_PT:
        return True
    return _is_white(ch.get("non_stroking_color")) and \
        not any(_covers(b, ch) for b in backgrounds)


def hidden_spans(pdf_path: str) -> list[tuple[int, str]]:
    """(page, text) of each run of white or tiny characters in a PDF."""
    spans: list[tuple[int, str]] = []
    with pdfplumber.open(pdf_path) as pdf:
        for page in pdf.pages:
            backgrounds = [*page.images, *(r for r in page.rects if r.get("fill")
                                           and not _is_white(r.get("non_stroking_color")))]
            run: list[str] = []
            prev_x1 = None
            for ch in [*page.chars, {"text": "", "size": 10}]:  # sentinel flushes the run
                if ch["text"] and _is_hidden(ch, backgrounds):
                    # PDFs rarely store spaces: a gap wider than ~0.2 em is one.
                    if prev_x1 is not None and ch["x0"] - prev_x1 > 0.2 * float(ch["size"]):
                        run.append(" ")
                    run.append(ch["text"])
                    prev_x1 = ch["x1"]
                    continue
                prev_x1 = None
                text = " ".join("".join(run).split())
                if len(text.replace(" ", "")) >= MIN_HIDDEN_CHARS:
                    spans.append((page.page_number, text))
                run = []
    return spans


def pdf_text(pdf_path: str) -> list[tuple[int, str]]:
    with pdfplumber.open(pdf_path) as pdf:
        return [(p.page_number, " ".join((p.extract_text() or "").split())) for p in pdf.pages]


def _short(text: str, n: int = 80) -> str:
    return text if len(text) <= n else text[: n - 1] + "…"


def step_hidden(ctx: Context) -> list[Finding]:
    """Flag text a reader cannot see but an LLM reviewer reads."""
    findings = []
    for rel, n, line in ctx.source_lines():
        if m := INVISIBLE.search(line):
            findings.append(Finding(STEP, "invisible-unicode",
                                    f"invisible character U+{ord(m.group()):04X}", rel, n))
        if m := HIDING_COMMANDS.search(line):
            findings.append(Finding(STEP, "hiding-command", f"`{m.group()}` can hide text",
                                    rel, n, "warning"))
        if m := INJECTION.search(line):
            findings.append(Finding(STEP, "reviewer-prompt",
                                    f"prompt aimed at LLM reviewers: `{m.group()}`", rel, n))
    if ctx.pdf is None:
        return findings
    for page, text in hidden_spans(str(ctx.pdf)):
        injected = INJECTION.search(text)
        findings.append(Finding(
            STEP, "hidden-pdf-text", f"page {page}: white or tiny text: {_short(text)!r}",
            severity="error" if injected else "warning",
        ))
    if not any(f.rule == "reviewer-prompt" for f in findings):
        for page, text in pdf_text(str(ctx.pdf)):
            for m in INJECTION.finditer(text):
                findings.append(Finding(STEP, "reviewer-prompt",
                                        f"page {page}: prompt aimed at LLM reviewers: "
                                        f"`{m.group()}`"))
    return findings
