"""Link check: every URL in the paper resolves, and code links are archived."""

from __future__ import annotations

import re
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import pdfplumber

from ._context import Context, strip_comment
from ._finding import Finding, Severity

STEP = "links"
TIMEOUT = 20
USER_AGENT = "Mozilla/5.0 (compatible; push-to-arxiv link checker)"
_TEX_URL = re.compile(r"\\(?:url|href)\s*\{([^}]+)\}")
_BIB_URL = re.compile(r"^\s*(url|doi)\s*=\s*[{\"]\s*([^}\"]+?)\s*[}\"]", re.IGNORECASE | re.MULTILINE)
CODE_HOSTS = re.compile(r"https?://(?:www\.)?(?:github\.com|gitlab\.com|bitbucket\.org|"
                        r"codeberg\.org|huggingface\.co)/[^\s}]+", re.IGNORECASE)
ARCHIVES = re.compile(r"zenodo\.org|10\.5281/zenodo|softwareheritage\.org|figshare\.com|"
                      r"osf\.io|datadryad\.org|10\.6084/m9\.figshare", re.IGNORECASE)


def _clean(url: str) -> str:
    return url.strip().rstrip(".,;)").replace("\\_", "_").replace("\\%", "%").replace("\\#", "#")


def collect_urls(ctx: Context) -> dict[str, tuple[str, int]]:
    """URL -> (file, line) of its first occurrence, from .tex, .bib and the PDF's links."""
    urls: dict[str, tuple[str, int]] = {}
    for rel, n, line in ctx.source_lines():
        for m in _TEX_URL.finditer(line):
            urls.setdefault(_clean(m.group(1)), (rel, n))
    for bib in sorted(ctx.src.rglob("*.bib")):
        text = bib.read_text(errors="replace")
        for m in _TEX_URL.finditer(text):  # howpublished = {\url{...}}
            urls.setdefault(_clean(m.group(1)), (str(bib.relative_to(ctx.src)),
                                                 text.count("\n", 0, m.start()) + 1))
        for m in _BIB_URL.finditer(text):
            value = _clean(m.group(2))
            if m.group(1).lower() == "doi" and not value.startswith("http"):
                value = "https://doi.org/" + value
            bib_line = text.count("\n", 0, m.start()) + 1
            urls.setdefault(value, (str(bib.relative_to(ctx.src)), bib_line))
    if ctx.pdf is not None:
        with pdfplumber.open(ctx.pdf) as pdf:
            for page in pdf.pages:
                for link in page.hyperlinks:
                    if uri := link.get("uri"):
                        urls.setdefault(_clean(str(uri)), ("", 0))
    return {u: loc for u, loc in urls.items() if u.startswith(("http://", "https://"))}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


_NO_REDIRECT = urllib.request.build_opener(_NoRedirect)
_DOI = re.compile(r"https?://(?:dx\.)?doi\.org/", re.IGNORECASE)


def check_url(url: str) -> tuple[str, str] | None:
    """None if the URL resolves, else (rule, message). HEAD first, then GET.

    A DOI only needs doi.org to redirect: publishers (ACM, IEEE, Elsevier) often
    answer 403 to scripts, which says nothing about the DOI.
    """
    is_doi = bool(_DOI.match(url))
    last = ("", "")
    for method in ("HEAD", "GET"):
        req = urllib.request.Request(url, method=method, headers={"User-Agent": USER_AGENT})
        try:
            opener = _NO_REDIRECT.open if is_doi else urllib.request.urlopen
            with opener(req, timeout=TIMEOUT):
                return None
        except urllib.error.HTTPError as e:
            if is_doi and 300 <= e.code < 400:
                return None
            last = ("dead-link" if e.code in (404, 410) else "unreachable", f"HTTP {e.code}")
        except TimeoutError:
            last = ("unreachable", "timed out")
        except (urllib.error.URLError, OSError, ValueError) as e:
            reason = getattr(e, "reason", e)
            rule = "unreachable" if isinstance(reason, TimeoutError) else "dead-link"
            last = (rule, str(reason))
    return last


def step_links(ctx: Context) -> list[Finding]:
    urls = collect_urls(ctx)
    findings = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(check_url, urls))
    for (url, (file, line)), result in zip(urls.items(), results, strict=True):
        if result:
            rule, message = result
            # A 403 or 5xx is often a bot wall, not a dead page.
            severity: Severity = "error" if rule == "dead-link" else "warning"
            findings.append(Finding(STEP, rule, f"{url}: {message}", file, line, severity))
    code = [u for u in urls if CODE_HOSTS.match(u)]
    if code and not any(ARCHIVES.search(u) for u in urls):
        file, line = urls[code[0]]
        findings.append(Finding(
            STEP, "no-archived-artifact",
            f"{code[0]} is a living repository; also cite an archived snapshot "
            "(Zenodo DOI, Software Heritage) so the paper's version stays retrievable",
            file, line, "warning"))
    return findings


def urls_in(text: str) -> list[str]:
    """Code-hosting URLs in a LaTeX fragment, comments removed."""
    plain = "\n".join(strip_comment(line) for line in text.splitlines())
    return [_clean(m.group()) for m in CODE_HOSTS.finditer(plain)]

