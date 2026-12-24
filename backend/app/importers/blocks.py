"""Intermediate document representation shared by the layout-based importers.

PDF, DOCX, Markdown and conventional HTML are each converted into an ordered
stream of `Block`s. The common `segmenter` then turns that stream into
sections, questions, options and answer keys. This keeps format-specific code
small and lets every format benefit from the same question-structure logic.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Optional

from ..schema import Asset

BlockKind = Literal["heading", "para", "list_item", "table", "image", "code", "rule"]


@dataclass
class Block:
    kind: BlockKind
    text: str = ""  # sanitized rich text (HTML subset)
    plain: str = ""  # plain text used for pattern matching
    page: Optional[int] = None
    locator: str = ""
    level: int = 0  # heading level / list nesting level
    ordered: bool = False  # list item: numbered?
    list_label: str = ""  # explicit number/letter for auto-numbered list items ("3", "b")
    checked: Optional[bool] = None  # markdown task list item "- [x]"
    rows: list[list[str]] = field(default_factory=list)  # table cells (rich text)
    rows_plain: list[list[str]] = field(default_factory=list)
    asset: Optional[Asset] = None
    emphasis: bool = False  # whole block is highlighted/bold (possible answer marker)
    ocr_confidence: Optional[float] = None
    style: str = ""  # PDF layout role: "qnum" (question-number cell), "group_instruction" (row spanning a question grid)
    marks: Optional[float] = None  # marks printed in a question grid's marks column (PDF)

    def __post_init__(self) -> None:
        if not self.plain and self.text:
            from ..richtext import to_plain
            self.plain = to_plain(self.text)
