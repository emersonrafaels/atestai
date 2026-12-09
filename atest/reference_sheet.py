"""Planilhas das bases de referência em data/references (LPU, categorias/sintomas/locais).

Valem .xlsx (a primeira aba) e .csv (UTF-8, separador `;` ou `,`): a 1ª linha é o cabeçalho e cada linha seguinte,
um registro.
"""

from __future__ import annotations

import csv
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


SUFFIXES = (".xlsx", ".csv")  # na ordem de preferência quando os dois existem


def _csv_rows(path: Path) -> list[tuple[Any, ...]]:
    text = path.read_text(encoding="utf-8-sig")
    first = next(iter(text.splitlines()), "")
    delimiter = ";" if first.count(";") >= first.count(",") else ","
    return [tuple(r) for r in csv.reader(text.splitlines(), delimiter=delimiter)]


def _xlsx_rows(path: Path) -> list[tuple[Any, ...]]:
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        return list(wb.worksheets[0].iter_rows(values_only=True))
    finally:
        wb.close()


def read_sheet(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    """Cabeçalho e linhas da planilha (.xlsx ou .csv), com os valores como texto (sem espaços nas pontas).

    Linhas inteiramente vazias são ignoradas; cada linha leva `_row`, o número dela na planilha (para mensagens de erro).
    """
    rows = _csv_rows(path) if path.suffix.lower() == ".csv" else _xlsx_rows(path)
    header = [_text(h) for h in (rows[0] if rows else ())]
    while header and not header[-1]:
        header.pop()
    out = []
    for n, values in enumerate(rows[1:], start=2):
        row = {h: _text(v) for h, v in zip(header, values) if h}
        if any(row.values()):
            out.append({**row, "_row": str(n)})
    return header, out


def find_sheet(folder: Path, stem: str) -> Path | None:
    """A planilha `<stem>.xlsx` ou `<stem>.csv` da pasta (a .xlsx, se houver as duas)."""
    return next((p for s in SUFFIXES if (p := folder / f"{stem}{s}").is_file()), None)


def sheets(folder: Path) -> dict[str, Path]:
    """Planilhas da pasta por nome sem extensão (a .xlsx, se houver as duas); ignora o arquivo de trava do Excel."""
    out: dict[str, Path] = {}
    for suffix in reversed(SUFFIXES):  # a preferida sobrescreve
        for p in sorted(folder.glob(f"*{suffix}")):
            if not p.name.startswith("~$"):
                out[p.stem] = p
    return dict(sorted(out.items()))


def write_sheet(path: Path, header: Sequence[str], rows: Iterable[Sequence[Any]], title: str) -> None:
    """Grava a planilha com cabeçalho em negrito, congelado e com filtro."""
    wb = Workbook()
    ws = wb.active
    ws.title = title[:31]
    ws.append(list(header))
    for r in rows:
        ws.append(list(r))
    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.fill = PatternFill("solid", fgColor="E8EEF4")
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    for i, _ in enumerate(header, start=1):
        width = max((len(_text(c.value)) for c in ws[get_column_letter(i)]), default=10)
        ws.column_dimensions[get_column_letter(i)].width = min(max(width + 2, 10), 70)
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
