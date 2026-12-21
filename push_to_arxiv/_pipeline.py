"""The ordered pipeline steps: each takes the `Context` and returns findings."""

from __future__ import annotations

from collections.abc import Callable

from ._anon import step_anonymization
from ._context import Context
from ._finding import Finding
from ._hidden import step_hidden
from ._html import step_html
from ._links import step_links
from ._metadata import step_metadata
from ._pdfq import step_pdf
from ._steps import (
    step_build,
    step_clean,
    step_hallucinations,
    step_llmism,
    step_package,
    step_verify,
)
from ._venue import step_venue

STEPS: dict[str, Callable[[Context], list[Finding]]] = {
    "build": step_build,
    "clean": step_clean,
    "verify": step_verify,
    "package": step_package,
    "hidden": step_hidden,
    "anonymization": step_anonymization,
    "venue": step_venue,
    "pdf": step_pdf,
    "metadata": step_metadata,
    "html": step_html,
    "links": step_links,
    "hallucinations": step_hallucinations,
    "llmism": step_llmism,
}
