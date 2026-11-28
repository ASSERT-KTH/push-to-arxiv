"""State shared by the pipeline steps, and helpers they all use."""

from __future__ import annotations

import re
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from ._finding import Finding


@dataclass
class Context:
    """State shared by the steps of one pipeline run."""

    src: Path  # the author's source tree, read-only
    main: str  # main .tex file, relative to src
    work: Path  # scratch directory owned by the run
    out: Path  # where the tarball, HTML render and metadata go
    outputs: dict[str, Path] = field(default_factory=dict)  # tarball, html, metadata
    tex_files: list[str] = field(default_factory=list)  # kept by the cleaner

    @property
    def name(self) -> str:
        return self.src.resolve().name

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

    @property
    def pdf(self) -> Path | None:
        """The PDF arXiv will produce (from the cleaned tree), else the draft build's."""
        for d in (self.verify_dir, self.build_dir):
            p = d / Path(self.main).with_suffix(".pdf")
            if p.exists():
                return p
        return None

    def shipped_tex(self) -> list[str]:
        """The .tex files that go to arXiv, relative to src (all of them before cleaning)."""
        if self.tex_files:
            return [t for t in self.tex_files if (self.src / t).exists()]
        return [str(p.relative_to(self.src)) for p in sorted(self.src.rglob("*.tex"))]

    def source_lines(self) -> Iterator[tuple[str, int, str]]:
        """(file, line number, text) of every line of the shipped .tex, comments blanked."""
        for rel in self.shipped_tex():
            text = (self.src / rel).read_text(errors="replace")
            for n, line in enumerate(text.splitlines(), 1):
                yield rel, n, strip_comment(line)

    def source_line(self, rel: str, clean_line: int) -> int:
        """Map a line of the cleaned copy of `rel` to the author's source line.

        The cleaner deletes lines (comments, \\todo) but never reorders them, so
        cleaned lines are aligned in order with the source lines of equal text.
        """
        clean, src = self.clean_dir / rel, self.src / rel
        if not clean.exists() or not src.exists() or clean_line <= 0:
            return clean_line
        clean_lines = [strip_comment(s).strip()
                       for s in clean.read_text(errors="replace").splitlines()]
        src_lines = [strip_comment(s).strip()
                     for s in src.read_text(errors="replace").splitlines()]
        if clean_line > len(clean_lines):
            return clean_line
        j = 0  # next unmatched source line
        mapped = clean_line
        for k, text in enumerate(clean_lines[:clean_line], 1):
            hit = next((i for i in range(j, len(src_lines)) if src_lines[i] == text), None)
            if hit is None:
                continue  # a line the cleaner rewrote: keep the previous anchor
            j = hit + 1
            if k == clean_line:
                mapped = hit + 1
        return mapped


_COMMENT = re.compile(r"(?<!\\)%.*")


def strip_comment(line: str) -> str:
    return _COMMENT.sub("", line)


def run(cmd: list[str], cwd: Path, timeout: int = 600) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False,
        errors="replace",
    )


def missing_tool(step: str, tool: str) -> list[Finding]:
    return [Finding(step, "tool-missing", f"`{tool}` is not on PATH")]
