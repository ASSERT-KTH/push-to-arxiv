"""The finding record every pipeline step reports."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Literal

Severity = Literal["error", "warning"]


@dataclass(frozen=True)
class Finding:
    """One problem found in the paper, located in the author's source tree."""

    step: str
    rule: str
    message: str
    file: str = ""
    line: int = 0
    severity: Severity = "error"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def __str__(self) -> str:
        loc = self.file + (f":{self.line}" if self.line else "")
        prefix = f"{loc}: " if loc else ""
        return f"{prefix}{self.severity}: {self.step}/{self.rule}: {self.message}"
