"""PDF quality: fonts (Type 3, not embedded), low-resolution images, overfull lines."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

from ._context import Context, missing_tool, run
from ._finding import Finding

STEP = "pdf"
MIN_PPI = 150  # below this, raster figures look blurry in print and zoom
MAX_OVERFULL_PT = 5.0
_OVERFULL = re.compile(r"Overfull \\hbox \((\d+(?:\.\d+)?)pt too wide\) .*?at lines? (\d+)")


def parse_table(text: str) -> list[dict[str, str]]:
    """Rows of a poppler table (pdffonts, pdfimages -list).

    pdffonts breaks its dashed rule per column, and its values contain spaces
    ("Type 1C"); pdfimages draws one unbroken rule and has no spaces in values.
    """
    lines = text.splitlines()
    rule = next((i for i, line in enumerate(lines) if line.startswith("---")), None)
    if rule is None or rule == 0:
        return []
    header, body = lines[rule - 1], [line for line in lines[rule + 1:] if line.strip()]
    spans = [(m.start(), m.end()) for m in re.finditer(r"-+", lines[rule])]
    if len(spans) > 1:
        names = [header[a:b + 1].strip() for a, b in spans]
        return [{n: line[a:b + 1].strip() for n, (a, b) in zip(names, spans, strict=True)}
                for line in body]
    names = header.replace("object ID", "object id").split()
    return [dict(zip(names, line.split(), strict=False)) for line in body]


def font_findings(pdffonts_out: str, main: str) -> list[Finding]:
    findings = []
    for row in parse_table(pdffonts_out):
        name = row.get("name", "?")
        if row.get("type", "").startswith("Type 3"):
            findings.append(Finding(STEP, "type3-font",
                                    f"bitmap Type 3 font {name}: blurry on screen; "
                                    "use vector fonts (cm-super, lmodern) or re-export the figure",
                                    main, severity="warning"))
        if row.get("emb") == "no":
            findings.append(Finding(STEP, "font-not-embedded",
                                    f"font {name} is not embedded", main, severity="warning"))
    return findings


def image_findings(pdfimages_out: str, main: str) -> list[Finding]:
    findings, seen = [], set()
    for row in parse_table(pdfimages_out):
        if row.get("type") != "image":
            continue
        try:
            ppi = min(int(row["x-ppi"]), int(row["y-ppi"]))
        except (KeyError, ValueError):
            continue
        key = (row.get("width"), row.get("height"), ppi)
        if ppi < MIN_PPI and key not in seen:
            seen.add(key)
            findings.append(Finding(
                STEP, "low-resolution-image",
                f"page {row.get('page')}: {row.get('width')}x{row.get('height')} image "
                f"at {ppi} ppi (< {MIN_PPI}); use a vector figure or a larger bitmap",
                main, severity="warning"))
    return findings


def overfull_findings(log: Path, main: str) -> list[Finding]:
    if not log.exists():
        return []
    return [
        Finding(STEP, "overfull-hbox",
                f"a line sticks {m.group(1)}pt into the margin near input line {m.group(2)} "
                "(file per the LaTeX log)", main, severity="warning")
        for m in _OVERFULL.finditer(log.read_text(errors="replace"))
        if float(m.group(1)) > MAX_OVERFULL_PT
    ]


def step_pdf(ctx: Context) -> list[Finding]:
    if ctx.pdf is None:
        return [Finding(STEP, "no-pdf", "no PDF was built", ctx.main)]
    findings = []
    for tool in ("pdffonts", "pdfimages"):
        if not shutil.which(tool):
            return missing_tool(STEP, tool)
    findings += font_findings(run(["pdffonts", str(ctx.pdf)], ctx.work).stdout, ctx.main)
    findings += image_findings(run(["pdfimages", "-list", str(ctx.pdf)], ctx.work).stdout,
                               ctx.main)
    findings += overfull_findings(ctx.build_dir / Path(ctx.main).with_suffix(".log"), ctx.main)
    return findings
