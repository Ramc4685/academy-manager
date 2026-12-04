"""Keep exported workbooks from carrying live formulas built from user text."""

from __future__ import annotations

from typing import Any


def neutralise_formulas(workbook: Any) -> None:
    """Turn every formula cell in ``workbook`` into plain text.

    openpyxl stores any string starting with ``=`` as a formula, so a session
    title or name such as ``=HYPERLINK(...)`` would execute when the export is
    opened. These exports hold values only, never formulas of our own, so every
    formula cell is rewritten as quoted text.
    """
    for sheet in workbook.worksheets:
        for row in sheet.iter_rows():
            for cell in row:
                if cell.data_type == "f" and isinstance(cell.value, str):
                    cell.value = "'" + cell.value
                    cell.data_type = "s"
