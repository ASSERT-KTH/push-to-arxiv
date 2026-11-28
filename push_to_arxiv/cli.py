"""Command-line entry point: `push-to-arxiv check PAPER_DIR`."""

from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
from pathlib import Path

from ._context import Context
from ._finding import Finding
from ._pipeline import STEPS

EPILOG = """\
steps, in order:
  build           latexmk on a copy; LaTeX errors, undefined refs; produces the .bbl
  clean           arxiv_latex_cleaner: comments, \\todo, unused files
  verify          pdflatex on the cleaned tree, as arXiv does
  package         <paper>-arxiv.tar.gz, 50 MB limit, file names
  hidden          invisible Unicode, white/tiny text, prompts aimed at LLM reviewers
  anonymization   double-blind leftovers, PDF Title/Author metadata
  pdf             Type 3 and unembedded fonts, low-resolution images, overfull lines
  metadata        <paper>-arxiv-metadata.txt for the arXiv form; abstract checks
  html            <paper>-html/ rendered by LaTeXML, as arXiv's HTML version
  links           every URL resolves; code repositories have an archived snapshot
  hallucinations  check-hallucinations on the .bib files
  llmism          llmism detect on the shipped .tex files

output: one `file:line: severity: step/rule: message` per finding, then one
`<name>: path` per output. --json prints
{"tarball": path|null, "outputs": {name: path}, "findings": [...]}.
exit status: 0 no error finding, 1 error findings, 2 usage error.
"""


def find_main(src: Path) -> str | None:
    """The single top-level .tex file with \\documentclass, else None."""
    mains = [
        p for p in sorted(src.glob("*.tex"))
        if re.search(r"^\s*\\documentclass", p.read_text(errors="replace"), re.MULTILINE)
    ]
    return mains[0].name if len(mains) == 1 else None


def run(src: Path, main: str, out: Path, skip: set[str]) -> tuple[dict[str, Path], list[Finding]]:
    findings: list[Finding] = []
    with tempfile.TemporaryDirectory(prefix="push-to-arxiv-") as work:
        ctx = Context(src=src.resolve(), main=main, work=Path(work), out=out)
        for name, step in STEPS.items():
            if name not in skip:
                findings.extend(step(ctx))
    return ctx.outputs, findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="push-to-arxiv",
        description="Check a LaTeX paper and package a clean arXiv submission.",
        epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check", help="run the pipeline on a paper directory",
                           epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    check.add_argument("paper", type=Path, help="directory holding the LaTeX source")
    check.add_argument("--main", help="main .tex file (default: the one with \\documentclass)")
    check.add_argument("--out", type=Path, default=Path("."),
                       help="directory for the tarball (default: current directory)")
    check.add_argument("--skip", default="", help=f"comma-separated steps to skip: {','.join(STEPS)}")
    check.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(argv)

    src = args.paper
    if not src.is_dir():
        parser.error(f"{src} is not a directory")
    skip = {s for s in args.skip.split(",") if s}
    if unknown := skip - set(STEPS):
        parser.error(f"unknown step(s): {','.join(sorted(unknown))}")
    main_tex = args.main or find_main(src)
    if not main_tex or not (src / main_tex).is_file():
        parser.error("cannot tell the main .tex file; pass --main")

    outputs, findings = run(src, main_tex, args.out, skip)
    if args.json:
        tarball = outputs.get("tarball")
        print(json.dumps({"tarball": str(tarball) if tarball else None,
                          "outputs": {k: str(v) for k, v in outputs.items()},
                          "findings": [f.to_dict() for f in findings]}, indent=1))
    else:
        for f in findings:
            print(f)
        for name, path in outputs.items():
            print(f"{name}: {path}")
    return 1 if any(f.severity == "error" for f in findings) else 0


if __name__ == "__main__":
    sys.exit(main())
