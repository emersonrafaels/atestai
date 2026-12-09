"""Contrato do fornecedor: cadastro (versões e busca), extração do PDF e conferência dos itens na análise."""

from datetime import date, timedelta
from pathlib import Path

import pytest

from atest.analysis import AnalysisContext
from atest.contracts import Contract, ContractError, ContractPrice, ContractStage, ContractStore, Coverage, extract_contract
from atest.domain import EvaluatedItem, Supplier, Ticket
from atest.llm_schemas import ContractExtraction, ContractReview
from atest.repository import LoadedTicket
from atest.score import ScoreCalculator

DAY = date(2026, 11, 10)
ACME = Supplier(name="Acme Segurança Ltda", cnpj="12.345.678/0001-90")


@pytest.fixture
def store(tmp_path) -> ContractStore:
    return ContractStore(tmp_path / "contracts")


def contract(**kw) -> Contract:
    base = dict(
        supplier_name="ACME SEGURANCA LTDA",
        supplier_cnpj="12345678000190",
        categories=["tesouraria_segura"],
        valid_from=date(2026, 1, 1),
        valid_to=date(2026, 12, 31),
        version="Contrato 10/2026",
        object="Manutenção preventiva e corretiva de tesourarias seguras",
        coverages=[
            Coverage(what="Mão de obra da manutenção corretiva", kind="labor", covered="included", clause="4.1", page=2),
            Coverage(what="Fechadura eletrônica", kind="part", covered="excluded", clause="4.3", page=2),
            Coverage(what="Visitas extras", kind="service", covered="limited", limit="até 2 por mês", clause="4.4", page=3),
        ],
        prices=[ContractPrice(description="Fechadura eletrônica", unit="un", price=800.0, clause="Anexo I", page=5)],
    )
    return Contract(**{**base, **kw})


def published(store: ContractStore, **kw) -> Contract:
    c = store.create(contract(**kw), "ana")
    return store.publish(c.id, "ana")


# ============================================================================ cadastro e busca
def test_find_by_cnpj_category_and_validity(store):
    c = published(store)
    assert store.find(ACME, "tesouraria_segura", DAY).id == c.id
    assert store.find(ACME, "electrical", DAY) is None  # outro produto
    assert store.find(ACME, "tesouraria_segura", date(2027, 1, 5)) is None  # fora da vigência
    other = Supplier(name="Acme Segurança Ltda", cnpj="99.999.999/0001-99")
    assert store.find(other, "tesouraria_segura", DAY) is None  # CNPJ manda quando os dois têm


def test_find_by_name_without_cnpj(store):
    published(store, supplier_cnpj="")
    assert store.find(Supplier(name="Acme Segurança LTDA.", cnpj=""), "tesouraria_segura", DAY) is not None
    assert store.find(Supplier(name="Outra Empresa", cnpj=""), "tesouraria_segura", DAY) is None


def test_versions_are_files_and_deleting_last_draft_removes_folder(store, tmp_path):
    c = store.create(contract(), "ana", pdf=(b"%PDF-1.4 x", "acme.pdf"))
    folder = tmp_path / "contracts" / c.key
    assert c.key.startswith("acme-seguranca-ltda/")  # pasta com o nome da empresa
    assert store.all()[0].id == c.id
    assert c.id == f"{c.key}.v001" and (folder / "v001.json").is_file() and c.pdf_name == "acme.pdf"
    assert store.pdf(c.pdf_sha) == ("acme.pdf", b"%PDF-1.4 x")
    v1 = store.publish(c.id, "ana")
    v2 = store.save(v1.id, v1.model_copy(update={"version": "aditivo 1"}), "bia")
    assert v2.id == f"{c.key}.v002" and v2.pdf_sha == c.pdf_sha  # o PDF segue com a nova versão
    store.delete(v2.id)
    assert sorted(p.name for p in folder.iterdir()) == sorted([f"{c.pdf_sha[:16]}.pdf", "v001.json"])
    d = store.create(contract(supplier_name="Outra", supplier_cnpj=""), "ana")
    assert d.key.startswith("outra/")
    store.delete(d.id)
    assert not (tmp_path / "contracts" / "outra").exists()  # a pasta da empresa sai junto quando fica vazia
    with pytest.raises(ContractError):
        store.get("../../etc.v001")


def test_drafts_are_ignored_and_latest_version_wins(store):
    draft = store.create(contract(), "ana")
    assert store.find(ACME, "tesouraria_segura", DAY) is None  # rascunho não vale
    v1 = store.publish(draft.id, "ana")
    edit = store.save(v1.id, v1.model_copy(update={"version": "aditivo 1"}), "bia")
    assert edit.id != v1.id and edit.key == v1.key and edit.status == "draft"  # publicado vira rascunho novo
    assert store.find(ACME, "tesouraria_segura", DAY).id == v1.id
    v2 = store.publish(edit.id, "bia")
    assert store.find(ACME, "tesouraria_segura", DAY).id == v2.id
    assert store.get(v1.id).status == "published"  # a versão antiga fica para os pareceres que a usaram
    with pytest.raises(ContractError):
        store.delete(v1.id)


def test_publish_requires_supplier_and_category(store):
    c = store.create(contract(categories=[]), "ana")
    with pytest.raises(ContractError):
        store.publish(c.id, "ana")


# ============================================================================ regra na análise
def item(n: int, desc: str, unit: str, qty: float, price: float, findings=None) -> EvaluatedItem:
    return EvaluatedItem(
        n=n, description=desc, unit=unit, quantity=qty, unit_value=price, total_value=qty * price,
        classification="compliant", reason="", lpu_code="", findings=findings or [],
    )  # fmt: skip


@pytest.fixture
def stage(cfg, ref, store):
    return ContractStage(cfg, ref, ScoreCalculator(ref.rubric), store=store)


def review(**kw) -> ContractReview:
    return ContractReview.model_validate({"object_fits": "yes", "object_note": "", "items": [], **kw})


def test_covered_limited_and_contract_price(stage, ref):
    scorer = ScoreCalculator(ref.rubric)
    lpu = scorer.finding("price_above_reference", "acima da LPU", "item 2: Fechadura eletrônica", 100.0)
    items = [
        item(1, "Mão de obra corretiva", "h", 4, 150.0),
        item(2, "Fechadura eletrônica", "un", 1, 1000.0, [lpu]),
        item(3, "Visita técnica extra", "un", 1, 300.0),
    ]
    r = review(items=[
        {"item": 1, "coverage": 1, "price": 0, "note": "mão de obra incluída"},
        {"item": 2, "coverage": 2, "price": 1, "note": "fechadura é excluída e tem preço"},
        {"item": 3, "coverage": 3, "price": 0, "note": "visita com limite"},
    ])  # fmt: skip
    out = stage.apply([lpu], items, contract(), r)
    kinds = sorted(f.kind for f in out)
    assert kinds == ["item_covered_by_contract", "limited_contract_coverage", "price_above_contract"]
    covered = next(f for f in out if f.kind == "item_covered_by_contract")
    assert covered.amount_at_issue == 600.0 and covered.returns and "cláusula 4.1, p. 2" in covered.evidence
    above = next(f for f in out if f.kind == "price_above_contract")
    assert above.amount_at_issue == 200.0 and "25% acima do preço contratado" in above.headline
    # o preço contratado substitui a LPU: o apontamento de LPU do item 2 sai, e o valor em questão é refeito
    assert items[1].contract_price == 800.0 and [f.kind for f in items[1].findings] == ["price_above_contract"]
    assert items[1].amount_at_issue == 200.0 and items[0].amount_at_issue == 600.0


def test_service_outside_object(stage):
    r = review(object_fits="no", object_note="pintura não é do contrato")
    out = stage.apply([], [item(1, "Pintura da fachada", "m2", 10, 30.0)], contract(), r)
    assert [f.kind for f in out] == ["service_outside_contract"] and out[0].review


def test_invalid_indexes_are_ignored(stage):
    r = review(items=[{"item": 9, "coverage": 1, "price": 1, "note": ""}, {"item": 1, "coverage": 99, "price": 99, "note": ""}])
    assert stage.apply([], [item(1, "Fechadura", "un", 1, 10.0)], contract(), r) == []


class _Session:
    def __init__(self, answer=None):
        self.answer, self.asked = answer, []

    def ask(self, task, parts, output, **kw):
        self.asked.append(task)
        return self.answer


def _ctx(session, items) -> AnalysisContext:
    t = Ticket(
        ticket_id="04000001", workstream="SISR", maintenance_type="corrective", moment="quote",
        category="tesouraria_segura", symptom="fechadura_com_defeito", requested_scope="Fechadura da tesouraria travando",
        branch={"code": "1520", "name": "Campinas"}, supplier=ACME.model_dump(),
        dates={"opening": DAY, "supplier_submission": DAY + timedelta(days=1)},
    )  # fmt: skip
    ctx = AnalysisContext(ticket=LoadedTicket(data=t, folder=Path("."), attachments=[]), session=session)  # type: ignore[arg-type]
    ctx.items = items
    return ctx


def test_run_without_contract_only_records(stage):
    session = _Session()
    ctx = _ctx(session, [item(1, "Fechadura", "un", 1, 10.0)])
    stage.run(ctx)
    assert session.asked == [] and ctx.contract is not None and not ctx.contract.found and ctx.findings == []


def test_run_with_contract_asks_and_records(stage, store):
    c = published(store)
    session = _Session(review(items=[{"item": 1, "coverage": 1, "price": 0, "note": ""}]))
    ctx = _ctx(session, [item(1, "Mão de obra", "h", 2, 100.0)])
    stage.run(ctx)
    assert session.asked == ["contract_check"]
    assert ctx.contract.found and ctx.contract.contract_id == c.id and ctx.contract.object_fits == "yes"
    assert [f.kind for f in ctx.findings] == ["item_covered_by_contract"]


# ============================================================================ extração do PDF
def _pdf(pages: list[str]) -> bytes:
    """PDF mínimo com texto (ASCII), uma linha por item de cada página."""
    objs: list[bytes] = [b"<< /Type /Catalog /Pages 2 0 R >>", b""]
    kids = []
    for text in pages:
        lines = " ".join(f"({ln}) Tj 0 -14 Td" for ln in text.split("\n"))
        stream = f"BT /F1 11 Tf 50 750 Td {lines} ET".encode()
        objs.append(f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream")
        content = len(objs)
        objs.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {content} 0 R "
            f"/Resources << /Font << /F1 {{FONT}} 0 R >> >> >>".encode()
        )
        kids.append(len(objs))
    objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    font = len(objs)
    objs = [o.replace(b"{FONT}", str(font).encode()) for o in objs]
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] /Count {len(kids)} >>".encode()
    out, offsets = b"%PDF-1.4\n", []
    for n, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{n} 0 obj\n".encode() + o + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    return out


def test_extraction_cleans_model_output(cfg):
    pdf = _pdf(["CONTRATO 10/2026 ACME", "Clausula 4.1 A mao de obra da manutencao corretiva esta incluida no preco mensal."])
    answer = ContractExtraction.model_validate({
        "supplier_name": "Acme Segurança Ltda", "supplier_cnpj": "12.345.678/0001-90",
        "categories": ["tesouraria_segura", "inventada"], "valid_from": "01/01/2026", "valid_to": "31/12/2026",
        "version": "Contrato 10/2026", "object": "Manutenção de tesourarias",
        "coverages": [
            {"what": "Mão de obra corretiva", "kind": "labor", "covered": "included", "limit": "", "clause": "4.1", "page": 2,
             "excerpt": "A mao de obra da manutencao corretiva esta incluida"},
            {"what": "Peças", "kind": "part", "covered": "excluded", "limit": "", "clause": "9", "page": 2,
             "excerpt": "texto que nao existe no contrato"},
        ],
        "prices": [{"description": "Visita", "unit": "un", "price": 0, "clause": "", "page": 1, "excerpt": ""}],
    })  # fmt: skip
    session = _Session(answer)
    c = extract_contract(session, pdf, "acme.pdf")  # type: ignore[arg-type]
    assert session.asked == ["contract_extraction"]
    assert c.categories == ["tesouraria_segura"] and c.workstream == "SISR"  # código fora do cadastro sai
    assert c.valid_from == date(2026, 1, 1) and c.valid_to == date(2026, 12, 31)
    assert [cv.check for cv in c.coverages] == [False, True]  # trecho inexistente fica para conferir
    assert c.prices == []  # preço zero não entra


def test_extraction_rejects_pdf_without_text():
    with pytest.raises(ContractError):
        extract_contract(_Session(), _pdf([""]), "vazio.pdf")  # type: ignore[arg-type]


# ============================================================================ API do admin
def test_admin_upload_review_publish_and_pdf(cfg, tmp_path):
    import shutil

    from fastapi.testclient import TestClient

    from atest.admin import hash_password
    from atest.api import create_app

    seed = [{"username": "tester", "password_hash": hash_password("senha-de-teste-1")}]
    refs = tmp_path / "references"  # contratos gravados numa cópia das referências, não em data/references
    shutil.copytree(cfg.lpu_dir, refs / "lpu")
    app_cfg = cfg.with_overrides(**{"paths.database": tmp_path / "api.db", "paths.references": refs, "admin.seed_users": seed})
    c = TestClient(create_app(app_cfg))
    token = c.post("/api/admin/login", json={"username": "tester", "password": "senha-de-teste-1"}).json()["token"]
    auth = {"Authorization": f"Bearer {token}"}
    assert c.get("/api/admin/contracts").status_code == 401

    pdf = _pdf(["CONTRATO 10/2026 ACME", "Clausula 4.1 Mao de obra incluida."])
    assert c.post("/api/admin/contracts", headers=auth, files={"file": ("x.txt", b"texto")}, data={"mode": "simulated"}).status_code == 400
    r = c.post("/api/admin/contracts", headers=auth, files={"file": ("acme.pdf", pdf, "application/pdf")}, data={"mode": "simulated"})
    assert r.status_code == 201, r.text
    draft = r.json()
    assert draft["status"] == "draft" and draft["pdf_name"] == "acme.pdf" and draft["pdf_sha"]
    assert c.post(f"/api/admin/contracts/{draft['id']}/publish", headers=auth).status_code == 400  # sem fornecedor nem categoria

    edited = {**draft, **contract().model_dump(mode="json", exclude={"pdf_sha", "pdf_name"})}
    saved = c.put(f"/api/admin/contracts/{draft['id']}", headers=auth, json=edited).json()
    assert saved["id"] == draft["id"] and saved["supplier_name"] == "ACME SEGURANCA LTDA" and saved["pdf_name"] == "acme.pdf"
    pub = c.post(f"/api/admin/contracts/{draft['id']}/publish", headers=auth).json()
    assert pub["status"] == "published"
    assert [x["id"] for x in c.get("/api/admin/contracts", headers=auth).json()] == [draft["id"]]
    from urllib.parse import quote

    assert c.get(f"/api/admin/contracts/{quote(draft['id'], safe='')}", headers=auth).json()["id"] == draft["id"]  # como o painel envia

    got = c.get(f"/api/contracts/pdf/{draft['pdf_sha']}")
    assert got.status_code == 200 and got.headers["content-type"] == "application/pdf" and got.content == pdf
    # tudo em arquivos versionáveis: uma pasta por contrato, um JSON por versão e o PDF ao lado
    folder = refs / "contracts" / draft["key"]
    assert sorted(p.name for p in folder.iterdir()) == sorted([f"{draft['pdf_sha'][:16]}.pdf", "v001.json"])
    assert not (cfg.contracts_dir / draft["key"]).exists()
