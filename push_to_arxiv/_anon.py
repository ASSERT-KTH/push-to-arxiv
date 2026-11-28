"""Leftovers of double-blind review in a public arXiv version, and PDF metadata."""

from __future__ import annotations

import re

import pdfplumber

from ._context import Context
from ._finding import Finding, Severity

STEP = "anonymization"

TEX_RULES: list[tuple[str, re.Pattern[str], str, Severity]] = [
    ("anonymous-author", re.compile(r"\\author\s*(?:\[[^\]]*\])?\s*\{\s*Anonymous", re.IGNORECASE),
     "the author is `Anonymous`", "error"),
    ("anonymous-mode",
     re.compile(r"\\documentclass\s*\[[^\]]*\b(?:anonymous|anon|blind)\b[^\]]*\]"),
     "the document class is in anonymous mode", "error"),
    ("review-mode",
     re.compile(r"\\(?:documentclass|usepackage)\s*\[[^\]]*\b(?:review|submission)\b[^\]]*\]"),
     "a review/submission option is on", "warning"),
    ("anonymous-link", re.compile(r"anonymous\.4open\.science|anonymous\.github\.io"),
     "an anonymized artifact link; point to the real repository", "error"),
    ("line-numbers", re.compile(r"\\linenumbers\b|\\usepackage(?:\[[^\]]*\])?\{lineno\}"),
     "review line numbers are on", "warning"),
    ("blind-placeholder",
     re.compile(r"\b(?:anonymi[sz]ed|omitted|removed)\s+for\s+(?:double[- ])?blind\s+review",
                re.IGNORECASE),
     "a placeholder left from blind review", "error"),
]


def step_anonymization(ctx: Context) -> list[Finding]:
    findings = []
    for rel, n, line in ctx.source_lines():
        for rule, pattern, message, severity in TEX_RULES:
            if pattern.search(line):
                findings.append(Finding(STEP, rule, message, rel, n, severity))
    if ctx.pdf is not None:
        with pdfplumber.open(ctx.pdf) as pdf:
            meta = {k: str(v) for k, v in (pdf.metadata or {}).items()}
        if not meta.get("Title", "").strip():
            findings.append(Finding(
                STEP, "no-pdf-title",
                "the PDF has no Title metadata; set \\hypersetup{pdftitle={...}} "
                "so search engines and reference managers index it", ctx.main,
                severity="warning"))
        if "anonymous" in meta.get("Author", "").lower():
            findings.append(Finding(STEP, "anonymous-pdf-author",
                                    f"the PDF Author metadata is {meta['Author']!r}", ctx.main))
    return findings
