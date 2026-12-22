"""Command-line entry points: `push-to-arxiv check PAPER_DIR` and `push-to-arxiv save-draft TARBALL`."""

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
from ._save_draft import ARXIV, LICENSES, PROFILE, Metadata, read_metadata, save_draft

EPILOG = """\
steps, in order:
  build           latexmk on a copy; LaTeX errors, undefined refs; produces the .bbl
  clean           arxiv_latex_cleaner: comments, \\todo, unused files
  verify          pdflatex on the cleaned tree, as arXiv does
  package         <paper>-arxiv.tar.gz, 50 MB limit, file names
  hidden          invisible Unicode, white/tiny text, prompts aimed at LLM reviewers
  anonymization   double-blind leftovers, PDF Title/Author metadata
  venue           the venue the paper is submitted to; non-A4/Letter pages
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


SAVE_DRAFT_EPILOG = """\
Logs in through a browser profile of its own (~/.local/state/push-to-arxiv/browser): the
first run opens a window where you log in; the command never types a password. It uploads
the tarball, keeps every file, requires arXiv's compilation to succeed, fills the metadata
and cross-lists, and stops on the Preview page. It never clicks Submit: open the preview PDF
and submit yourself.

--replace ID makes a new version of an announced paper you own on arXiv: its files are
replaced by the archive's, its metadata stays, and --comments, the reason, is appended to its
comments. With --metadata, the fields of that file replace arXiv's.

output: `draft: N`, `preview: URL` and one line per finding. --json prints
{"draft": N|null, "preview": URL|null, "findings": [...]}.
exit status: 0 stopped on Preview, 1 stopped earlier (see findings), 2 usage error.
"""


def _save_draft_command(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    if not args.tarball.is_file():
        parser.error(f"{args.tarball} is not a file")
    if args.replace:
        args.replace = re.sub(r"^(arxiv:|https?://arxiv\.org/abs/)|v\d+$", "", args.replace,
                              flags=re.IGNORECASE)
        if not re.fullmatch(r"\d{4}\.\d{4,5}|[a-z-]+(\.[A-Z]{2})?/\d{7}", args.replace):
            parser.error(f"--replace {args.replace}: not an arXiv identifier, e.g. 2607.24888")
        if not args.comments:
            parser.error("--replace needs --comments, the reason of the new version")
        if args.category or args.cross_list:
            parser.error("--replace keeps the paper's categories: no --category, --cross-list")
    meta_path = args.metadata or args.tarball.with_name(
        re.sub(r"\.(tar\.gz|tgz|zip)$", "", args.tarball.name) + "-metadata.txt")
    if args.replace and not args.metadata:
        meta = Metadata({})
    elif not meta_path.is_file():
        parser.error(f"no metadata file {meta_path}; pass --metadata")
    else:
        meta = read_metadata(meta_path)
    if args.replace:
        meta.cross_lists = []
    meta.reason = args.comments or ""
    if args.category:
        meta.category = args.category
    if args.cross_list is not None:
        meta.cross_lists = [c for c in args.cross_list.split(",") if c]
    missing = [f for f in ("title", "authors", "abstract") if not meta.fields.get(f)]
    if missing and not args.replace:
        parser.error(f"{meta_path} has no {', '.join(missing)}")
    if args.draft is None:
        if not args.replace and not re.fullmatch(r"[a-z-]+(\.[A-Za-z-]+)?", meta.category or ""):
            parser.error("a new draft needs a primary category: --category, e.g. cs.SE")
        if not args.accept_agreement:
            parser.error("a new draft needs --accept-agreement: you certify your contact "
                         "details, accept arXiv's Submittal Agreement for all authors and "
                         "state you are an author")
    result = save_draft(args.tarball, meta, draft=args.draft, accept_agreement=args.accept_agreement,
                    license_key=args.license or (None if args.replace else "cc-by"), replace=args.replace, base=args.base_url.rstrip("/"),
                    profile=args.profile, headless=args.headless)
    if args.json:
        print(json.dumps(result.to_dict(), indent=1))
    else:
        if result.draft:
            print(f"draft: {result.draft}")
        if result.preview:
            print(f"preview: {result.preview}")
        for f in result.findings:
            print(f)
    return 1 if any(f.severity == "error" for f in result.findings) else 0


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
    sub_p = sub.add_parser("save-draft", help="save an arXiv draft (files, metadata), stopping on Preview",
                           epilog=SAVE_DRAFT_EPILOG,
                           formatter_class=argparse.RawDescriptionHelpFormatter)
    sub_p.add_argument("tarball", type=Path, help="the <paper>-arxiv.tar.gz that check wrote, or a .zip")
    sub_p.add_argument("--metadata", type=Path,
                       help="form fields (default: the <paper>-arxiv-metadata.txt beside the tarball)")
    sub_p.add_argument("--category", help="primary category, e.g. cs.SE "
                       "(default: the metadata file's `Primary category`)")
    sub_p.add_argument("--cross-list", default=None,
                       help="comma-separated cross-list categories (default: the metadata file's)")
    sub_p.add_argument("--license", choices=sorted(LICENSES),
                       help="default: cc-by; with --replace, the license arXiv preselects")
    sub_p.add_argument("--draft", help="reuse this draft (its number in /submit/<n>/): replace "
                       "its files and metadata")
    sub_p.add_argument("--replace", metavar="ID",
                       help="make a new version of this announced paper, e.g. 2607.24888")
    sub_p.add_argument("--comments", help="text appended to the arXiv comments; with --replace, "
                       "the reason of the new version (required)")
    sub_p.add_argument("--accept-agreement", action="store_true",
                       help="on a new draft, certify your contact details, accept arXiv's "
                       "Submittal Agreement for all authors and state you are an author")
    sub_p.add_argument("--headless", action="store_true",
                       help="no browser window (needs a profile already logged in)")
    sub_p.add_argument("--profile", type=Path, default=PROFILE, help=argparse.SUPPRESS)
    sub_p.add_argument("--base-url", default=ARXIV, help=argparse.SUPPRESS)
    sub_p.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(argv)
    if args.command == "save-draft":
        return _save_draft_command(parser, args)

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
