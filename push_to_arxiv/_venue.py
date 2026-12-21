"""Where the paper is submitted, left in a public arXiv version, and draft page geometry.

A preprint names no venue it is under submission to: journal classes print it unless
told otherwise (svjour3's "<journal> manuscript No." box, elsarticle's "Preprint
submitted to <journal>", acmart's "Manuscript submitted to ACM"). The class itself may
stay; its venue macros and their printed lines may not. Citations of papers published in
a venue are not venue mentions, so the PDF text is matched only against the phrases
these classes and authors use for a submission.
"""

from __future__ import annotations

import re

import pdfplumber

from ._context import Context
from ._finding import Finding

STEP = "venue"

TEX_RULES: list[tuple[str, re.Pattern[str], str]] = [
    ("journal-name", re.compile(r"\\journalname\s*\{(?!\s*\})"),
     "\\journalname prints \"<journal> manuscript No.\" above the title; drop it"),
    ("journal-macro", re.compile(r"\\journal\s*\{(?!\s*\})"),
     "\\journal prints \"Preprint submitted to <journal>\"; drop it"),
    ("acm-venue", re.compile(r"\\acm(?:Conference|Journal|Booktitle|SubmissionID)\s*[\[{]"),
     "an ACM venue macro prints the venue; drop it (and use the nonacm option)"),
]

# What a reader of the PDF sees that says where the paper is submitted or reviewed. PDF text
# extraction may drop the spaces of a font ("ManuscriptsubmittedtoACM"): words are joined by \s*.
PDF_RULES: list[tuple[str, re.Pattern[str], str]] = [
    ("manuscript-box", re.compile(r"manuscript\s*No\.|inserted\s*by\s*the\s*editor"),
     "the journal's \"manuscript No. (will be inserted by the editor)\" box"),
    ("receipt-date", re.compile(r"date\s*of\s*receipt\s*and\s*acceptance", re.IGNORECASE),
     "the journal's \"date of receipt and acceptance\" line; set \\date{}"),
    ("submitted-to", re.compile(r"(?:Preprint|Manuscript|Paper)\s*submitted\s*to\s*[A-Z]|"
                                r"\bUnder\s*review\s*(?:at|for)\s*[A-Z]|"
                                r"\bSubmitted\s*to\s*[A-Z]"),
     "the venue the paper is submitted to"),
]

# Page sizes of a public PDF, in points, and the tolerance.
PAGES = {"A4": (595.3, 841.9), "US Letter": (612.0, 792.0)}
TOLERANCE = 3.0


def text_findings(text: str, main: str) -> list[Finding]:
    """One finding per rule that matches the PDF text, quoting the first match."""
    findings = []
    for rule, pattern, message in PDF_RULES:
        if m := pattern.search(text):
            around = " ".join(text[max(0, m.start() - 40):m.end() + 40].split())
            findings.append(Finding(STEP, rule, f"{message}: ...{around}...", main))
    return findings


def page_finding(width: float, height: float, main: str) -> Finding | None:
    for w, h in PAGES.values():
        if abs(width - w) <= TOLERANCE and abs(height - h) <= TOLERANCE:
            return None
    return Finding(STEP, "page-size",
                   f"the page is {width:.0f}x{height:.0f} pt, neither A4 nor US Letter: a draft "
                   "or preview geometry left in the source?", main, severity="warning")


def step_venue(ctx: Context) -> list[Finding]:
    findings = []
    for rel, n, line in ctx.source_lines():
        for rule, pattern, message in TEX_RULES:
            if pattern.search(line):
                findings.append(Finding(STEP, rule, message, rel, n))
    if ctx.pdf is not None:
        with pdfplumber.open(ctx.pdf) as pdf:
            text = "\n".join(page.extract_text() or "" for page in pdf.pages)
            first = pdf.pages[0] if pdf.pages else None
            size = (float(first.width), float(first.height)) if first else None
        findings += text_findings(text, ctx.main)
        if size and (f := page_finding(*size, ctx.main)):
            findings.append(f)
    return findings
