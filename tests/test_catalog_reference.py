"""Bases de referência em planilha: categorias, sintomas e locais (catalogo.xlsx/.csv) e LPU."""

from pathlib import Path

import pytest

from atest.catalog_reference import CatalogReferenceError, export_rows, load_catalog, write_rows
from atest.config import load_settings
from atest.domain import Catalog, CatalogEntry
from atest.reference_sheet import read_sheet, sheets, write_sheet
from atest.repository import References

TOML = Catalog(
    categories=[
        CatalogEntry(value="plumbing", label="Hidráulica", workstreams=["SETA"]),
        CatalogEntry(value="alarm", label="Alarme", workstreams=["SISR"]),
        CatalogEntry(value="painting", label="Pintura", workstreams=["SETA"], enabled=False),
    ],
    symptoms=[
        CatalogEntry(value="leak", label="Vazamento", categories=["plumbing", "painting"]),
        CatalogEntry(value="vandalismo", label="Vandalismo"),
    ],
    locations=[CatalogEntry(value="area_externa", label="Área externa")],
)


def _write(tmp_path: Path, text: str) -> Path:
    p = tmp_path / "catalogo.csv"
    p.write_text(text, encoding="utf-8")
    return p


def test_codes_from_toml_new_names_and_retired(tmp_path):
    p = _write(
        tmp_path,
        "esteira;categoria;sintoma;local\n"
        "SETA;Hidraulica;Vazamento;Área externa\n"
        "SETA;Hidráulica;Vandalismo;Área externa\n"
        "SISR;Alarme;Vandalismo;Área externa\n"
        "SISR;Alarme;Sirene muda;Saguão\n",
    )
    cat = load_catalog(p, TOML)
    assert cat.codes("categories", enabled_only=True) == ["plumbing", "alarm"]
    assert "painting" in cat.codes("categories") and "painting" not in cat.codes("categories", True)
    sym = {e.value: e for e in cat.symptoms}
    assert sym["leak"].categories == ["plumbing", "painting"]  # categoria antiga mantida
    assert sym["vandalismo"].categories == []  # em todas as categorias = todas
    assert sym["sirene_muda"].categories == ["alarm"]
    loc = {e.value: e for e in cat.locations}
    assert loc["area_externa"].workstreams == []  # nas duas esteiras
    assert loc["saguao"].workstreams == ["SISR"]


def test_round_trip_of_current_catalog(tmp_path):
    cfg = load_settings()
    p = tmp_path / "catalogo.xlsx"
    write_rows(p, export_rows(cfg.catalog))
    again = load_catalog(p, cfg.catalog)
    for kind in ("categories", "symptoms", "locations"):
        assert again.codes(kind, True) == cfg.catalog.codes(kind, True)


@pytest.mark.parametrize(
    "text",
    ["categoria;sintoma;local\nA;B;C\n", "esteira;categoria;sintoma;local\nXYZ;A;B;C\n", "esteira;categoria;sintoma;local\nSETA;A;;C\n"],
)
def test_bad_file(tmp_path, text):
    with pytest.raises(CatalogReferenceError):
        load_catalog(_write(tmp_path, text), TOML)


def test_csv_and_xlsx_read_the_same(tmp_path):
    header = ["esteira", "categoria", "sintoma", "local"]
    rows = [["SETA", "Hidráulica", "Vazamento", "Área externa"], ["SISR", "Alarme", "Vandalismo", "Saguão"]]
    write_sheet(tmp_path / "a.xlsx", header, rows, "catalogo")
    for name, sep in (("b.csv", ","), ("c.csv", ";")):
        lines = [sep.join(header)] + [sep.join(r) for r in rows]
        (tmp_path / name).write_text("\n".join(lines), encoding="utf-8")
    a, b, c = (load_catalog(tmp_path / n, TOML) for n in ("a.xlsx", "b.csv", "c.csv"))
    assert a == b == c


def test_lpu_reads_xlsx_and_csv_preferring_xlsx(cfg, tmp_path):
    lpu = tmp_path / "lpu"
    lpu.mkdir()
    header = ["code", "description", "unit", "reference_price"]
    write_sheet(lpu / "seta.xlsx", header, [["PIN-001", "Pintura", "m²", 35.5]], "SETA")
    (lpu / "seta.csv").write_text("code;description;unit;reference_price\nOLD;Velho;un;1.00\n", encoding="utf-8")
    (lpu / "sisr.csv").write_text("code;description;unit;reference_price\nCFT-001;Câmera;un;900.00\n", encoding="utf-8")
    assert {k: p.suffix for k, p in sheets(lpu).items()} == {"seta": ".xlsx", "sisr": ".csv"}
    ref = References(cfg.with_overrides(**{"paths.references": tmp_path}))
    assert list(ref.lpu["SETA"]) == ["PIN-001"] and ref.lpu["SETA"]["PIN-001"].reference_price == 35.5
    assert ref.lpu["SISR"]["CFT-001"].reference_price == 900.0
    assert read_sheet(lpu / "seta.xlsx")[0] == header
