"""Tests of `push-to-arxiv save-draft` against a local fake of arXiv's submission pages."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from push_to_arxiv._save_draft import canonical, read_metadata
from push_to_arxiv.cli import main

from .fake_arxiv import State, serve

playwright = pytest.importorskip("playwright.sync_api")

METADATA = """\
# arXiv submission form fields for paper
Title: A Study
Authors: Fabian Meerkötter, Martin Monperrus
Comments: 3 pages
License: CC BY 4.0 (widest reuse)
Primary category: cs.SE
Cross-list categories: cs.AI
Journal-ref:
DOI:
Abstract (20/1920 characters):
We study something.
Over two lines.
"""


@pytest.fixture
def paper(tmp_path: Path) -> Path:
    tarball = tmp_path / "paper-arxiv.tar.gz"
    tarball.write_bytes(b"not really a tarball")
    (tmp_path / "paper-arxiv-metadata.txt").write_text(METADATA)
    return tarball


@pytest.fixture
def arxiv() -> Iterator[tuple[State, str]]:
    state = State()
    server, url = serve(state)
    yield state, url
    server.shutdown()


def _save_draft(capsys: pytest.CaptureFixture[str], tmp: Path, url: str, *args: str) -> tuple[int, dict]:
    code = main(["save-draft", *args, "--headless", "--json", "--base-url", url,
                 "--profile", str(tmp / "profile")])
    return code, json.loads(capsys.readouterr().out)


def test_read_metadata(paper: Path) -> None:
    meta = read_metadata(paper.with_name("paper-arxiv-metadata.txt"))
    assert meta.fields == {"title": "A Study", "authors": "Fabian Meerkötter, Martin Monperrus",
                           "comments": "3 pages",
                           "abstract": "We study something.\nOver two lines."}
    assert (meta.category, meta.cross_lists) == ("cs.SE", ["cs.AI"])


def test_new_draft_stops_on_preview(paper: Path, arxiv: tuple[State, str],
                                    capsys: pytest.CaptureFixture[str]) -> None:
    state, url = arxiv
    code, out = _save_draft(capsys, paper.parent, url, str(paper), "--accept-agreement")
    assert code == 0, out
    assert out["draft"] == "42" and out["preview"].endswith("/submit/42/preview")
    assert [f["rule"] for f in out["findings"]] == ["missing-files"]  # a warning
    assert state.start["userinfo"] == ["1"] and state.start["agree_terms_conditions"] == ["1"]
    assert state.start["is_author"] == ["1"]
    assert state.start["license"] == ["http://creativecommons.org/licenses/by/4.0/"]
    assert state.start["subject_class"] == ["cs.SE"]
    assert state.files == ["paper-arxiv.tar.gz"]
    assert state.deleted == []  # arXiv's deletion proposal declined
    assert state.metadata_saves == 3  # again after the accent conversion and the read-back
    assert state.metadata_done
    assert canonical(state.metadata["abstract"]) == "We study something. Over two lines."
    assert state.cross_lists == ["cs.AI"]
    assert not state.submitted


def test_reused_draft_replaces_files(paper: Path, arxiv: tuple[State, str],
                                     capsys: pytest.CaptureFixture[str]) -> None:
    state, url = arxiv
    state.files, state.started = ["old.tar.gz"], True
    code, out = _save_draft(capsys, paper.parent, url, str(paper), "--draft", "42", "--cross-list", "")
    assert code == 0, out
    assert state.start == {}  # the agreement page is not visited
    assert state.files == ["paper-arxiv.tar.gz"]
    assert state.cross_lists == [] and not state.submitted


def test_compile_failure_stops(paper: Path, arxiv: tuple[State, str],
                               capsys: pytest.CaptureFixture[str]) -> None:
    state, url = arxiv
    state.compile_ok = False
    code, out = _save_draft(capsys, paper.parent, url, str(paper), "--accept-agreement")
    assert code == 1
    assert out["preview"] is None and "compile" in out["findings"][-1]["message"]
    assert state.metadata == {}


def test_logged_out_headless_stops(paper: Path, arxiv: tuple[State, str],
                                   capsys: pytest.CaptureFixture[str]) -> None:
    state, url = arxiv
    state.logged_in = False
    code, out = _save_draft(capsys, paper.parent, url, str(paper), "--accept-agreement")
    assert code == 1 and "log in" in out["findings"][0]["message"]
    assert state.start == {}


def test_new_draft_needs_consent(paper: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as e:
        main(["save-draft", str(paper), "--base-url", "http://127.0.0.1:9"])
    assert e.value.code == 2
    assert "--accept-agreement" in capsys.readouterr().err


def test_guard_blocks_final_submit(arxiv: tuple[State, str]) -> None:
    from push_to_arxiv._save_draft import _guard_final_submit

    state, url = arxiv
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        state.started = state.metadata_done = True
        page.goto(f"{url}/submit/42/preview")
        page.select_option("select[name=archive]", "cs")
        page.select_option("select[name=subject_class]", "cs.AI")
        _guard_final_submit(page)
        page.click("input[value=Add]")  # a cross-list still goes through
        page.wait_for_load_state()
        page.click("input[value=Submit]")
        page.wait_for_timeout(500)
        browser.close()
    assert state.cross_lists == ["cs.AI"]
    assert not state.submitted


def test_canonical() -> None:
    assert canonical('Fabian Meerk\\"otter,\r\n  M') == canonical("Fabian Meerkötter, M")
    assert canonical("Meerk\\'{e}") == "Meerké"
    assert canonical("Meerkotter") != canonical("Meerkötter")


def test_corrupted_metadata_is_reported(paper: Path, arxiv: tuple[State, str],
                                        capsys: pytest.CaptureFixture[str]) -> None:
    state, url = arxiv
    state.corrupt = "abstract"
    code, out = _save_draft(capsys, paper.parent, url, str(paper), "--accept-agreement")
    assert code == 1
    assert [f["rule"] for f in out["findings"] if f["severity"] == "error"] == ["metadata-mismatch"]
    assert not state.submitted


def test_closed_window_is_a_finding(paper: Path, arxiv: tuple[State, str],
                                    capsys: pytest.CaptureFixture[str],
                                    monkeypatch: pytest.MonkeyPatch) -> None:
    """Closing the browser while it waits (for a login) ends with a finding, not a traceback."""
    import push_to_arxiv._save_draft as sub

    def closing_login(page: Any, *args: Any) -> None:
        page.context.close()
        page.wait_for_url(lambda u: "/login" not in u)

    monkeypatch.setattr(sub, "_login", closing_login)
    _, url = arxiv
    code, out = _save_draft(capsys, paper.parent, url, str(paper), "--accept-agreement")
    assert code == 1 and [f["rule"] for f in out["findings"]] == ["browser"]


def _replace(capsys: pytest.CaptureFixture[str], paper: Path, url: str, *args: str) -> tuple[int, dict]:
    archive = paper.with_name("new.zip")  # no metadata file beside it: arXiv's metadata stays
    archive.write_bytes(b"not really a zip")
    return _save_draft(capsys, paper.parent, url, str(archive), "--comments", "v3: adds a reference",
                       "--accept-agreement", *args)


def test_replace_keeps_metadata_and_appends_reason(paper: Path, arxiv: tuple[State, str],
                                                   capsys: pytest.CaptureFixture[str]) -> None:
    state, url = arxiv
    state.files = ["v2.tar.gz"]
    state.metadata = {"title": "Announced", "authors": "A. Author", "abstract": "Text.",
                      "comments": "10 pages"}
    code, out = _replace(capsys, paper, url, "--replace", "arXiv:2607.24888v2")
    assert code == 0, out
    assert state.replaced == "2607.24888" and out["draft"] == "42"
    assert state.files == ["new.zip"]  # the announced version's files are gone
    assert state.metadata["title"] == "Announced" and state.metadata["abstract"] == "Text."
    assert state.metadata["comments"] == "10 pages; v3: adds a reference"
    assert state.start["agree_terms_conditions"] == ["1"]
    assert "is_author" not in state.start and "subject_class" not in state.start
    assert state.start["license"] == ["http://arxiv.org/licenses/nonexclusive-distrib/1.0/"]
    assert state.cross_lists == [] and not state.submitted
    code, out = _replace(capsys, paper, url, "--replace", "2607.24888")
    assert code == 1 and "--draft 42" in out["findings"][0]["message"]  # no second draft
    code, out = _replace(capsys, paper, url, "--replace", "2607.24888", "--draft", "42")
    assert code == 0, out
    assert state.metadata["comments"] == "10 pages; v3: adds a reference"  # appended once


def test_replace_needs_ownership(paper: Path, arxiv: tuple[State, str],
                                 capsys: pytest.CaptureFixture[str]) -> None:
    state, url = arxiv
    code, out = _replace(capsys, paper, url, "--replace", "2607.2488")
    assert code == 1 and "need-paper-password" in out["findings"][0]["message"]
    assert state.replaced == "" and state.files == []


def test_replace_needs_a_reason_and_an_identifier(paper: Path,
                                                  capsys: pytest.CaptureFixture[str]) -> None:
    for args, message in [(["--replace", "2607.24888"], "--comments"),
                          (["--replace", "paper", "--comments", "x"], "not an arXiv identifier")]:
        with pytest.raises(SystemExit) as e:
            main(["save-draft", str(paper), *args])
        assert e.value.code == 2 and message in capsys.readouterr().err


def test_draft_resumes_from_its_first_page(paper: Path, arxiv: tuple[State, str],
                                           capsys: pytest.CaptureFixture[str]) -> None:
    state, url = arxiv
    state.replaced = "2607.24888"  # started, its first page not complete
    code, out = _replace(capsys, paper, url, "--replace", "2607.24888", "--draft", "42")
    assert code == 0, out
    assert state.started and state.files == ["new.zip"]


def test_not_reaching_preview_is_an_error(paper: Path, arxiv: tuple[State, str],
                                          capsys: pytest.CaptureFixture[str],
                                          monkeypatch: pytest.MonkeyPatch) -> None:
    import push_to_arxiv._save_draft as sub

    state, url = arxiv

    def breaks(*args: Any) -> list[Any]:
        state.preview_broken = True
        return []

    monkeypatch.setattr(sub, "_cross_lists", breaks)
    code, out = _save_draft(capsys, paper.parent, url, str(paper), "--accept-agreement")
    assert code == 1 and out["preview"] is None
    assert "Preview" in out["findings"][-1]["message"]


def test_unanswered_compilation_is_read_again(paper: Path, arxiv: tuple[State, str],
                                              capsys: pytest.CaptureFixture[str],
                                              monkeypatch: pytest.MonkeyPatch) -> None:
    import push_to_arxiv._save_draft as sub

    state, url = arxiv
    state.silent_compilations = 1
    monkeypatch.setattr(sub, "COMPILE_ANSWER", 1500)
    code, out = _save_draft(capsys, paper.parent, url, str(paper), "--accept-agreement")
    assert code == 0, out
    assert out["preview"].endswith("/submit/42/preview")
