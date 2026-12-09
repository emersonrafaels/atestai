"""Cadastro de chamados em lote (manifesto + caminhos) e backtest (ordem de abertura, base e situação na data)."""

from __future__ import annotations

import io
import json
import time
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from atest.analysis import AnalysisScope
from atest.api import create_app
from atest.backtest import BacktestOptions, BacktestUniverse
from atest.batch import BatchRunner
from atest.domain import Recommendation, RelatedTicketsRule, Ticket
from atest.related import PoolEntry, find_candidates
from atest.repository import LoadedTicket, list_tickets, load_ticket
from atest.ticket_import import (
    FileResolver,
    TicketInputError,
    parse_date,
    parse_decision,
    read_manifest,
)


# ============================================================================ backtest: situação na data e base
def _ticket(tid: str, opening: date, **kw) -> Ticket:
    return Ticket(
        ticket_id=tid,
        workstream="SETA",
        maintenance_type="corrective",
        moment="quote",
        category="civil",
        symptom="forro_danificado",
        requested_scope="Forro manchado no autoatendimento",
        branch={"code": "0418"},
        supplier={"name": "Fornecedor", "cnpj": ""},
        dates={"opening": opening, "supplier_submission": opening, "closing": kw.pop("closing", None)},
        status=kw.pop("status", "forwarded_to_backoffice"),
        **kw,
    )


def _pool(*tickets: Ticket) -> list[PoolEntry]:
    return [PoolEntry(LoadedTicket(data=t, folder=Path("."), attachments=[]), "tickets") for t in tickets]


def test_point_in_time_uses_closing_date_instead_of_todays_status():
    rule = RelatedTicketsRule(window_days=10, include_still_open=True)
    current = _ticket("90000010", date(2026, 6, 1))
    # aberto 100 dias antes (fora da janela) e encerrado DEPOIS da abertura do atual: estava aberto naquele dia
    old_open_then = _ticket("90000001", date(2026, 2, 21), status="closed", closing=date(2026, 7, 1))
    # encerrado ANTES da abertura do atual: não segue aberto
    old_closed_then = _ticket("90000002", date(2026, 2, 21), status="closed", closing=date(2026, 3, 1))
    pool = _pool(old_open_then, old_closed_then)

    today = find_candidates(current, pool, rule)  # situação de hoje: os dois estão encerrados
    assert today == []
    as_of = find_candidates(current, pool, rule, scope=AnalysisScope(point_in_time=True))
    assert [c.data.ticket_id for c in as_of] == ["90000001"]
    assert as_of[0].status_text == "aberto nesta data"  # o modelo não lê "encerrado" (o futuro)


def test_scope_selection_hides_tickets_outside_the_backtest_but_keeps_history():
    rule = RelatedTicketsRule(window_days=30)
    current = _ticket("90000010", date(2026, 6, 1))
    inside, outside = _ticket("90000003", date(2026, 5, 25)), _ticket("90000004", date(2026, 5, 26))
    history = PoolEntry(LoadedTicket(data=_ticket("00000005", date(2026, 5, 20)), folder=Path("."), attachments=[]), "history")
    pool = [*_pool(inside, outside), history]
    scope = BacktestOptions(universe=BacktestUniverse.SELECTION).scope(["90000010", "90000003"])
    found = {c.data.ticket_id for c in find_candidates(current, pool, rule, scope=scope)}
    assert found == {"90000003", "00000005"}
    # chamados abertos depois do analisado nunca entram (o duplicado é o mais novo)
    later = _ticket("90000006", date(2026, 6, 2))
    assert find_candidates(current, _pool(later), rule) == []


def test_chronological_waves_follow_opening_date(cfg):
    folders = list_tickets(cfg.tickets_dir)[:12]
    opening = {p.name: load_ticket(p).data.dates.opening for p in folders}
    waves = BatchRunner.chronological_waves(folders)
    days = [opening[w[0].name] for w in waves]
    assert days == sorted(days) and len(set(days)) == len(days)
    assert all(len({opening[p.name] for p in w}) == 1 for w in waves)  # uma onda = um dia
    one_by_one = BatchRunner.chronological_waves(folders, same_day_parallel=False)
    assert [w[0].name for w in one_by_one] == [p.name for p in sorted(folders, key=lambda p: (opening[p.name], p.name))]


def _wait(c: TestClient, ex_id: str) -> dict:
    for _ in range(900):
        e = c.get(f"/api/runs/{ex_id}?light=true").json()
        if e["status"] == "completed":
            return e
        time.sleep(0.1)
    raise AssertionError("execução não terminou")


def test_backtest_run_in_opening_order_with_report(cfg, demo):
    ids = demo[:4]
    c = TestClient(create_app(cfg))
    options = {"chronological": True, "same_day_parallel": False, "universe": "selection", "point_in_time": True}
    r = c.post("/api/runs", json={"tickets": ids, "mode": "simulated", "label": "backtest teste", "backtest": options})
    assert r.status_code == 200, r.text
    run = _wait(c, r.json()["id"])
    assert run["backtest"]["universe"] == "selection"
    assert all(t["opened_at"] for t in run["tickets"].values())

    report = c.get(f"/api/runs/{run['id']}/backtest").json()
    assert report["n"] == 4 and report["done"] == 4 and report["errors"] == 0
    openings = [row["opened_at"] for row in report["rows"]]
    assert openings == sorted(openings)
    assert report["ground_truth"]["n"] == 4  # chamados do dataset têm gabarito
    assert sum(m["n"] for m in report["months"]) == 4
    # um chamado só começa depois que os abertos antes dele terminaram: ordem dos pareceres gravados
    generated = sorted(
        (row for row in report["rows"]),
        key=lambda row: c.get(f"/api/assessments/{row['assessment_id']}").json()["generated_at"],
    )
    assert [row["opened_at"] for row in generated] == openings

    # persistido: uma app nova lê as opções do banco e lista o backtest
    c2 = TestClient(create_app(cfg))
    assert c2.get(f"/api/runs/{run['id']}").json()["backtest"]["point_in_time"] is True
    assert run["id"] in {b["id"] for b in c2.get("/api/backtests").json()}


def test_backtest_deep_report_exports_and_comparison(cfg, demo):
    """Relatório detalhado (score, apontamentos com texto, itens), Excel/JSON e comparação entre duas rodadas."""
    ids = demo[:6]
    c = TestClient(create_app(cfg))
    runs = []
    for label, noise in (("rodada A", 0.0), ("rodada B", 0.5)):
        r = c.post("/api/runs", json={"tickets": ids, "mode": "simulated", "simulated_noise": noise, "label": label,
                                      "backtest": {"chronological": True}})  # fmt: skip
        runs.append(_wait(c, r.json()["id"])["id"])
    a_id, b_id = runs

    rep = c.get(f"/api/runs/{a_id}/backtest").json()
    assert rep["meta"]["label"] == "rodada A" and rep["meta"]["rubric_version"] and rep["meta"]["models"]["main"]
    assert rep["score"]["n"] == sum(row["score"] is not None for row in rep["rows"]) and rep["score"]["mean"] is not None
    assert sum(rep["score"]["histogram"]) == rep["score"]["n"]
    assert rep["ground_truth"]["n"] == 6 and rep["ground_truth"]["exact"] == 6  # simulado sem ruído = gabarito
    assert rep["kinds"] and all(k["label"] for k in rep["kinds"])
    detailed = [f for row in rep["rows"] for f in row["finding_details"]]
    assert detailed and all(f["description"] for f in detailed) and {f["expected"] for f in detailed} <= {"yes", "optional", "no"}
    assert rep["quote"]["items"] == sum(len(row["items"]) for row in rep["rows"]) > 0
    # orçado = a base do % em questão (total da planilha; sem planilha, o valor do chamado): o valor em questão
    # nunca passa dele, e o valor cadastrado no chamado vem à parte
    for row in rep["rows"]:
        items_total = round(sum(i["total_value"] for i in row["items"]), 2)
        assert row["quoted_value"] == (items_total or row["registered_value"])
        assert row["amount_at_issue"] <= (row["quoted_value"] or 0) + 0.01
    assert rep["quote"]["amount_at_issue_pct_of_quoted"] is None or rep["quote"]["amount_at_issue_pct_of_quoted"] <= 1
    assert sum(sum(line) for line in rep["matrix_ground_truth"]["counts"]) == 6
    assert sum(g["n"] for g in rep["by_category"]) == 6 and rep["operations"]["calls"] > 0

    cmp = c.get(f"/api/runs/{b_id}/backtest/compare/{a_id}").json()
    assert cmp["n_common"] == 6 and cmp["a"]["run_id"] == a_id and cmp["b"]["run_id"] == b_id
    assert cmp["same_recommendation"] + len([x for x in cmp["changed"] if x["recommendation_a"] != x["recommendation_b"]]) == 6

    xlsx = c.get(f"/api/runs/{b_id}/backtest/export?format=xlsx&compare={a_id}")
    assert xlsx.status_code == 200 and "rodada_B" in xlsx.headers["content-disposition"]
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(xlsx.content))
    assert {"Resumo", "Chamados", "Apontamentos", "Itens do orçamento", "Tipos de apontamento", "Matrizes",
            "Chamadas ao modelo", "Comparação"} <= set(wb.sheetnames)  # fmt: skip
    assert wb["Chamados"].max_row == 7  # cabeçalho + 6 chamados
    assert wb["Apontamentos"].max_row - 1 == sum(len(row["finding_details"]) for row in c.get(f"/api/runs/{b_id}/backtest").json()["rows"])

    js = c.get(f"/api/runs/{a_id}/backtest/export?format=json").json()
    assert js["format"] == "atest.backtest/1" and len(js["assessments"]) == 6
    assert "response" not in js["assessments"][0]["llm_calls"][0] and js["report"]["run_id"] == a_id


# ============================================================================ importação em lote
def test_parsers():
    assert parse_date("05/10/2026") == date(2026, 10, 5)
    assert parse_date("2026-10-05") == date(2026, 10, 5)
    assert parse_date(46300) == date(1899, 12, 30) + timedelta(days=46300)
    assert parse_date("") is None
    with pytest.raises(ValueError):
        parse_date("ontem")
    assert parse_decision("Devolvido ao fornecedor") == Recommendation.RETURN_TO_SUPPLIER
    assert parse_decision("aprovado c/ ressalvas") == Recommendation.APPROVE_WITH_CAVEATS
    assert parse_decision("Aprovar") == Recommendation.APPROVE
    assert parse_decision("") is None


def test_file_resolver_matches_uploaded_paths_by_suffix(tmp_path):
    a, b, c = tmp_path / "a.xlsx", tmp_path / "b.jpg", tmp_path / "c.jpg"
    for p in (a, b, c):
        p.write_bytes(b"x")
    r = FileResolver(
        uploads={"lote/0001/orc.xlsx": a, "lote/0001/foto.jpg": b, "lote/0002/foto.jpg": c}, allow_local=False
    )
    assert r.file(r"C:\Users\x\lote\0001\orc.xlsx") == a  # caminho do Windows casa pelo fim
    assert r.file("0001/foto.jpg") == b
    with pytest.raises(TicketInputError, match="ambíguo"):
        r.file("foto.jpg")
    assert r.folder("lote/0002") == [c]
    with pytest.raises(TicketInputError, match="não encontrad"):
        r.folder("lote/0003")
    local = FileResolver(base_dir=tmp_path, allow_local=True)
    assert local.file("b.jpg") == b.resolve()
    with pytest.raises(TicketInputError, match="fora das pastas"):
        FileResolver(base_dir=tmp_path, roots=[tmp_path / "outra"]).file("b.jpg")


def _xlsx(rows: list[list]) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Chamados"
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_import_batch_preview_and_commit(cfg, tmp_path):
    c = TestClient(create_app(cfg))
    src = cfg.tickets_dir / "00534519" / "attachments"
    quote = next(src.glob("*.xlsx")).read_bytes()
    photo = next(src.glob("IMG_*.jpg")).read_bytes()
    catalog = cfg.catalog
    electrical = next(e for e in catalog.categories if e.value == "electrical")

    # modelo do manifesto: o próprio leitor entende o cabeçalho e as 2 linhas de exemplo
    template = tmp_path / "modelo.xlsx"
    template.write_bytes(c.get("/api/imports/template").content)
    assert len(read_manifest(template)[0]) == 2

    # arquivo no disco do "servidor" (caminho relativo à pasta base)
    (tmp_path / "local").mkdir()
    (tmp_path / "local" / "orc_local.xlsx").write_bytes(quote)

    header = ["Referência", "Esteira", "Categoria", "Sintoma", "Descrição do problema", "Núm. do ponto", "Data de abertura",
              "Data de encerramento", "Decisão real", "Planilha orçamento", "Pasta anexos", "Coluna estranha"]  # fmt: skip
    rows = [
        header,
        ["T-2", "SETA", electrical.label, "electrical_failure", "Tomadas queimadas no caixa", 418, "20/09/2026",
         "", "", "lote/T-2/orcamento.xlsx", "lote/T-2", "x"],
        ["T-1", "seta", "electrical", "electrical_failure", "Disjuntor desarmando", "0418", "10/09/2026",
         "01/10/2026", "Devolvido", "", "lote/T-1", ""],
        ["T-3", "SETA", "categoria que não existe", "x", "Algo", "0418", "11/09/2026", "", "", "lote/T-2/orcamento.xlsx", "", ""],
        ["T-4", "SETA", "electrical", "electrical_failure", "Sem fotos", "0001", "12/09/2026", "", "", "local/orc_local.xlsx", "", ""],
    ]  # fmt: skip
    r = c.post(
        "/api/imports",
        files={"manifest": ("lote.xlsx", _xlsx(rows))},
        data={"base_dir": str(tmp_path), "batch": "Lote teste"},
    )
    assert r.status_code == 201, r.text
    token = r.json()["token"]
    assert r.json()["rows"] == 4 and r.json()["unknown_columns"] == ["Coluna estranha"]

    uploads = {
        "lote/T-2/orcamento.xlsx": quote,
        "lote/T-2/IMG_1.jpg": photo,
        "lote/T-2/notas.txt": b"ignorado",
        "lote/T-1/orc_t1.xlsx": quote,
        "lote/T-1/IMG_2.jpg": photo,
    }
    r = c.post(
        f"/api/imports/{token}/files",
        files=[("files", (Path(k).name, v)) for k, v in uploads.items()],
        data={"paths": list(uploads)},
    )
    assert r.status_code == 200 and r.json()["total"] == 5, r.text

    plan = c.post(f"/api/imports/{token}/plan").json()
    by_ref = {row["ref"]: row for row in plan["rows"]}
    assert by_ref["T-2"]["ok"] and by_ref["T-2"]["n_photos"] == 1 and by_ref["T-2"]["quote_total"] > 0
    assert any("tipo não suportado" in w for w in by_ref["T-2"]["warnings"])
    assert by_ref["T-1"]["ok"] and by_ref["T-1"]["quote_file"] == "orc_t1.xlsx"  # o único Excel da pasta
    assert not by_ref["T-3"]["ok"] and "categoria" in by_ref["T-3"]["errors"][0]
    assert by_ref["T-4"]["ok"] and any("sem fotos" in w for w in by_ref["T-4"]["warnings"])
    assert not plan["created"]

    assert c.post(f"/api/imports/{token}/commit?only_valid=false").status_code == 422
    try:
        done = c.post(f"/api/imports/{token}/commit").json()
        created = done["created"]
        assert len(created) == 3 and done["committed"]
        ids = {row["ref"]: row["ticket_id"] for row in done["rows"] if row["ticket_id"]}
        assert ids["T-1"] < ids["T-4"] < ids["T-2"]  # ids em ordem de abertura
        t1 = json.loads((cfg.tickets_dir / ids["T-1"] / "ticket.json").read_text(encoding="utf-8"))
        assert t1["dates"]["closing"] == "2026-10-01" and t1["status"] == "closed"
        assert t1["dates"]["supplier_submission"] == "2026-09-10"  # sem data de envio: a de abertura
        assert t1["actual_decision"] == "return_to_supplier" and t1["import_batch"] == "Lote teste"
        assert t1["external_ref"] == "T-1" and t1["branch"]["code"] == "0418"
        listed = {x["ticket_id"]: x for x in c.get("/api/tickets").json()}
        assert listed[ids["T-2"]]["import_batch"] == "Lote teste" and listed[ids["T-2"]]["n_photos"] == 1
        # área temporária apagada: confirmar de novo não reimporta
        assert c.post(f"/api/imports/{token}/plan").status_code == 422
    finally:  # apaga pelo lote: limpa mesmo se o teste quebrar depois de gravar
        for folder in cfg.tickets_dir.glob(f"{cfg.paths.upload_id_prefix}*/ticket.json"):
            if json.loads(folder.read_text(encoding="utf-8")).get("import_batch") == "Lote teste":
                c.delete(f"/api/tickets/{folder.parent.name}")
