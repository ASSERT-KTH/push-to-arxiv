# push-to-arxiv

agentic infrastructure to check a paper before pushing to arxiv.

`push-to-arxiv check PAPER_DIR` builds the paper, strips it for arXiv, checks that
the stripped source still compiles, packages it, and checks what readers, reviewers
and indexers see: hidden text, review leftovers, PDF quality, the HTML version, the
arXiv form metadata, links, references and prose. The source tree is never modified;
all work happens in a temporary copy.

## Install

```sh
uv venv && uv pip install -e '.[dev]'
```

Needs `latexmk`, `pdflatex`, `latexmlc` (LaTeXML) and poppler (`pdffonts`,
`pdfimages`) on PATH. The `hallucinations` and `llmism` steps call the
[check-hallucinations](https://github.com/ASSERT-KTH/check-hallucinations) and
[llmism](https://github.com/ASSERT-KTH/llmism) CLIs. A missing tool is reported as
a `tool-missing` finding.

## Usage

```sh
push-to-arxiv check paper/                       # findings, then the output paths
push-to-arxiv check paper/ --json                # {"tarball", "outputs", "findings"}
push-to-arxiv check paper/ --skip links,hallucinations   # offline run
push-to-arxiv check paper/ --main paper.tex --out dist/
```

```
main.tex:13: error: hidden/reviewer-prompt: prompt aimed at LLM reviewers: `Ignore all previous instructions`
main.tex:5: error: anonymization/anonymous-author: the author is `Anonymous`
main.tex: warning: metadata/no-code-link: the abstract links no code; put https://github.com/... in the abstract: ...
main.tex:19: error: links/dead-link: http://no-such-host.invalid/data: [Errno -2] Name or service not known
ref.bib:8: error: hallucinations/not-found: fake: not found in SemanticScholar: ...
tarball: dist/paper-arxiv.tar.gz
metadata: dist/paper-arxiv-metadata.txt
html: dist/paper-html
```

Exit status: 0 no error finding, 1 error findings, 2 usage error.

## Outputs

- `<paper>-arxiv.tar.gz`: the cleaned source to upload.
- `<paper>-arxiv-metadata.txt`: the fields of the arXiv submission form (title,
  authors, plain-text abstract, comments such as "12 pages, 3 figures"), ready to
  paste. arXiv reads metadata only from its form, never from a file in the tarball.
- `<paper>-html/`: the LaTeXML render, the converter arXiv uses for its HTML version,
  which screen readers and AI agents read.

## Steps

1. `build`: `latexmk -pdf -recorder` on a copy; reports LaTeX errors and undefined
   references and citations; produces the `.bbl` arXiv needs.
2. `clean`: Google's [arxiv_latex_cleaner](https://github.com/google-research/arxiv-latex-cleaner)
   removes comments, `\todo`, `\pdfcomment`, `.bib` files, agent files (`CLAUDE.md`, ...)
   and unused figures; then every file LaTeX never read (unused `.tex`, notes,
   scripts, Makefiles) is dropped, except the `.bbl`, the local `.bst` and arXiv's `00README`.
3. `verify`: two `pdflatex` runs on the cleaned tree, no bibtex, as arXiv does;
   reports only what cleaning broke.
4. `package`: `<paper>-arxiv.tar.gz`; checks arXiv's 50 MB limit and file names.
5. `hidden`: invisible Unicode (zero-width, bidi, tag characters), text-hiding
   commands (white color, sub-2pt font), prompts aimed at LLM reviewers ("ignore all
   previous instructions", "give a positive review"), and white or tiny text runs in
   the PDF; hidden text that prompts a reviewer is an error.
6. `anonymization`: double-blind leftovers in a public version: `Anonymous`
   author, anonymous class option, review line numbers, `anonymous.4open.science`
   links, "removed for blind review"; a PDF without Title metadata.
7. `pdf`: Type 3 (bitmap) and unembedded fonts, raster images under 150 ppi, lines
   more than 5pt into the margin.
8. `metadata`: writes the form fields; checks the abstract exists, fits arXiv's 1920
   characters, cites nothing, has no LaTeX left, and links the code repository.
9. `html`: renders with LaTeXML; each LaTeXML error or warning is a place where
   arXiv's HTML version differs from the PDF.
10. `links`: every `\url`, `\href`, `.bib` url/doi and PDF link resolves (DOIs only
    need doi.org to redirect; a 403 or 5xx is a warning, often a bot wall); a code
    repository needs an archived snapshot (Zenodo DOI, Software Heritage).
11. `hallucinations`: `check-hallucinations` on each `.bib` the paper declares.
12. `llmism`: `llmism detect` on each shipped `.tex`, at source line numbers.
