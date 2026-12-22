"""`push-to-arxiv save-draft`: save an arXiv draft in a browser, stopping on the Preview page.

Drives arxiv.org/submit with Playwright in a browser profile of its own, where the user logs
in once (the command never types a password). It starts a new draft (or reuses one with
--draft, or replaces an announced paper with --replace), uploads the archive, keeps every file arXiv's scan proposes to delete (`check`
shipped only what LaTeX read), requires arXiv's compilation to succeed, fills the metadata
from the `<paper>-arxiv-metadata.txt` that `check` writes, adds the cross-lists, and stops on
the Preview page. It never clicks arXiv's final Submit: that is the author's, after reading
the preview PDF.

A replacement starts from the Replace icon of the paper on arxiv.org/user, which arXiv shows
only to the paper's owners. arXiv's own metadata stays, except the fields given and the
comments, where the reason of the replacement is appended.

On a new draft, arXiv's first page asks the submitter to certify their contact details,
accept the Submittal Agreement on behalf of all authors and state that they are an author;
the command does it only with --accept-agreement, the submitter's explicit consent.
"""

from __future__ import annotations

import re
import sys
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ._finding import Finding

STEP = "save-draft"
ARXIV = "https://arxiv.org"
PROFILE = Path.home() / ".local" / "state" / "push-to-arxiv" / "browser"
# arXiv scans and compiles while the click waits for its response: "up to 6 minutes", it says.
SLOW = 370_000
# Sometimes it never answers the request that compiles, although the compilation ends.
COMPILE_ANSWER = 120_000
LICENSES = {
    "cc-by": "creativecommons.org/licenses/by/4.0",
    "cc-by-sa": "creativecommons.org/licenses/by-sa/4.0",
    "cc-by-nc-sa": "creativecommons.org/licenses/by-nc-sa/4.0",
    "cc-by-nc-nd": "creativecommons.org/licenses/by-nc-nd/4.0",
    "arxiv": "arxiv.org/licenses/nonexclusive-distrib",
    "cc0": "creativecommons.org/publicdomain/zero",
}
# Metadata file label -> arXiv form textarea name.
FIELDS = {"Title": "title", "Authors": "authors", "Comments": "comments",
          "Journal-ref": "journal_ref", "DOI": "doi", "Report number": "report_num",
          "ACM class": "acm_class", "MSC class": "msc_class"}


@dataclass
class Metadata:
    fields: dict[str, str]  # arXiv form textarea name -> value
    category: str = ""
    cross_lists: list[str] = field(default_factory=list)
    reason: str = ""  # of a replacement: appended to the comments arXiv has


def read_metadata(path: Path) -> Metadata:
    """Parse the `Label: value` lines and the trailing abstract of a metadata file."""
    text = path.read_text()
    m = re.search(r"^Abstract[^\n]*:\n", text, re.MULTILINE)
    head, abstract = (text[:m.start()], text[m.end():]) if m else (text, "")
    values: dict[str, str] = {}
    for line in head.splitlines():
        if line.startswith("#") or ":" not in line:
            continue
        label, value = line.split(":", 1)
        values[label.strip()] = value.strip()
    fields = {name: values[label] for label, name in FIELDS.items() if values.get(label)}
    fields["abstract"] = abstract.strip()
    cross = [c for c in re.split(r"[,\s]+", values.get("Cross-list categories", "")) if c]
    return Metadata(fields, values.get("Primary category", ""), cross)


@dataclass
class Result:
    draft: str = ""
    preview: str = ""
    findings: list[Finding] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"draft": self.draft or None, "preview": self.preview or None,
                "findings": [f.to_dict() for f in self.findings]}


class Stop(Exception):
    """A step failed; the draft stays as it is, for the user to look at."""


def _err(rule: str, message: str) -> Finding:
    return Finding(STEP, rule, message)


def save_draft(tarball: Path, meta: Metadata, *, draft: str | None, accept_agreement: bool,
           license_key: str | None, replace: str | None = None, base: str = ARXIV, profile: Path = PROFILE, headless: bool = False,
           login_timeout: float = 600) -> Result:
    result = Result(draft=draft or "")
    try:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import sync_playwright
    except ImportError:
        result.findings.append(_err("tool-missing", "playwright is not installed: "
                                    "pip install 'push-to-arxiv[browser]' && playwright install chromium"))
        return result
    with sync_playwright() as p:
        profile.mkdir(parents=True, exist_ok=True)
        ctx = p.chromium.launch_persistent_context(str(profile), headless=headless)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.on("dialog", lambda d: d.accept())  # "Delete all files?" on Add Files
        _guard_final_submit(page)
        try:
            _login(page, base, headless, login_timeout)
            if draft is None and replace:
                result.draft = _start_replacement(page, base, replace, meta, accept_agreement,
                                                  license_key)
            elif draft is None:
                result.draft = _start(page, base, meta, accept_agreement, license_key)
            else:
                _resume(page, base, result.draft, meta, accept_agreement, license_key)
            _upload(page, base, result.draft, tarball, fresh=draft is None and not replace)
            result.findings += _review(page)
            _process(page)
            _metadata(page, base, result.draft, meta)
            result.findings += _verify_metadata(page, base, result.draft, meta)
            result.findings += _cross_lists(page, base, result.draft, meta.cross_lists)
            result.preview = f"{base}/submit/{result.draft}/preview"
            page.goto(result.preview)
            if not page.url.endswith("/preview"):
                result.preview = ""
                raise Stop("arXiv does not show the Preview page: an earlier step is incomplete")
        except Stop as e:
            result.findings.append(_err("stopped", f"{e} (at {page.url})"))
        except PlaywrightError as e:  # window closed, timeout, page changed under us
            first = str(e).strip().splitlines()[0] if str(e).strip() else type(e).__name__
            result.findings.append(_err("browser", f"{first} (at {page.url})"))
        finally:
            try:
                ctx.close()
            except PlaywrightError:
                pass
    return result


def _guard_final_submit(page: Any) -> None:
    """Abort any request that would submit the draft: only the author submits."""
    def route(r: Any) -> None:
        req = r.request
        body = (req.post_data or "") if req.method == "POST" else ""
        if re.search(r"/submit/\d+/(submit|confirm)\b", req.url) or \
                (req.url.endswith("/preview") and "submit=Add" not in body and req.method == "POST"):
            r.abort()
        else:
            r.continue_()
    page.route("**/submit/**", route)


def _login(page: Any, base: str, headless: bool, timeout: float) -> None:
    page.goto(f"{base}/user/")
    if "/login" not in page.url:
        return
    if headless:
        raise Stop("not logged in to arXiv: run once without --headless and log in")
    print("push-to-arxiv: log in to arXiv in the browser window; waiting...", file=sys.stderr)
    page.wait_for_url(lambda u: "/login" not in u, timeout=timeout * 1000)


def _start(page: Any, base: str, meta: Metadata, accept: bool, license_key: str | None) -> str:
    page.goto(f"{base}/user/create?preflight=1")
    m = re.search(r"/submit/(\d+)/", page.url)
    if not m:
        raise Stop("arXiv did not open a new draft")
    _first_page(page, m[1], meta, accept, license_key)
    return m[1]


def _start_replacement(page: Any, base: str, paper: str, meta: Metadata, accept: bool,
                       license_key: str | None) -> str:
    """Follow the Replace link of `paper` on the user page. The category is the paper's."""
    page.goto(f"{base}/user/")
    row = page.locator("tr", has=page.get_by_text(re.compile(rf"(?<!\d){re.escape(paper)}(?!\d)")))
    for link in row.locator("a[href*='/resume']").all():  # arXiv keeps one draft per replacement
        if m := re.search(r"/submit/(\d+)/resume", link.get_attribute("href") or ""):
            raise Stop(f"a replacement of {paper} is already started: rerun with --draft {m[1]}")
    links = row.locator("a[href*='replace' i], a[title*='replace' i], a:has(img[alt*='replace' i])")
    hrefs = {link.evaluate("a => a.href") for link in links.all()}
    if len(hrefs) != 1:
        raise Stop(f"{len(hrefs)} Replace links for {paper} on your arXiv user page; a coauthor who "
                   "did not submit it first claims ownership with the paper password: "
                   "https://arxiv.org/auth/need-paper-password")
    page.goto(hrefs.pop())
    m = re.search(r"/submit/(\d+)(/|$)", page.url)
    if not m:
        raise Stop(f"arXiv did not open a replacement draft of {paper}")
    _first_page(page, m[1], meta, accept, license_key)
    return m[1]


def _resume(page: Any, base: str, draft: str, meta: Metadata, accept: bool,
            license_key: str | None) -> None:
    """arXiv sends a draft whose first page is not complete back to it."""
    page.goto(f"{base}/submit/{draft}/addfiles")
    if re.search(r"/start\b", page.url):
        _first_page(page, draft, meta, accept, license_key)


def _first_page(page: Any, draft: str, meta: Metadata, accept: bool,
                license_key: str | None) -> None:
    """Contact details, agreement, license and, on a new paper only, authorship and category."""
    if not accept:
        raise Stop(f"draft {draft} opened; its first page needs --accept-agreement")
    page.check("input[name=userinfo]")
    _agree(page)
    if page.locator("input[name=is_author]").count():
        page.check("input[name=is_author][value='1']")
    if license_key:
        lic = page.locator(f"input[name=license][value*='{LICENSES[license_key]}']")
        if lic.count() != 1:
            raise Stop(f"license {license_key} not offered")
        lic.check()
    elif not page.locator("input[name=license]:checked").count():
        raise Stop("arXiv preselects no license: pass --license")
    if page.locator("select[name=archive]").count():
        if not meta.category:
            raise Stop("arXiv asks for the primary category: pass --category")
        page.select_option("select[name=archive]", meta.category.partition(".")[0])
        page.wait_for_function(
            f"[...document.querySelectorAll('select[name=subject_class] option')]"
            f".some(o => o.value === '{meta.category}')")
        page.select_option("select[name=subject_class]", meta.category)
    page.locator("input[type=submit][value=Continue], button:has-text('Continue')").last.click()
    page.wait_for_url(re.compile(r"/addfiles"))


def _agree(page: Any) -> None:
    """Accept the Submittal Agreement as a reader does: ticking its box opens the text, whose
    Accept button works once the text is scrolled to its end and ticks the box."""
    box = page.locator("input[name=agree_terms_conditions]")
    if box.is_checked():  # a click on a ticked box submits arXiv's form
        return
    box.click()
    if not box.is_checked():
        page.locator("#modal-1-content").evaluate("e => e.scrollTo(0, e.scrollHeight)")
        page.locator("#accept-terms:enabled").click()
    if not box.is_checked():
        raise Stop("arXiv did not record the acceptance of its Submittal Agreement")


def _upload(page: Any, base: str, draft: str, tarball: Path, fresh: bool) -> None:
    page.goto(f"{base}/submit/{draft}/addfiles")
    # The page always holds a hidden confirmation dialog; its opener shows only with files.
    # A replacement starts without files: "Bring files forward" stays unused.
    delete_all = page.locator("#delete-all-files-button")
    if not fresh and delete_all.count():
        delete_all.click()
        with page.expect_navigation():
            page.locator("#confirm-delete-all-files-button").click()
        if delete_all.count():
            raise Stop("arXiv did not delete the draft's files")
    page.set_input_files("input[type=file][name=file]", str(tarball))
    page.locator("input[type=submit][value=Upload], button:has-text('Upload')").first.click()
    page.wait_for_load_state()
    if not page.locator("text=File(s) uploaded").count():
        raise Stop("arXiv did not confirm the upload")
    page.locator("button:has-text('Check Files'), input[value='Check Files']").first.click(
        timeout=SLOW)
    page.wait_for_url(re.compile(r"/reviewfiles"), timeout=SLOW)


def _review(page: Any) -> list[Finding]:
    from playwright.sync_api import TimeoutError as PlaywrightTimeout

    findings = []
    missing = page.locator("text=detected").filter(has_text="missing")
    if missing.count():
        findings.append(Finding(STEP, "missing-files", re.sub(r"\s+", " ", missing.first
                                .locator("xpath=..").inner_text()).strip(), severity="warning"))
    for box in page.locator("input[name=delete_files]:checked").all():
        box.uncheck()  # `check` shipped only the files LaTeX read: keep them all
    process = re.sub(r"/reviewfiles.*", "/process", page.url)
    try:
        page.locator("button:has-text('Accept and Continue')").first.click(timeout=COMPILE_ANSWER)
        page.wait_for_url(re.compile(r"/process"), timeout=COMPILE_ANSWER)
    except PlaywrightTimeout:
        page.goto(process, timeout=SLOW)
    return findings


def _process(page: Any) -> None:
    page.wait_for_selector("text=Compilation Summary", timeout=SLOW)
    if "[SUCCEEDED]" not in page.inner_text("body"):
        raise Stop("arXiv could not compile the source; read its log on the Process page")


def _metadata(page: Any, base: str, draft: str, meta: Metadata) -> None:
    page.goto(f"{base}/submit/{draft}/metadata")
    if meta.reason:
        old = meta.fields.get("comments") or page.input_value("textarea[name=comments]").strip()
        if meta.reason not in old:  # a rerun on the same draft appends once
            old = f"{old}; {meta.reason}" if old else meta.reason
        meta.fields["comments"] = old
    for name, value in meta.fields.items():
        page.fill(f"textarea[name={name}]", value)
    _save_metadata(page)


def _save_metadata(page: Any) -> None:
    # arXiv converts accents to TeX and shows the form again for a second save.
    for _ in range(2):
        page.locator("input[type=submit][value='Save and Continue']").first.click()
        page.wait_for_load_state()
        if "/preview" in page.url:
            return
    raise Stop("arXiv refused the metadata: " + _notice(page))


# arXiv stores accents in TeX: \"o for ö, \'e for é, ...
_TEX_ACCENT = re.compile(r"""\\([`'^"~=.uvHc])\{?([A-Za-z])\}?""")
_COMBINING = {"`": "\u0300", "'": "\u0301", "^": "\u0302", '"': "\u0308", "~": "\u0303",
              "=": "\u0304", ".": "\u0307", "u": "\u0306", "v": "\u030c", "H": "\u030b",
              "c": "\u0327"}


def canonical(text: str) -> str:
    """A field as arXiv may store it, reduced to what it means: TeX accents decoded,
    line endings and runs of whitespace (browsers send CRLF) collapsed."""
    text = _TEX_ACCENT.sub(lambda m: m[2] + _COMBINING[m[1]], text)
    return " ".join(unicodedata.normalize("NFC", text).split())


def _verify_metadata(page: Any, base: str, draft: str, meta: Metadata) -> list[Finding]:
    """Read the stored metadata back: every field must mean what the metadata file says."""
    page.goto(f"{base}/submit/{draft}/metadata")
    findings = []
    for name, value in meta.fields.items():
        stored = page.input_value(f"textarea[name={name}]")
        if canonical(stored) != canonical(value):
            findings.append(_err("metadata-mismatch",
                                 f"{name}: arXiv stored {stored[:80]!r}, expected {value[:80]!r}"))
    _save_metadata(page)  # opening the form un-completes its step: Preview would lead back to it
    return findings


def _cross_lists(page: Any, base: str, draft: str, cats: list[str]) -> list[Finding]:
    findings = []
    for cat in cats:
        page.goto(f"{base}/submit/{draft}/preview")
        form = page.locator("form:has(select[name=subject_class])")
        if not form.count():
            findings.append(_err("cross-list", f"no cross-list form on Preview: {cat} not added"))
            continue
        form.locator("select[name=archive]").select_option(cat.partition(".")[0])
        page.wait_for_function(
            f"[...document.querySelectorAll('select[name=subject_class] option')]"
            f".some(o => o.value === '{cat}')")
        form.locator("select[name=subject_class]").select_option(cat)
        form.locator("input[type=submit][value=Add]").click()
        page.wait_for_load_state()
    return findings


def _notice(page: Any) -> str:
    box = page.locator(".error, .alert, .warning, [role=alert]")
    return re.sub(r"\s+", " ", box.first.inner_text()).strip() if box.count() else "no message"
