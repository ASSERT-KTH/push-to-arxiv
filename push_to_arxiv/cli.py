"""Command-line entry point: `push-to-arxiv check PAPER_DIR`."""

from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
from pathlib import Path

from ._finding import Finding
from ._steps import STEPS, Context

EPILOG = """\
steps, in order: build (latexmk, produces the .bbl), clean (arxiv_latex_cleaner:
comments, \\todo, unused files), verify (pdflatex on the cleaned tree, as arXiv
does), package (.tar.gz, 50 MB limit), hallucinations (check-hallucinations on
the .bib files), llmism (llmism detect on the shipped .tex files).

output: one `file:line: severity: step/rule: message` per finding, then the
tarball path. --json prints {"tarball": path|null, "findings": [...]}.
exit status: 0 no error finding, 1 error findings, 2 usage error.
"""


def find_main(src: Path) -> str | None:
    """The single top-level .tex file with \\documentclass, else None."""
    mains = [
        p for p in sorted(src.glob("*.tex"))
        if re.search(r"^\s*\\documentclass", p.read_text(errors="replace"), re.MULTILINE)
    ]
    return mains[0].name if len(mains) == 1 else None


def run(src: Path, main: str, out: Path, skip: set[str]) -> tuple[Path | None, list[Finding]]:
    findings: list[Finding] = []
    with tempfile.TemporaryDirectory(prefix="push-to-arxiv-") as work:
        ctx = Context(src=src.resolve(), main=main, work=Path(work), out=out)
        for name, step in STEPS.items():
            if name not in skip:
                findings.extend(step(ctx))
    return ctx.tarball, findings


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

    tarball, findings = run(src, main_tex, args.out, skip)
    if args.json:
        print(json.dumps({"tarball": str(tarball) if tarball else None,
                          "findings": [f.to_dict() for f in findings]}, indent=1))
    else:
        for f in findings:
            print(f)
        if tarball:
            print(f"tarball: {tarball}")
    return 1 if any(f.severity == "error" for f in findings) else 0


if __name__ == "__main__":
    sys.exit(main())
