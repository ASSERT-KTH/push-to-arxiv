# push-to-arxiv

agentic infrastructure to check a paper before pushing to arxiv.

`push-to-arxiv check PAPER_DIR` builds the paper, strips it for arXiv, checks that
the stripped source still compiles, packages it, and checks the references and the
prose. The source tree is never modified; all work happens in a temporary copy.

## Install

```sh
uv venv && uv pip install -e '.[dev]'
```

Needs `latexmk` and `pdflatex` on PATH. The `hallucinations` and `llmism` steps call
the [check-hallucinations](https://github.com/ASSERT-KTH/check-hallucinations) and
[llmism](https://github.com/ASSERT-KTH/llmism) CLIs when they are on PATH, and report `tool-missing` otherwise.

## Usage

```sh
push-to-arxiv check paper/                       # findings, then the tarball path
push-to-arxiv check paper/ --json                # {"tarball": ..., "findings": [...]}
push-to-arxiv check paper/ --skip hallucinations # offline run
push-to-arxiv check paper/ --main paper.tex --out dist/
```

```
main.tex:10: error: build/undefined-reference: Reference `sec:missing` is undefined
ref.bib:8: error: hallucinations/not-found: fake: not found in SemanticScholar: ...
main.tex:9: warning: llmism/leverage-verb: Overused word: consider 'use'
tarball: ./paper-arxiv.tar.gz
```

Exit status: 0 no error finding, 1 error findings, 2 usage error.

## Steps

1. `build`: `latexmk -pdf -recorder` on a copy; reports LaTeX errors and undefined
   references and citations; produces the `.bbl` arXiv needs.
2. `clean`: Google's [arxiv_latex_cleaner](https://github.com/google-research/arxiv-latex-cleaner)
   removes comments, `\todo`, `\pdfcomment`, `.bib` files, agent files (`CLAUDE.md`, ...)
   and unused figures; `.tex` files the build never read are dropped too.
3. `verify`: two `pdflatex` runs on the cleaned tree, no bibtex, as arXiv does;
   reports only what cleaning broke.
4. `package`: `<paper>-arxiv.tar.gz`; checks arXiv's 50 MB limit and file names.
5. `hallucinations`: `check-hallucinations` on each `.bib` the paper declares.
6. `llmism`: `llmism detect` on each shipped `.tex`, at source line numbers.
