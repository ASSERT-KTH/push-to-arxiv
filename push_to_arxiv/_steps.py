"""Pipeline steps: build, clean, verify, package, hallucinations, llmism.

Each step takes the shared `Context` and returns a list of findings. Steps never
modify the author's source tree: they work on copies under `ctx.work`.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tarfile
from dataclasses import dataclass, field
from pathlib import Path

from ._finding import Finding

ARXIV_MAX_BYTES = 50 * 1024 * 1024  # arXiv's per-submission size limit
IGNORED_DIRS = {".git", ".svn", ".hg", "__pycache__", ".venv", "node_modules"}
# \todo (todonotes) and \pdfcomment are the usual leftovers of a draft.
COMMANDS_TO_DELETE = ["todo", "pdfcomment"]

_UNDEFINED = re.compile(
    r"LaTeX Warning: (Reference|Citation) [`']([^']*)' on page \S+ undefined"
    r"(?: on input line (\d+))?"
)
_TEX_ERROR = re.compile(r"^! (.*)$", re.MULTILINE)
_BIB_COMMAND = re.compile(r"\\(?:bibliography|addbibresource)\{([^}]*)\}")


@dataclass
class Context:
    """State shared by the steps of one pipeline run."""

    src: Path  # the author's source tree, read-only
    main: str  # main .tex file, relative to src
    work: Path  # scratch directory owned by the run
    out: Path  # where the tarball goes
    tarball: Path | None = None
    tex_files: list[str] = field(default_factory=list)  # kept by the cleaner

    @property
    def build_dir(self) -> Path:
        return self.work / "paper"

    @property
    def clean_dir(self) -> Path:
        # arxiv_latex_cleaner always writes next to its input, suffixed _arXiv
        return self.work / "paper_arXiv"

    @property
    def verify_dir(self) -> Path:
        return self.work / "verify"


def _run(cmd: list[str], cwd: Path, timeout: int = 600) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False
    )


def _missing_tool(step: str, tool: str) -> list[Finding]:
    return [Finding(step, "tool-missing", f"`{tool}` is not on PATH")]


def _log_findings(step: str, log: Path, main: str) -> list[Finding]:
    """Errors and undefined references/citations from a LaTeX log."""
    if not log.exists():
        return [Finding(step, "no-log", f"{log.name} was not produced", main)]
    text = log.read_text(errors="replace")
    findings = [
        Finding(step, "latex-error", m.group(1).strip(), main)
        for m in _TEX_ERROR.finditer(text)
    ]
    seen: set[tuple[str, str]] = set()
    for m in _UNDEFINED.finditer(text):
        kind, key, line = m.group(1), m.group(2), m.group(3)
        if (kind, key) in seen:
            continue
        seen.add((kind, key))
        findings.append(
            Finding(step, f"undefined-{kind.lower()}", f"{kind} `{key}` is undefined",
                    main, int(line) if line else 0)
        )
    return findings


def step_build(ctx: Context) -> list[Finding]:
    """Copy the source and compile it with latexmk, producing the .bbl arXiv needs."""
    shutil.copytree(ctx.src, ctx.build_dir, ignore=shutil.ignore_patterns(*IGNORED_DIRS))
    if not shutil.which("latexmk"):
        return _missing_tool("build", "latexmk")
    proc = _run(["latexmk", "-pdf", "-recorder", "-interaction=nonstopmode", "-f", ctx.main],
                ctx.build_dir)
    findings = _log_findings("build", ctx.build_dir / Path(ctx.main).with_suffix(".log"), ctx.main)
    if proc.returncode != 0 and not findings:
        tail = (proc.stdout + proc.stderr).strip().splitlines()[-1:] or ["no output"]
        findings.append(Finding("build", "latexmk-failed", tail[0], ctx.main))
    return findings


def _recorded_inputs(ctx: Context) -> set[str] | None:
    """Files under the build dir that LaTeX read (from the -recorder .fls), or None."""
    fls = ctx.build_dir / Path(ctx.main).with_suffix(".fls")
    if not fls.exists():
        return None
    root = ctx.build_dir.resolve()
    used = set()
    for line in fls.read_text(errors="replace").splitlines():
        if line.startswith("INPUT "):
            p = (root / line[6:].strip()).resolve()
            if p.is_relative_to(root):
                used.add(str(p.relative_to(root)))
    return used


def step_clean(ctx: Context) -> list[Finding]:
    """Strip comments, \\todo and unused files with Google's arxiv_latex_cleaner."""
    if not ctx.build_dir.exists():
        return [Finding("clean", "no-build", "the build step did not run")]
    exe = shutil.which("arxiv_latex_cleaner")
    if not exe:
        return _missing_tool("clean", "arxiv_latex_cleaner")
    proc = _run([exe, str(ctx.build_dir), "--commands_to_delete", *COMMANDS_TO_DELETE], ctx.work)
    if proc.returncode != 0 or not ctx.clean_dir.exists():
        msg = (proc.stderr.strip().splitlines() or ["no output"])[-1]
        return [Finding("clean", "cleaner-failed", msg)]
    # Build products the cleaner keeps but arXiv regenerates or rejects.
    for p in ctx.clean_dir.rglob("*"):
        if p.suffix in {".pdf", ".log", ".aux", ".fls", ".fdb_latexmk", ".blg", ".out"} \
                and p.stem == Path(ctx.main).stem:
            p.unlink()
    # The cleaner keeps every .tex; drop those the build never read.
    used = _recorded_inputs(ctx)
    for p in list(ctx.clean_dir.rglob("*.tex")):
        if used is not None and str(p.relative_to(ctx.clean_dir)) not in used:
            p.unlink()
    ctx.tex_files = sorted(str(p.relative_to(ctx.clean_dir)) for p in ctx.clean_dir.rglob("*.tex"))
    findings = []
    if _BIB_COMMAND.search((ctx.src / ctx.main).read_text(errors="replace")) and not any(
        ctx.clean_dir.rglob("*.bbl")
    ):
        findings.append(Finding("clean", "no-bbl",
                                "a bibliography is used but no .bbl is shipped", ctx.main))
    return findings


def step_verify(ctx: Context) -> list[Finding]:
    """Compile the cleaned tree the way arXiv does: pdflatex only, no bibtex."""
    if not ctx.clean_dir.exists():
        return [Finding("verify", "no-clean", "the clean step did not run")]
    if not shutil.which("pdflatex"):
        return _missing_tool("verify", "pdflatex")
    shutil.copytree(ctx.clean_dir, ctx.verify_dir)
    cmd = ["pdflatex", "-interaction=nonstopmode", ctx.main]
    for _ in range(2):
        _run(cmd, ctx.verify_dir)
    # Report only what cleaning broke: the build step already reported the rest,
    # with line numbers that point at the author's source rather than the copy.
    log = Path(ctx.main).with_suffix(".log")
    before = {(f.rule, f.message) for f in _log_findings("build", ctx.build_dir / log, ctx.main)}
    findings = [
        Finding(f.step, f.rule, f.message + " (after cleaning)", f.file)
        for f in _log_findings("verify", ctx.verify_dir / log, ctx.main)
        if (f.rule, f.message) not in before
    ]
    if not (ctx.verify_dir / Path(ctx.main).with_suffix(".pdf")).exists():
        findings.append(Finding("verify", "no-pdf", "the cleaned source produces no PDF", ctx.main))
    return findings


def step_package(ctx: Context) -> list[Finding]:
    """Write the cleaned tree as a .tar.gz ready for upload to arXiv."""
    if not ctx.clean_dir.exists():
        return [Finding("package", "no-clean", "the clean step did not run")]
    ctx.out.mkdir(parents=True, exist_ok=True)
    ctx.tarball = ctx.out / f"{ctx.src.resolve().name}-arxiv.tar.gz"
    with tarfile.open(ctx.tarball, "w:gz") as tar:
        for p in sorted(ctx.clean_dir.rglob("*")):
            tar.add(p, arcname=str(p.relative_to(ctx.clean_dir)), recursive=False)
    findings = []
    size = ctx.tarball.stat().st_size
    if size > ARXIV_MAX_BYTES:
        findings.append(Finding("package", "too-large",
                                f"{size / 2**20:.1f} MB exceeds arXiv's 50 MB limit"))
    for p in ctx.clean_dir.rglob("*"):
        if not re.fullmatch(r"[A-Za-z0-9_.+\-/]+", str(p.relative_to(ctx.clean_dir))):
            findings.append(Finding("package", "bad-filename",
                                    "arXiv accepts only [A-Za-z0-9_.+-] in file names",
                                    str(p.relative_to(ctx.clean_dir)), severity="warning"))
    return findings


def bib_files(src: Path) -> list[Path]:
    """The .bib files the paper declares, else every .bib in the tree."""
    found: list[Path] = []
    for tex in sorted(src.rglob("*.tex")):
        for m in _BIB_COMMAND.finditer(tex.read_text(errors="replace")):
            for name in m.group(1).split(","):
                p = src / name.strip()
                p = p if p.suffix == ".bib" else p.with_name(p.name + ".bib")
                if p.exists() and p not in found:
                    found.append(p)
    return found or sorted(src.rglob("*.bib"))


def step_hallucinations(ctx: Context) -> list[Finding]:
    """Check that every reference exists, with check-hallucinations."""
    exe = shutil.which("check-hallucinations")
    if not exe:
        return _missing_tool("hallucinations", "check-hallucinations")
    findings = []
    for bib in bib_files(ctx.src):
        proc = _run([exe, "--json", str(bib)], ctx.src, timeout=3600)
        if proc.returncode == 2:
            findings.append(Finding("hallucinations", "unreadable", proc.stderr.strip(),
                                    str(bib.relative_to(ctx.src))))
            continue
        for item in json.loads(proc.stdout or "[]"):
            findings.append(Finding(
                "hallucinations", item["rule"], f"{item['key']}: {item['message']}",
                str(bib.relative_to(ctx.src)), int(item.get("line") or 0),
                "warning" if item["rule"] == "unchecked" else "error",
            ))
    return findings


def step_llmism(ctx: Context) -> list[Finding]:
    """Flag LLM-sounding idioms in the .tex files that ship, at their source lines."""
    exe = shutil.which("llmism")
    if not exe:
        return _missing_tool("llmism", "llmism")
    texs = ctx.tex_files or [str(p.relative_to(ctx.src)) for p in sorted(ctx.src.rglob("*.tex"))]
    findings = []
    for rel in texs:
        if not (ctx.src / rel).exists():
            continue
        proc = _run([exe, "detect", "--json", rel], ctx.src)
        if proc.returncode == 2:
            findings.append(Finding("llmism", "llmism-failed", proc.stderr.strip(), rel))
            continue
        for item in json.loads(proc.stdout or "[]"):
            findings.append(Finding("llmism", item["rule"], item["message"], rel,
                                    int(item.get("line") or 0), "warning"))
    return findings


STEPS = {
    "build": step_build,
    "clean": step_clean,
    "verify": step_verify,
    "package": step_package,
    "hallucinations": step_hallucinations,
    "llmism": step_llmism,
}
