"""HTML render with LaTeXML, the converter behind arXiv's HTML papers."""

from __future__ import annotations

import re
import shutil

from ._context import Context, missing_tool, run
from ._finding import Finding

STEP = "html"
_MESSAGE = re.compile(
    r"^(Error|Warning):(\w+):(\S*) (.*?)(?: at (\S+?); line (\d+)(?: col \d+)?)?$", re.MULTILINE
)


def parse_latexml(stderr: str) -> list[tuple[str, str, str, str | None, int]]:
    """(level, category, message, file, line) of each LaTeXML error or warning."""
    out = []
    for m in _MESSAGE.finditer(stderr):
        level, category, what, text, file, line = m.groups()
        out.append((level, category, f"{what} {text}".strip(), file, int(line or 0)))
    return out


def step_html(ctx: Context) -> list[Finding]:
    """Render the cleaned source to <out>/<paper>-html/ and report what LaTeXML could not."""
    if not ctx.clean_dir.exists():
        return [Finding(STEP, "no-clean", "the clean step did not run")]
    exe = shutil.which("latexmlc")
    if not exe:
        return missing_tool(STEP, "latexmlc")
    dest = (ctx.out / f"{ctx.name}-html").resolve()
    if dest.exists():
        shutil.rmtree(dest)
    src = ctx.work / "html-src"
    shutil.copytree(ctx.clean_dir, src)
    proc = run([exe, f"--dest={dest / 'index.html'}", "--format=html5", "--nocomments",
                ctx.main], src, timeout=1800)
    findings = []
    seen = set()
    for _level, category, message, file, line in parse_latexml(proc.stderr):
        if (category, message) in seen:
            continue
        seen.add((category, message))
        rel = file if file and (ctx.src / file).exists() else ctx.main
        findings.append(Finding(
            STEP, f"latexml-{category}".replace("_", "-"),
            f"{message} (arXiv's HTML version will differ from the PDF here)",
            rel, ctx.source_line(rel, line) if file else 0, "warning"))
    if not (dest / "index.html").exists():
        findings.append(Finding(STEP, "no-html", "LaTeXML produced no HTML", ctx.main))
    else:
        ctx.outputs["html"] = dest
    return findings
