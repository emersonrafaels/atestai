"""Base de categorias, sintomas e locais (data/references/catalog/catalogo.xlsx ou catalogo.csv).

A base é uma tabela plana, como sai do Salesforce: cada linha é uma combinação válida de
esteira, categoria, sintoma e local (uma coluna cada, com os nomes como aparecem na tela). Dela sai o que é
visível no Atest.AI: as categorias de cada esteira, os sintomas de cada categoria e os locais de cada esteira.

config/catalog.toml passa a ser só o dicionário de códigos: o código gravado no chamado é o do item de mesmo nome
no TOML (assim chamados, régua e checklists seguem valendo); um nome novo ganha um código gerado a partir dele.
Os itens do TOML que não estão na base ficam desativados (chamados antigos continuam mostrando o nome).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from pathlib import Path

from .domain import Catalog, CatalogEntry
from .reference_sheet import read_sheet, write_sheet

COLUMNS = ("esteira", "categoria", "sintoma", "local")
WORKSTREAMS = ("SETA", "SISR")


class CatalogReferenceError(ValueError):
    """Base de categorias, sintomas e locais fora do formato."""


def _key(text: str) -> str:
    """Nome normalizado para comparar (sem acento, minúsculo, espaços simples)."""
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return " ".join(text.lower().split())


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", _key(text)).strip("_")[:60] or "item"


def read_rows(path: Path) -> list[dict[str, str]]:
    """Linhas da base, com os nomes sem espaços nas pontas.

    Raises:
        CatalogReferenceError: cabeçalho diferente de esteira, categoria, sintoma, local; esteira desconhecida ou
            coluna vazia.
    """
    header, raw_rows = read_sheet(path)
    if tuple(_key(h) for h in header) != COLUMNS:
        raise CatalogReferenceError(
            f"{path.name}: cabeçalho deve ser {', '.join(COLUMNS)} (veio {', '.join(header)})"
        )
    rows = []
    for raw in raw_rows:
        n = raw.pop("_row")
        row = {_key(k): v for k, v in raw.items()}
        row["esteira"] = row["esteira"].upper()
        if row["esteira"] not in WORKSTREAMS:
            raise CatalogReferenceError(
                f"{path.name}, linha {n}: esteira '{row['esteira']}' (use {' ou '.join(WORKSTREAMS)})"
            )
        if empty := [c for c in COLUMNS if not row.get(c)]:
            raise CatalogReferenceError(f"{path.name}, linha {n}: {', '.join(empty)} vazio")
        rows.append(row)
    if not rows:
        raise CatalogReferenceError(f"{path.name}: sem linhas")
    return rows


class _Codes:
    """Dá o código de cada nome: o do TOML (preferindo itens ativos) ou um gerado, sem repetir."""

    def __init__(self, entries: Iterable[CatalogEntry]) -> None:
        entries = list(entries)
        self.by_label: dict[str, CatalogEntry] = {}
        for e in sorted(entries, key=lambda e: not e.enabled):  # ativos primeiro
            self.by_label.setdefault(_key(e.label), e)
        self.taken = {e.value for e in entries}
        self.given: dict[str, str] = {}

    def __call__(self, label: str) -> str:
        k = _key(label)
        if k in self.given:
            return self.given[k]
        if (known := self.by_label.get(k)) is not None:
            code = known.value
        else:
            base = code = _slug(label)
            n = 2
            while code in self.taken:
                code = f"{base[:57]}_{n}"
                n += 1
            self.taken.add(code)
        self.given[k] = code
        return code


def _workstreams(found: set[str]) -> list[str]:
    return [] if found >= set(WORKSTREAMS) else sorted(found)


def build_catalog(rows: list[dict[str, str]], codes_from: Catalog) -> Catalog:
    """Cadastro a partir das linhas da base, com os códigos (e os itens desativados) de `codes_from`."""
    kinds = {"categories": "categoria", "symptoms": "sintoma", "locations": "local"}
    code = {kind: _Codes(codes_from.entries(kind)) for kind in kinds}

    labels: dict[str, dict[str, str]] = {kind: {} for kind in kinds}  # código → nome (1ª grafia da base)
    streams: dict[str, dict[str, set[str]]] = {"categories": {}, "locations": {}}
    symptom_categories: dict[str, list[str]] = {}
    for row in rows:
        c = {kind: code[kind](row[col]) for kind, col in kinds.items()}
        for kind, col in kinds.items():
            labels[kind].setdefault(c[kind], row[col])
        for kind in streams:
            streams[kind].setdefault(c[kind], set()).add(row["esteira"])
        cats = symptom_categories.setdefault(c["symptoms"], [])
        if c["categories"] not in cats:
            cats.append(c["categories"])

    all_categories = set(labels["categories"])
    old = {kind: {e.value: e for e in codes_from.entries(kind)} for kind in kinds}

    def symptom_cats(value: str) -> list[str]:
        cats = symptom_categories[value]
        if set(cats) >= all_categories:
            return []
        # mantém as categorias antigas (desativadas) do TOML: os chamados de exemplo seguem coerentes
        legacy = [x for x in getattr(old["symptoms"].get(value), "categories", []) if x not in all_categories]
        return cats + legacy

    def entries(kind: str) -> list[CatalogEntry]:
        active = [
            CatalogEntry(
                value=value,
                label=label,
                workstreams=_workstreams(streams[kind][value]) if kind in streams else [],
                categories=symptom_cats(value) if kind == "symptoms" else [],
            )
            for value, label in labels[kind].items()
        ]
        retired = [
            e.model_copy(update={"enabled": False})
            for value, e in old[kind].items()
            if value not in labels[kind]
        ]
        return active + retired

    return Catalog(**{kind: entries(kind) for kind in kinds})


def load_catalog(path: Path, codes_from: Catalog) -> Catalog:
    """Cadastro da base em `path` (ver `build_catalog`)."""
    return build_catalog(read_rows(path), codes_from)


def export_rows(catalog: Catalog) -> list[tuple[str, str, str, str]]:
    """Combinações esteira;categoria;sintoma;local dos itens ativos do cadastro (para gerar a base)."""
    symptoms = [e for e in catalog.symptoms if e.enabled]
    locations = [e for e in catalog.locations if e.enabled]
    rows = []
    for ws in WORKSTREAMS:
        locs = [loc for loc in locations if not loc.workstreams or ws in loc.workstreams]
        for cat in catalog.categories:
            if not cat.enabled or (cat.workstreams and ws not in cat.workstreams):
                continue
            for sym in symptoms:
                if sym.categories and cat.value not in sym.categories:
                    continue
                rows.extend((ws, cat.label, sym.label, loc.label) for loc in locs)
    return rows


def write_rows(path: Path, rows: Iterable[tuple[str, str, str, str]]) -> None:
    write_sheet(path, COLUMNS, rows, "catalogo")
