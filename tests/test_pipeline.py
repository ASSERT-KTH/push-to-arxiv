"""End-to-end and unit tests for the push-to-arxiv pipeline."""

from __future__ import annotations

import json
import shutil
import tarfile
from pathlib import Path

import pytest

from push_to_arxiv._finding import Finding
from push_to_arxiv._pipeline import STEPS
from push_to_arxiv._steps import _log_findings, bib_files
from push_to_arxiv.cli import find_main, main

FIXTURE = Path(__file__).parent / "fixtures" / "paper"
needs_tex = pytest.mark.skipif(not shutil.which("latexmk"), reason="no TeX installation")


def _run_json(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, dict]:
    code = main(["check", *args, "--json"])
    return code, json.loads(capsys.readouterr().out)


@needs_tex
def test_fixture_paper_end_to_end(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, out = _run_json(capsys, str(FIXTURE), "--out", str(tmp_path), "--skip", "hallucinations,links,html")
    rules = {(f["step"], f["rule"]) for f in out["findings"]}
    assert code == 1
    assert ("build", "undefined-reference") in rules
    assert not any(step == "verify" for step, _ in rules)  # cleaning broke nothing
    if shutil.which("llmism"):
        assert ("llmism", "leverage-verb") in rules
    with tarfile.open(out["tarball"]) as tar:
        names = set(tar.getnames())
        main_tex = tar.extractfile("main.tex").read().decode()  # type: ignore[union-attr]
    assert names == {"main.tex", "body.tex", "main.bbl", "localplain.bst"}  # unused.tex, ref.bib, NOTES.md dropped
    assert "SECRET" not in main_tex
    assert "\\todo" not in main_tex


@needs_tex
@pytest.mark.skipif(not shutil.which("check-hallucinations"), reason="no check-hallucinations")
def test_fake_reference_is_reported(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _, out = _run_json(capsys, str(FIXTURE), "--out", str(tmp_path),
                       "--skip", ",".join(s for s in STEPS if s != "hallucinations"))
    keys = [f["message"].split(":")[0] for f in out["findings"] if f["step"] == "hallucinations"]
    assert keys == ["fake"]


def test_source_tree_untouched(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    src = tmp_path / "paper"
    shutil.copytree(FIXTURE, src)
    before = sorted(p.name for p in src.iterdir())
    main(["check", str(src), "--out", str(tmp_path), "--skip", "hallucinations,llmism,links"])
    assert sorted(p.name for p in src.iterdir()) == before


def test_find_main(tmp_path: Path) -> None:
    assert find_main(FIXTURE) == "main.tex"
    (tmp_path / "a.tex").write_text("\\documentclass{article}")
    (tmp_path / "b.tex").write_text("\\documentclass{article}")
    assert find_main(tmp_path) is None  # ambiguous


def test_unknown_step_is_usage_error() -> None:
    with pytest.raises(SystemExit) as exc:
        main(["check", str(FIXTURE), "--skip", "nope"])
    assert exc.value.code == 2


def test_log_parsing(tmp_path: Path) -> None:
    log = tmp_path / "main.log"
    log.write_text(
        "! Undefined control sequence.\n"
        "LaTeX Warning: Citation `foo' on page 1 undefined on input line 12.\n"
        "LaTeX Warning: Citation `foo' on page 2 undefined on input line 30.\n"
        "LaTeX Warning: Reference `sec:x' on page 1 undefined on input line 4.\n"
    )
    assert _log_findings("build", log, "main.tex") == [
        Finding("build", "latex-error", "Undefined control sequence.", "main.tex"),
        Finding("build", "undefined-citation", "Citation `foo` is undefined", "main.tex", 12),
        Finding("build", "undefined-reference", "Reference `sec:x` is undefined", "main.tex", 4),
    ]
    assert _log_findings("build", tmp_path / "none.log", "main.tex")[0].rule == "no-log"


def test_bib_files(tmp_path: Path) -> None:
    (tmp_path / "main.tex").write_text("\\bibliography{a, sub/b}")
    (tmp_path / "a.bib").write_text("")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "b.bib").write_text("")
    (tmp_path / "stale.bib").write_text("")
    assert bib_files(tmp_path) == [tmp_path / "a.bib", tmp_path / "sub" / "b.bib"]


def test_finding_str() -> None:
    f = Finding("llmism", "robust", "Overused word", "main.tex", 3, "warning")
    assert str(f) == "main.tex:3: warning: llmism/robust: Overused word"
    assert str(Finding("package", "too-large", "60 MB")) == "error: package/too-large: 60 MB"
