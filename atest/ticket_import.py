"""Cadastro de chamados pelo painel: um a um (formulário) ou em lote (planilha-manifesto com caminhos dos arquivos).

Um chamado novo é uma pasta em data/tickets/<id>/ com ticket.json e a subpasta attachments/ (orçamento em Excel,
fotos e documentos). `TicketWriter` valida os dados contra o cadastro, lê o orçamento e grava a pasta.

Lote: a planilha-manifesto tem uma linha por chamado, com os dados do formulário e os CAMINHOS dos arquivos:

- planilha_orcamento: o Excel de orçamento do chamado;
- pasta_anexos: pasta com as fotos e documentos (JPG, PNG, WEBP, PDF). Se a coluna planilha_orcamento vier vazia e a
  pasta tiver um único Excel, ele é o orçamento;
- anexos: arquivos avulsos, separados por ";".

Os caminhos são procurados primeiro entre os arquivos enviados pelo navegador (a pessoa escolhe a pasta raiz do lote e
o painel envia os arquivos com o caminho relativo) e depois, se permitido ([panel] import_local_paths), no disco da
máquina do servidor: absolutos ou relativos à "pasta base" informada.

A importação acontece em duas etapas sobre uma área temporária (`ImportStaging`): a prévia (`BatchImporter.plan`)
valida cada linha sem gravar nada; a confirmação (`BatchImporter.commit`) cria os chamados válidos, com ids em ordem de
abertura (o mais antigo recebe o menor id).
"""

from __future__ import annotations

import csv
import io
import json
import re
import shutil
import threading
import time
import unicodedata
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.worksheet.datavalidation import DataValidation
from pydantic import BaseModel, Field, ValidationError

from .config import Settings
from .domain import (
    Branch,
    Catalog,
    CatalogEntry,
    MaintenanceType,
    Moment,
    Quote,
    Recommendation,
    Ticket,
    Workstream,
)
from .formatting import pt_validation_error
from .related import STATUS_PT
from .repository import QuoteError, read_quote

ATTACHMENT_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".pdf": "application/pdf",
}
SPREADSHEET_TYPES = (".xlsx", ".xlsm")
XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MAX_ROWS = 2000
STAGING_TTL = timedelta(days=1)

_ID_LOCK = threading.Lock()  # ids sequenciais: dois envios ao mesmo tempo não pegam o mesmo número


class TicketInputError(ValueError):
    """Dado do chamado recusado; a mensagem vai para a tela, em português."""


def norm(text: Any) -> str:
    """Texto sem acento, minúsculo, com tudo que não é letra ou número virando "_" (para casar nomes de colunas e
    valores digitados de jeitos diferentes)."""
    t = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "_", t.lower()).strip("_")


# ============================================================================ chamado (um a um ou linha do lote)
class TicketForm(BaseModel):
    """Dados de um chamado novo, como vêm do formulário ou de uma linha do manifesto (códigos do cadastro)."""

    workstream: Workstream
    category: str
    symptom: str
    maintenance_type: MaintenanceType = MaintenanceType.CORRECTIVE
    moment: Moment = Moment.QUOTE
    scope: str
    branch_name: str = ""
    branch_code: str = ""
    environment: str = ""
    supplier_name: str = ""
    supplier_cnpj: str = ""
    opened_on: date | None = None
    submitted_on: date | None = None
    closed_on: date | None = None
    status: str = ""
    blocks_opening: bool = False
    solution_description: str = Field("", max_length=4000)
    import_batch: str = ""
    external_ref: str = ""
    actual_decision: Recommendation | None = None


class TicketWriter:
    """Valida um chamado novo contra o cadastro, lê o orçamento e grava a pasta em data/tickets/<id>/."""

    def __init__(self, cfg: Settings, catalog: Catalog):
        """
        Args:
            cfg: configuração (pasta de chamados e prefixo dos ids enviados pelo painel).
            catalog: cadastro efetivo (TOML + portal), com as categorias, sintomas e locais ativos.
        """
        self.cfg = cfg
        self.catalog = catalog

    # ------------------------------------------------------------------ cadastro
    def check_catalog(self, form: TicketForm) -> tuple[CatalogEntry, CatalogEntry, CatalogEntry | None]:
        """Categoria, sintoma e local existem, estão ativos e valem para a esteira e a categoria escolhidas.

        Raises:
            TicketInputError: com o motivo em português.
        """
        catalog, ws = self.catalog, form.workstream
        cat = next((e for e in catalog.categories if e.value == form.category and e.enabled), None)
        if cat is None:
            raise TicketInputError(f"Categoria '{form.category}' não está cadastrada (ou está desativada).")
        if cat.workstreams and ws not in cat.workstreams:
            raise TicketInputError(f"A categoria {cat.label} não é da esteira {ws.value}.")
        sym = next((e for e in catalog.symptoms if e.value == form.symptom and e.enabled), None)
        if sym is None:
            raise TicketInputError(f"Sintoma '{form.symptom}' não está cadastrado (ou está desativado).")
        if sym.categories and form.category not in sym.categories:
            raise TicketInputError(f"O sintoma {sym.label} não vale para a categoria {cat.label}.")
        loc = None
        if form.environment:
            loc = next((e for e in catalog.locations if e.value == form.environment and e.enabled), None)
            if loc is None:
                raise TicketInputError(f"Local '{form.environment}' não está cadastrado (ou está desativado).")
            if loc.workstreams and ws not in loc.workstreams:
                raise TicketInputError(f"O local {loc.label} não é da esteira {ws.value}.")
        return cat, sym, loc

    def branch(self, form: TicketForm) -> Branch:
        try:
            return Branch(code=form.branch_code, name=form.branch_name, environment=form.environment)
        except ValidationError as e:
            raise TicketInputError(f"Agência inválida: {pt_validation_error(e.errors())}") from e

    # ------------------------------------------------------------------ montagem
    def build(
        self, form: TicketForm, tid: str, spreadsheet: Path, attachments: list[Path]
    ) -> tuple[Ticket, Quote]:
        """Monta o ticket.json (sem gravar) e lê o orçamento.

        Args:
            form: dados do chamado.
            tid: id do chamado (ver `allocate_ids`).
            spreadsheet: Excel do orçamento (.xlsx ou .xlsm).
            attachments: fotos e documentos (JPG, PNG, WEBP, PDF), na ordem em que entram no chamado.

        Returns:
            O chamado validado e o orçamento lido.

        Raises:
            TicketInputError: cadastro, agência, planilha ou anexo fora do padrão.
        """
        self.check_catalog(form)
        branch = self.branch(form)
        if not spreadsheet.name.lower().endswith(SPREADSHEET_TYPES):
            raise TicketInputError("O orçamento precisa ser a planilha Excel padrão (.xlsx).")
        defaults = {
            "ticket_id": tid,
            "category": form.category,
            "symptom": form.symptom,
            "scope": form.scope,
            "number": "",
            "supplier": form.supplier_name.strip(),
            "supplier_cnpj": form.supplier_cnpj.strip(),
        }
        try:
            quote = read_quote(spreadsheet, defaults)
        except QuoteError as e:
            raise TicketInputError(f"Planilha fora do padrão: {e}. Baixe o modelo no painel.") from e
        except (OSError, ValueError, KeyError) as e:  # arquivo corrompido ou que não é Excel de verdade
            raise TicketInputError(f"Não consegui ler a planilha {spreadsheet.name}: {e}") from e
        opened = form.opened_on or date.today()
        submitted = form.submitted_on or (opened if form.import_batch else date.today())
        files = [{"file_name": spreadsheet.name, "content_type": XLSX_TYPE, "size_bytes": spreadsheet.stat().st_size,
                  "data_upload": submitted}]  # fmt: skip
        for path in attachments:
            kind = ATTACHMENT_TYPES.get(path.suffix.lower())
            if kind is None:
                raise TicketInputError(f"Anexo '{path.name}' não suportado: envie JPG, PNG, WEBP ou PDF.")
            files.append({"file_name": path.name, "content_type": kind, "size_bytes": path.stat().st_size,
                          "data_upload": submitted})  # fmt: skip
        names = [f["file_name"].lower() for f in files]
        if len(set(names)) != len(names):
            raise TicketInputError("Dois arquivos com o mesmo nome no mesmo chamado: renomeie um deles.")
        try:
            ticket = Ticket(
                ticket_id=tid,
                workstream=form.workstream,
                maintenance_type=form.maintenance_type,
                moment=form.moment,
                category=form.category,
                symptom=form.symptom,
                requested_scope=form.scope,
                branch=branch,
                supplier={
                    "name": form.supplier_name.strip() or quote.supplier or "Fornecedor não informado",
                    "cnpj": form.supplier_cnpj.strip() or quote.supplier_cnpj,  # o painel não pede CNPJ: vem da planilha
                },
                blocks_opening=form.blocks_opening,
                solution_description=form.solution_description.strip(),
                quoted_value=quote.total_value,
                origin="upload",
                dataset="uploaded",
                status=form.status or ("closed" if form.closed_on else "forwarded_to_backoffice"),
                dates={"opening": opened, "supplier_submission": submitted, "closing": form.closed_on},
                attachments=files,
                import_batch=form.import_batch,
                external_ref=form.external_ref,
                actual_decision=form.actual_decision,
            )
        except ValidationError as e:
            raise TicketInputError(f"Dados do chamado inválidos: {pt_validation_error(e.errors())}") from e
        return ticket, quote

    def write(self, ticket: Ticket, spreadsheet: Path, attachments: list[Path]) -> Path:
        """Grava a pasta do chamado (anexos copiados; ticket.json por último). Em erro, não deixa pasta pela metade."""
        folder = self.cfg.tickets_dir / ticket.ticket_id
        target = folder / "attachments"
        try:
            target.mkdir(parents=True, exist_ok=False)
            for path in [spreadsheet, *attachments]:
                shutil.copyfile(path, target / path.name)
            (folder / "ticket.json").write_text(ticket.model_dump_json(indent=2), encoding="utf-8")
        except BaseException:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        return folder

    def allocate_ids(self, n: int) -> list[str]:
        """Próximos `n` ids livres dos chamados enviados pelo painel ([paths] upload_id_prefix + sequencial, 8 dígitos).

        Chame dentro de `ids_lock` até gravar as pastas, para dois envios simultâneos não pegarem o mesmo id.
        """
        prefix = self.cfg.paths.upload_id_prefix
        self.cfg.tickets_dir.mkdir(parents=True, exist_ok=True)
        existing = [int(p.name) for p in self.cfg.tickets_dir.iterdir() if p.name.startswith(prefix) and p.name.isdigit()]
        start = max(existing, default=int(prefix + "0000000")) + 1
        return [str(start + i).zfill(8) for i in range(n)]

    ids_lock = _ID_LOCK


# ============================================================================ manifesto
# coluna canônica → nomes aceitos no cabeçalho (comparados sem acento, minúsculos, com "_")
COLUMNS: dict[str, tuple[str, ...]] = {
    "referencia": ("referencia", "ref", "id_externo", "numero_chamado", "numero_do_chamado", "external_ref"),
    "esteira": ("esteira", "workstream"),
    "etapa": ("etapa", "etapa_da_esteira", "momento", "moment"),
    "tipo_manutencao": ("tipo_manutencao", "tipo_de_manutencao", "tipo", "maintenance_type"),
    "categoria": ("categoria", "category"),
    "sintoma": ("sintoma", "symptom"),
    "local": ("local", "local_do_chamado", "ambiente", "environment"),
    "impede_abertura": ("impede_abertura", "impede_a_abertura", "impede_abertura_da_agencia", "blocks_opening"),
    "descricao_problema": ("descricao_problema", "descricao_do_problema", "descricao", "escopo", "scope"),
    "descricao_solucao": ("descricao_solucao", "descricao_da_solucao", "solucao", "solution_description"),
    "agencia_nome": ("agencia_nome", "nome_da_agencia", "agencia", "branch_name"),
    "agencia_codigo": ("agencia_codigo", "numero_do_ponto", "num_do_ponto", "ponto", "codigo_agencia", "branch_code"),
    "fornecedor": ("fornecedor", "supplier", "supplier_name", "razao_social"),
    "cnpj_fornecedor": ("cnpj_fornecedor", "cnpj", "supplier_cnpj"),
    "data_abertura": ("data_abertura", "data_de_abertura", "abertura", "opened_on"),
    "data_envio_fornecedor": ("data_envio_fornecedor", "data_de_envio", "data_envio", "envio_fornecedor", "supplier_submission"),
    "data_encerramento": ("data_encerramento", "data_de_encerramento", "encerramento", "closing"),
    "situacao": ("situacao", "status"),
    "decisao_real": ("decisao_real", "decisao", "actual_decision"),
    "planilha_orcamento": ("planilha_orcamento", "planilha", "orcamento", "caminho_orcamento", "quote"),
    "pasta_anexos": ("pasta_anexos", "pasta_fotos", "pasta_fotos_documentos", "pasta", "caminho_fotos", "attachments_folder"),
    "anexos": ("anexos", "arquivos", "attachments"),
}  # fmt: skip
ALIASES = {alias: col for col, names in COLUMNS.items() for alias in names}

# Texto de ajuda de cada coluna (aba "Instruções" do modelo).
HELP: dict[str, str] = {
    "referencia": (
        "Opcional. Número do chamado no sistema de origem. Serve para achar o chamado depois e avisar se a "
        "mesma referência já foi importada."
    ),
    "esteira": "Obrigatório. SETA ou SISR.",
    "etapa": "Aprovação de Orçamento (padrão) ou Atestação do Serviço.",
    "tipo_manutencao": "Corretiva (padrão) ou Preventiva.",
    "categoria": "Obrigatório. Nome ou código da categoria (aba Listas).",
    "sintoma": "Obrigatório. Nome ou código do sintoma, da categoria escolhida (aba Listas).",
    "local": "Opcional. Nome ou código do local do chamado (aba Listas).",
    "impede_abertura": "Sim ou Não (padrão).",
    "descricao_problema": "Obrigatório. Descrição detalhada do problema, como quem abriu o chamado escreveu.",
    "descricao_solucao": "Opcional. O que o fornecedor propõe fazer (até 4.000 caracteres).",
    "agencia_nome": "Nome da agência. Informe o nome, o número do ponto ou os dois.",
    "agencia_codigo": "Número do ponto, de 0 a 9999.",
    "fornecedor": "Opcional. Razão social; em branco, vem da planilha de orçamento.",
    "cnpj_fornecedor": "Opcional.",
    "data_abertura": "Recomendado. Data de abertura (dd/mm/aaaa). O backtest roda nesta ordem; em branco vira a data de hoje.",
    "data_envio_fornecedor": (
        "Opcional. Data em que o fornecedor enviou orçamento e fotos; em branco, a data de abertura. Define "
        "quais fotos de outros chamados são mais antigas (reaproveitamento)."
    ),
    "data_encerramento": (
        "Opcional. Quando o chamado foi encerrado. No backtest, diz se ele estava aberto quando outro "
        "chamado da agência foi aberto."
    ),
    "situacao": (
        "Opcional. Situação de hoje (aberto, em execução, aprovado, encerrado, pago…). Em branco: encerrado "
        "se houver data de encerramento; senão, em análise."
    ),
    "decisao_real": (
        "Opcional. O que foi decidido de fato (Aprovar, Aprovar com ressalvas, Devolver, Análise "
        "detalhada…). O backtest compara o Atest.AI com ela."
    ),
    "planilha_orcamento": "Caminho do Excel de orçamento (.xlsx), absoluto ou relativo à pasta do lote. Em branco: o único Excel da pasta de anexos.",
    "pasta_anexos": "Opcional. Caminho da pasta com as fotos e documentos (JPG, PNG, WEBP, PDF). Sem fotos, o chamado é importado com aviso.",
    "anexos": "Opcional. Arquivos avulsos (fotos e PDFs), separados por ponto e vírgula.",
}  # fmt: skip

STATUS_ALIASES = {norm(v): k for k, v in STATUS_PT.items()} | {k: k for k in STATUS_PT} | {
    "encerrado": "closed", "fechado": "closed", "concluido": "completed", "em_andamento": "in_progress",
    "em_analise": "forwarded_to_backoffice",
}  # fmt: skip


@dataclass
class ManifestRow:
    """Linha do manifesto: número da linha na planilha e valores pelas colunas canônicas."""

    line: int
    values: dict[str, Any]

    def text(self, col: str) -> str:
        v = self.values.get(col)
        if v is None:
            return ""
        if isinstance(v, float) and v.is_integer():
            v = int(v)  # número do ponto 418.0 → "418"
        if isinstance(v, datetime):
            v = v.date()
        return str(v).strip()


def read_manifest(path: Path) -> tuple[list[ManifestRow], list[str]]:
    """Lê o manifesto (Excel: aba "Chamados" ou a primeira; ou CSV com ";" ou ",").

    Returns:
        (linhas não vazias, colunas do cabeçalho não reconhecidas).

    Raises:
        TicketInputError: arquivo ilegível, sem cabeçalho reconhecível ou grande demais.
    """
    suffix = path.suffix.lower()
    try:
        if suffix in SPREADSHEET_TYPES:
            wb = load_workbook(path, read_only=True, data_only=True)
            ws = wb["Chamados"] if "Chamados" in wb.sheetnames else wb.worksheets[0]
            table = [list(r) for r in ws.iter_rows(values_only=True)]
            wb.close()
        elif suffix in (".csv", ".txt"):
            raw = path.read_bytes()
            text = raw.decode("utf-8-sig") if _is_utf8(raw) else raw.decode("cp1252")
            dialect = ";" if text.split("\n", 1)[0].count(";") >= text.split("\n", 1)[0].count(",") else ","
            table = [list(r) for r in csv.reader(io.StringIO(text), delimiter=dialect)]
        else:
            raise TicketInputError("O manifesto precisa ser Excel (.xlsx) ou CSV.")
    except TicketInputError:
        raise
    except Exception as e:  # noqa: BLE001 — arquivo corrompido: a mensagem vai para a tela
        raise TicketInputError(f"Não consegui ler o manifesto: {e}") from e
    # cabeçalho: a primeira linha com pelo menos duas colunas reconhecidas
    head_at = next((i for i, r in enumerate(table[:10]) if sum(norm(c) in ALIASES for c in r if c) >= 2), None)
    if head_at is None:
        raise TicketInputError(
            "Não achei o cabeçalho do manifesto (ex.: esteira, categoria, sintoma, descricao_problema, planilha_orcamento). "
            "Baixe o modelo do lote."
        )
    header = [ALIASES.get(norm(c)) if c else None for c in table[head_at]]
    unknown = [str(c) for c, h in zip(table[head_at], header, strict=True) if c and h is None]
    rows = []
    for i, r in enumerate(table[head_at + 1 :], start=head_at + 2):
        values = {h: v for h, v in zip(header, r, strict=False) if h and v not in (None, "")}
        if any(str(v).strip() for v in values.values()):
            rows.append(ManifestRow(i, values))
    if len(rows) > MAX_ROWS:
        raise TicketInputError(f"O manifesto tem {len(rows)} linhas; o limite por lote é {MAX_ROWS}.")
    return rows, unknown


def _is_utf8(raw: bytes) -> bool:
    try:
        raw.decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False


def parse_date(v: Any) -> date | None:
    """Data do Excel (data, número de série) ou texto dd/mm/aaaa, aaaa-mm-dd, dd-mm-aaaa; vazio = None.

    Raises:
        ValueError: texto que não é data.
    """
    if v is None or v == "":
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    if isinstance(v, int | float):
        return date(1899, 12, 30) + timedelta(days=int(v))
    text = str(v).strip().split(" ")[0]
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y", "%d/%m/%y", "%d.%m.%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"data '{v}' inválida: use dd/mm/aaaa")


def parse_bool(v: str) -> bool:
    n = norm(v)
    if n in ("", "nao", "n", "false", "0", "no"):
        return False
    if n in ("sim", "s", "true", "1", "x", "yes"):
        return True
    raise ValueError(f"'{v}' não é Sim/Não")


def parse_decision(v: str) -> Recommendation | None:
    n = norm(v)
    if not n:
        return None
    for r in Recommendation:
        if n in (r.value, norm(r.label)):
            return r
    rules = [
        ("checklist", Recommendation.CHECKLIST_RETURNED),
        ("trava", Recommendation.RETURN_LOCKED),
        ("ressalva", Recommendation.APPROVE_WITH_CAVEATS),
        ("detalhad", Recommendation.DETAILED_REVIEW),
        ("devolv", Recommendation.RETURN_TO_SUPPLIER),
        ("recus", Recommendation.RETURN_TO_SUPPLIER),
        ("reprov", Recommendation.RETURN_TO_SUPPLIER),
        ("aprov", Recommendation.APPROVE),
    ]
    for key, rec in rules:
        if key in n:
            return rec
    raise ValueError(f"decisão real '{v}' não reconhecida (use Aprovar, Aprovar com ressalvas, Devolver ou Análise detalhada)")


def _match_entry(entries: list[CatalogEntry], text: str) -> CatalogEntry | None:
    n = norm(text)
    active = [e for e in entries if e.enabled]
    return next((e for e in active if e.value == text.strip()), None) or next(
        (e for e in active if n in (norm(e.value), norm(e.label))), None
    )


def row_to_form(row: ManifestRow, catalog: Catalog, batch: str) -> TicketForm:
    """Linha do manifesto → dados do chamado (nomes do cadastro viram códigos; textos livres viram enums).

    Raises:
        TicketInputError: com todos os problemas da linha, separados por "; ".
    """
    problems: list[str] = []
    t = row.text

    def need(col: str, label: str) -> str:
        v = t(col)
        if not v:
            problems.append(f"{label} em branco")
        return v

    ws_text = need("esteira", "esteira").upper()
    workstream = None
    if ws_text:
        try:
            workstream = Workstream(ws_text)
        except ValueError:
            problems.append(f"esteira '{ws_text}' inválida (SETA ou SISR)")
    moment = Moment.EXECUTION if any(k in norm(t("etapa")) for k in ("ates", "exec")) else Moment.QUOTE
    maintenance = MaintenanceType.PREVENTIVE if "prevent" in norm(t("tipo_manutencao")) else MaintenanceType.CORRECTIVE

    category = symptom = environment = ""
    cat_text, sym_text = need("categoria", "categoria"), need("sintoma", "sintoma")
    if cat_text:
        cats = [e for e in catalog.categories if not workstream or not e.workstreams or workstream in e.workstreams]
        cat = _match_entry(cats, cat_text)
        if cat is None:
            problems.append(f"categoria '{cat_text}' não cadastrada{f' na esteira {workstream.value}' if workstream else ''}")
        else:
            category = cat.value
            if sym_text:
                syms = [e for e in catalog.symptoms if not e.categories or cat.value in e.categories]
                sym = _match_entry(syms, sym_text)
                if sym is None:
                    problems.append(f"sintoma '{sym_text}' não vale para a categoria {cat.label}")
                else:
                    symptom = sym.value
    if loc_text := t("local"):
        locs = [e for e in catalog.locations if not workstream or not e.workstreams or workstream in e.workstreams]
        loc = _match_entry(locs, loc_text)
        if loc is None:
            problems.append(f"local '{loc_text}' não cadastrado")
        else:
            environment = loc.value
    scope = need("descricao_problema", "descrição do problema")
    if scope and len(scope) < 3:
        problems.append("descrição do problema curta demais")
    if not t("agencia_nome") and not t("agencia_codigo"):
        problems.append("informe o nome da agência ou o número do ponto")

    dates: dict[str, date | None] = {}
    for col, label in (("data_abertura", "abertura"), ("data_envio_fornecedor", "envio"), ("data_encerramento", "encerramento")):
        try:
            dates[col] = parse_date(row.values.get(col))
        except ValueError as e:
            problems.append(f"{label}: {e}")
            dates[col] = None
    opened, closed = dates["data_abertura"], dates["data_encerramento"]
    if opened and closed and closed < opened:
        problems.append("data de encerramento anterior à abertura")
    try:
        blocks = parse_bool(t("impede_abertura"))
    except ValueError as e:
        problems.append(f"impede abertura: {e}")
        blocks = False
    try:
        decision = parse_decision(t("decisao_real"))
    except ValueError as e:
        problems.append(str(e))
        decision = None
    status_text = t("situacao")
    status = STATUS_ALIASES.get(norm(status_text), norm(status_text)) if status_text else ""
    if len(t("descricao_solucao")) > 4000:
        problems.append("descrição da solução passa de 4.000 caracteres")
    if problems or workstream is None:
        raise TicketInputError("; ".join(problems))
    return TicketForm(
        workstream=workstream,
        category=category,
        symptom=symptom,
        maintenance_type=maintenance,
        moment=moment,
        scope=scope,
        branch_name=t("agencia_nome")[:120],
        branch_code=t("agencia_codigo"),
        environment=environment,
        supplier_name=t("fornecedor"),
        supplier_cnpj=t("cnpj_fornecedor"),
        opened_on=opened,
        submitted_on=dates["data_envio_fornecedor"],
        closed_on=closed,
        status=status,
        blocks_opening=blocks,
        solution_description=t("descricao_solucao"),
        import_batch=batch,
        external_ref=t("referencia")[:80],
        actual_decision=decision,
    )


# ============================================================================ arquivos do lote
def _parts(path: str) -> list[str]:
    """Caminho → partes minúsculas, sem unidade ("C:"), "." e barras repetidas (aceita \\ e /)."""
    parts = [p for p in re.split(r"[\\/]+", path.strip().strip('"').lower()) if p and p != "."]
    return parts[1:] if parts and re.fullmatch(r"[a-z]:", parts[0]) else parts


def _suffix_match(a: list[str], b: list[str]) -> bool:
    """Um caminho termina com o outro, parte a parte (ex.: lote/0001/orc.xlsx × C:/x/lote/0001/orc.xlsx)."""
    n = min(len(a), len(b))
    return n > 0 and a[-n:] == b[-n:]


@dataclass
class FileResolver:
    """Acha os arquivos que o manifesto cita: entre os enviados pelo navegador e, se permitido, no disco do servidor.

    Attributes:
        uploads: caminho relativo enviado pelo navegador → arquivo na área temporária.
        base_dir: pasta base para caminhos relativos no disco do servidor (None = só caminhos absolutos).
        allow_local: aceita caminhos do disco do servidor ([panel] import_local_paths).
        roots: se não vazio, caminhos do disco só valem dentro destas pastas ([panel] import_roots).
    """

    uploads: dict[str, Path] = field(default_factory=dict)
    base_dir: Path | None = None
    allow_local: bool = True
    roots: list[Path] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._parts = {rel: _parts(rel) for rel in self.uploads}

    # ------------------------------------------------------------------ disco do servidor
    def _local(self, raw: str) -> Path | None:
        if not self.allow_local:
            return None
        p = Path(raw.strip().strip('"')).expanduser()
        if not p.is_absolute():
            if self.base_dir is None:
                return None
            p = self.base_dir / p
        p = p.resolve()
        if self.roots and not any(p.is_relative_to(r.resolve()) for r in self.roots):
            raise TicketInputError(f"'{raw}' está fora das pastas permitidas para importação ([panel] import_roots).")
        return p

    def _not_found(self, raw: str, what: str) -> TicketInputError:
        where = "entre os arquivos enviados"
        if self.allow_local:
            where += " nem no disco do servidor" + ("" if self.base_dir or Path(raw).is_absolute() else " (caminho relativo sem pasta base)")
        return TicketInputError(f"{what} '{raw}' não encontrado {where}.")

    # ------------------------------------------------------------------ busca
    def file(self, raw: str) -> Path:
        """Arquivo citado no manifesto.

        Raises:
            TicketInputError: não encontrado ou ambíguo (mesmo nome em pastas diferentes).
        """
        want = _parts(raw)
        hits = [rel for rel, parts in self._parts.items() if _suffix_match(want, parts)]
        if len(hits) > 1:  # vários enviados casam: fica o que casa com mais partes do caminho, se for único
            best = max(min(len(want), len(self._parts[h])) for h in hits)
            hits = [h for h in hits if min(len(want), len(self._parts[h])) == best]
            if len(hits) > 1:
                raise TicketInputError(f"'{raw}' é ambíguo: casa com {', '.join(hits[:3])}. Use o caminho com a pasta.")
        if hits:
            return self.uploads[hits[0]]
        local = self._local(raw)
        if local is not None and local.is_file():
            return local
        raise self._not_found(raw, "Arquivo")

    def folder(self, raw: str) -> list[Path]:
        """Arquivos de uma pasta citada no manifesto (só os do primeiro nível, em ordem de nome).

        Raises:
            TicketInputError: pasta não encontrada ou ambígua.
        """
        want = _parts(raw)
        dirs: dict[tuple[str, ...], list[str]] = {}
        for rel, parts in self._parts.items():
            if len(parts) > 1 and _suffix_match(want, parts[:-1]):
                dirs.setdefault(tuple(parts[:-1]), []).append(rel)
        if len(dirs) > 1:
            best = max(min(len(want), len(d)) for d in dirs)
            dirs = {d: v for d, v in dirs.items() if min(len(want), len(d)) == best}
            if len(dirs) > 1:
                raise TicketInputError(f"Pasta '{raw}' é ambígua: casa com {len(dirs)} pastas enviadas. Use o caminho completo.")
        if dirs:
            rels = next(iter(dirs.values()))
            return [self.uploads[r] for r in sorted(rels, key=lambda r: _parts(r)[-1])]
        local = self._local(raw)
        if local is not None and local.is_dir():
            return sorted((p for p in local.iterdir() if p.is_file()), key=lambda p: p.name.lower())
        raise self._not_found(raw, "Pasta")


# ============================================================================ prévia e importação
class ImportRow(BaseModel):
    """Resultado de uma linha do manifesto na prévia ou na importação."""

    line: int
    ref: str = ""
    ok: bool = False
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    ticket_id: str | None = Field(None, description="id criado (só depois de importar)")
    workstream: str = ""
    category_label: str = ""
    symptom_label: str = ""
    branch: str = ""
    supplier: str = ""
    opened_on: date | None = None
    closed_on: date | None = None
    quote_file: str = ""
    quote_total: float | None = None
    n_items: int = 0
    n_photos: int = 0
    n_documents: int = 0
    actual_decision: Recommendation | None = None


class ImportReport(BaseModel):
    """Prévia ou resultado de uma importação em lote."""

    token: str
    batch: str
    committed: bool = False
    rows: list[ImportRow] = Field(default_factory=list)
    unknown_columns: list[str] = Field(default_factory=list)
    uploaded_files: int = 0
    created: list[str] = Field(default_factory=list)

    @property
    def valid(self) -> int:
        return sum(r.ok for r in self.rows)


@dataclass
class PlannedTicket:
    """Linha válida pronta para gravar."""

    row: ImportRow
    form: TicketForm
    spreadsheet: Path
    attachments: list[Path]


class BatchImporter:
    """Valida (prévia) e grava (importação) os chamados de um manifesto."""

    def __init__(self, writer: TicketWriter):
        self.writer = writer

    def plan(
        self, rows: list[ManifestRow], resolver: FileResolver, batch: str, token: str = ""
    ) -> tuple[ImportReport, list[PlannedTicket]]:
        """Valida cada linha sem gravar nada: dados, cadastro, arquivos e orçamento.

        Returns:
            O relatório (uma linha por linha do manifesto) e as linhas válidas prontas para `commit`.
        """
        report = ImportReport(token=token, batch=batch, uploaded_files=len(resolver.uploads))
        planned: list[PlannedTicket] = []
        known = self._known_refs()
        seen: dict[str, int] = {}
        for mrow in rows:
            out = ImportRow(line=mrow.line, ref=mrow.text("referencia"))
            report.rows.append(out)
            try:
                form = row_to_form(mrow, self.writer.catalog, batch)
                out.workstream = form.workstream.value
                out.category_label = self.writer.catalog.label("categories", form.category)
                out.symptom_label = self.writer.catalog.label("symptoms", form.symptom)
                out.opened_on, out.closed_on, out.actual_decision = form.opened_on, form.closed_on, form.actual_decision
                out.branch = self.writer.branch(form).label
                spreadsheet, attachments, notes = self._files(mrow, resolver)
                out.warnings += notes
                out.quote_file = spreadsheet.name
                ticket, quote = self.writer.build(form, "00000000", spreadsheet, attachments)
            except TicketInputError as e:
                out.errors.append(str(e))
                continue
            out.ok = True
            out.supplier = ticket.supplier.name
            out.quote_total, out.n_items = quote.total_value, len(quote.items)
            out.n_photos = sum(ATTACHMENT_TYPES[p.suffix.lower()].startswith("image/") for p in attachments)
            out.n_documents = len(attachments) - out.n_photos
            if not out.n_photos:
                out.warnings.append("sem fotos: a análise não vai conseguir confirmar os itens do orçamento")
            if form.opened_on is None:
                out.warnings.append("sem data de abertura: fica a data de hoje (o backtest cronológico perde o sentido)")
            if not quote.items:
                out.warnings.append("orçamento sem itens")
            if out.ref:
                if out.ref in known:
                    out.warnings.append(f"referência já importada no chamado {known[out.ref]}")
                if out.ref in seen:
                    out.warnings.append(f"referência repetida no manifesto (linha {seen[out.ref]})")
                seen.setdefault(out.ref, mrow.line)
            planned.append(PlannedTicket(out, form, spreadsheet, attachments))
        return report, planned

    def commit(self, report: ImportReport, planned: list[PlannedTicket]) -> ImportReport:
        """Grava os chamados válidos, com ids em ordem de abertura (mesma data: ordem do manifesto)."""
        order = sorted(planned, key=lambda p: (p.form.opened_on or date.today(), p.row.line))
        with self.writer.ids_lock:
            ids = self.writer.allocate_ids(len(order))
            for tid, p in zip(ids, order, strict=True):
                try:
                    ticket, _ = self.writer.build(p.form, tid, p.spreadsheet, p.attachments)
                    self.writer.write(ticket, p.spreadsheet, p.attachments)
                except (TicketInputError, OSError) as e:
                    p.row.ok = False
                    p.row.errors.append(f"não gravado: {e}")
                    continue
                p.row.ticket_id = tid
                report.created.append(tid)
        report.committed = True
        return report

    def _files(self, row: ManifestRow, resolver: FileResolver) -> tuple[Path, list[Path], list[str]]:
        """Orçamento e anexos da linha (+ avisos sobre arquivos ignorados)."""
        notes: list[str] = []
        folder_files: list[Path] = []
        if folder := row.text("pasta_anexos"):
            folder_files = resolver.folder(folder)
        quote_raw = row.text("planilha_orcamento")
        if quote_raw:
            spreadsheet = resolver.file(quote_raw)
        else:
            sheets = [p for p in folder_files if p.suffix.lower() in SPREADSHEET_TYPES and not p.name.startswith("~$")]
            if not sheets:
                raise TicketInputError("informe a planilha de orçamento (coluna planilha_orcamento ou um Excel na pasta de anexos)")
            if len(sheets) > 1:
                raise TicketInputError(
                    f"a pasta de anexos tem {len(sheets)} planilhas ({', '.join(p.name for p in sheets[:3])}): "
                    "diga qual é o orçamento na coluna planilha_orcamento"
                )
            spreadsheet = sheets[0]
        attachments: list[Path] = []
        ignored: list[str] = []
        for p in folder_files:
            if p == spreadsheet or p.name.startswith(("~$", ".")):
                continue
            if p.suffix.lower() in ATTACHMENT_TYPES:
                attachments.append(p)
            elif p.suffix.lower() not in SPREADSHEET_TYPES:
                ignored.append(p.name)
        for raw in re.split(r"[;|\n]+", row.text("anexos")):
            if raw.strip():
                p = resolver.file(raw)
                if p.suffix.lower() not in ATTACHMENT_TYPES:
                    raise TicketInputError(f"anexo '{p.name}' não suportado: envie JPG, PNG, WEBP ou PDF")
                attachments.append(p)
        unique: dict[str, Path] = {}
        for p in attachments:
            if p.name.lower() in unique and unique[p.name.lower()] != p:
                raise TicketInputError(f"dois anexos com o nome {p.name}: renomeie um deles")
            unique[p.name.lower()] = p
        if ignored:
            notes.append(f"{len(ignored)} arquivo(s) de tipo não suportado ignorado(s): {', '.join(ignored[:3])}{'…' if len(ignored) > 3 else ''}")
        return spreadsheet, list(unique.values()), notes

    def _known_refs(self) -> dict[str, str]:
        """Referência externa → id, dos chamados já gravados (para avisar reimportação)."""
        out: dict[str, str] = {}
        tickets_dir = self.writer.cfg.tickets_dir
        if not tickets_dir.exists():
            return out
        for p in tickets_dir.iterdir():
            f = p / "ticket.json"
            if p.name.startswith(self.writer.cfg.paths.upload_id_prefix) and f.exists():
                try:
                    ref = json.loads(f.read_text(encoding="utf-8")).get("external_ref") or ""
                except (OSError, ValueError):
                    continue
                if ref:
                    out[ref] = p.name
        return out


# ============================================================================ área temporária
class ImportStaging:
    """Área temporária de uma importação: manifesto, arquivos enviados pelo navegador e opções (prévia → importação).

    Cada importação é uma pasta <cache>/imports/<token>/ com meta.json, o manifesto e files/ (arquivos enviados, com o
    caminho relativo preservado). Áreas com mais de um dia são apagadas ao criar uma nova.
    """

    def __init__(self, root: Path):
        self.root = Path(root)

    def create(self, manifest_name: str, manifest: bytes, *, base_dir: str, batch: str) -> str:
        self._cleanup()
        token = uuid.uuid4().hex[:16]
        folder = self.root / token
        (folder / "files").mkdir(parents=True)
        name = Path(manifest_name or "manifesto.xlsx").name
        (folder / f"manifest{Path(name).suffix.lower()}").write_bytes(manifest)
        meta = {"base_dir": base_dir.strip(), "batch": batch.strip(), "manifest_name": name, "created": time.time()}
        (folder / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        return token

    def folder(self, token: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{16}", token) or not (self.root / token / "meta.json").exists():
            raise TicketInputError("Importação não encontrada ou expirada: envie o manifesto de novo.")
        return self.root / token

    def meta(self, token: str) -> dict[str, Any]:
        return json.loads((self.folder(token) / "meta.json").read_text(encoding="utf-8"))

    def manifest(self, token: str) -> Path:
        return next(p for p in self.folder(token).iterdir() if p.name.startswith("manifest."))

    def add_file(self, token: str, rel_path: str, data: bytes) -> None:
        """Guarda um arquivo enviado com o caminho relativo dele (sem sair da área temporária)."""
        parts = [p for p in re.split(r"[\\/]+", rel_path) if p and p not in (".", "..")]
        if not parts:
            raise TicketInputError(f"Caminho de arquivo inválido: '{rel_path}'.")
        target = (self.folder(token) / "files").joinpath(*parts)
        if not target.resolve().is_relative_to((self.folder(token) / "files").resolve()):
            raise TicketInputError(f"Caminho de arquivo inválido: '{rel_path}'.")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def uploads(self, token: str) -> dict[str, Path]:
        base = self.folder(token) / "files"
        return {p.relative_to(base).as_posix(): p for p in base.rglob("*") if p.is_file()}

    def drop(self, token: str) -> None:
        shutil.rmtree(self.folder(token), ignore_errors=True)

    def _cleanup(self) -> None:
        if not self.root.exists():
            return
        limit = time.time() - STAGING_TTL.total_seconds()
        for p in self.root.iterdir():
            if p.is_dir() and p.stat().st_mtime < limit:
                shutil.rmtree(p, ignore_errors=True)


# ============================================================================ modelo do manifesto
TEMPLATE_COLUMNS = [
    "referencia", "esteira", "etapa", "tipo_manutencao", "categoria", "sintoma", "local", "impede_abertura",
    "descricao_problema", "descricao_solucao", "agencia_nome", "agencia_codigo", "fornecedor", "data_abertura",
    "data_envio_fornecedor", "data_encerramento", "situacao", "decisao_real", "planilha_orcamento", "pasta_anexos", "anexos",
]  # fmt: skip


def manifest_template(catalog: Catalog) -> bytes:
    """Modelo do manifesto: aba Chamados (cabeçalho + 2 exemplos), Instruções (cada coluna) e Listas (cadastro ativo)."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Chamados"
    ws.append(TEMPLATE_COLUMNS)
    cats = [e for e in catalog.categories if e.enabled]
    cat = cats[0] if cats else None
    sym = next((e for e in catalog.symptoms if e.enabled and (not cat or not e.categories or cat.value in e.categories)), None)
    example = {
        "referencia": "SF-000123", "esteira": (cat.workstreams[0].value if cat and cat.workstreams else "SETA"),
        "etapa": "Aprovação de Orçamento", "tipo_manutencao": "Corretiva", "categoria": cat.label if cat else "",
        "sintoma": sym.label if sym else "", "impede_abertura": "Não",
        "descricao_problema": "Ar-condicionado da sala de reunião pingando água no piso.",
        "agencia_nome": "Ag. Centro", "agencia_codigo": "0418", "data_abertura": "15/09/2026",
        "planilha_orcamento": "lote/SF-000123/orcamento.xlsx", "pasta_anexos": "lote/SF-000123",
    }  # fmt: skip
    ws.append([example.get(c, "") for c in TEMPLATE_COLUMNS])
    second = example | {
        "referencia": "SF-000140", "data_abertura": "22/09/2026", "data_encerramento": "05/10/2026",
        "situacao": "encerrado", "decisao_real": "Devolver", "planilha_orcamento": "",
        "pasta_anexos": "lote/SF-000140",
        "descricao_problema": "Ar-condicionado voltou a pingar na sala de reunião.",
    }  # fmt: skip
    ws.append([second.get(c, "") for c in TEMPLATE_COLUMNS])
    for i, c in enumerate(TEMPLATE_COLUMNS):
        ws.column_dimensions[ws.cell(1, i + 1).column_letter].width = max(14, min(42, len(c) + 6))
    lists = [
        ("esteira", '"SETA,SISR"'), ("etapa", '"Aprovação de Orçamento,Atestação do Serviço"'),
        ("tipo_manutencao", '"Corretiva,Preventiva"'), ("impede_abertura", '"Sim,Não"'),
        ("decisao_real", '"Aprovar,Aprovar com ressalvas,Devolver,Análise detalhada"'),
    ]  # fmt: skip
    for col, formula in lists:
        letter = ws.cell(1, TEMPLATE_COLUMNS.index(col) + 1).column_letter
        dv = DataValidation(type="list", formula1=formula, allow_blank=True)
        ws.add_data_validation(dv)
        dv.add(f"{letter}2:{letter}{MAX_ROWS + 1}")
    ws.freeze_panes = "A2"

    wi = wb.create_sheet("Instruções")
    wi.append(["Coluna", "O que preencher"])
    for c in TEMPLATE_COLUMNS:
        wi.append([c, HELP.get(c, "")])
    wi.append([])
    wi.append(["Caminhos", "Escolha no painel a pasta raiz do lote (os arquivos são enviados pelo navegador) e use caminhos relativos a ela, "
               "ou informe caminhos absolutos/relativos da máquina onde o servidor do Atest.AI roda."])  # fmt: skip
    wi.column_dimensions["A"].width, wi.column_dimensions["B"].width = 24, 120

    wl = wb.create_sheet("Listas")
    wl.append(["tipo", "código", "nome", "esteiras", "categorias"])
    for kind, entries in (("categoria", catalog.categories), ("sintoma", catalog.symptoms), ("local", catalog.locations)):
        for e in entries:
            if e.enabled:
                wl.append([kind, e.value, e.label, ", ".join(w.value for w in e.workstreams), ", ".join(e.categories)])
    for col, w in zip("ABCDE", (12, 28, 40, 14, 50), strict=True):
        wl.column_dimensions[col].width = w
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
