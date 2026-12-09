"""API do painel web (FastAPI). Também serve o front-end compilado (panel/dist).

Chamados      GET /api/tickets · GET /api/tickets/{id} · GET /api/tickets/{id}/attachments/{name}
              POST /api/tickets (upload) · DELETE /api/tickets/{id} (só enviados pelo painel)
              Lote: GET /api/imports/template · POST /api/imports · POST /api/imports/{token}/files ·
              POST /api/imports/{token}/plan · POST /api/imports/{token}/commit · DELETE /api/imports/{token}
              GET /api/tickets/{id}/history · GET /api/tickets/{id}/reuse · GET /api/spreadsheet-template
Execuções     POST /api/runs · GET /api/runs · GET /api/runs/{id} · POST /api/runs/{id}/stop · POST /api/runs/{id}/resume
Backtest      GET /api/backtests · GET /api/runs/{id}/backtest (POST /api/runs com "backtest")
              GET /api/runs/{id}/backtest/export?format=xlsx|json · GET /api/runs/{id}/backtest/compare/{outra}
Pareceres     GET /api/assessments/{id} · GET|POST /api/assessments/{id}/feedback
              GET /api/assessments/{id}/findings/feedback · POST /api/assessments/{id}/findings/{posição}/feedback
Operação      GET /api/config · GET /api/metrics
Portal        POST /api/admin/login · GET /api/admin/overview · PUT /api/admin/config/{seção} · usuários, histórico e limpeza de análises (com token)
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import tempfile
import threading
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Literal

from fastapi import FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from PIL import Image
from pydantic import BaseModel, Field

from . import providers
from .admin import SECTIONS, AdminError, AdminStore, catalog_usage
from .attachments import (
    compute_hashes,
    detail_level,
    distance,
    exif_date,
    hashes_with_crops,
)
from .backtest import (
    BacktestComparison,
    BacktestOptions,
    BacktestReport,
    BacktestReporter,
    RunMeta,
)
from .backtest import compare as compare_backtests
from .backtest_export import to_json, to_xlsx
from .batch import BatchRunner, ComponentFactory, new_run_id
from .config import (
    KEY_ENV_VAR,
    ROOT,
    BatchMode,
    Mode,
    Settings,
    UiSettings,
    has_credentials,
    missing_keys,
    used_providers,
)
from .contracts import Contract, ContractError, ContractStore, extract_contract
from .database import (
    Database,
    Feedback,
    FeedbackInput,
    FindingFeedback,
    FindingFeedbackInput,
)
from .demo_guide import DemoGuide, load_demo_guide
from .domain import (
    Assessment,
    Attachment,
    Branch,
    Catalog,
    LpuItem,
    MaintenanceType,
    Moment,
    Quote,
    Stage,
    Workstream,
)
from .evaluation import Evaluation, GroundTruthEvaluator, TicketComparison
from .formatting import error_message
from .llm import LlmSession, ProviderClient
from .observability import configure_logging, event
from .providers import ProviderError
from .related import status_label
from .repository import (
    QuoteError,
    References,
    list_tickets,
    load_ground_truth,
    load_ticket,
    read_ticket_quote,
)
from .scenarios import catalog as scenario_catalog
from .scenarios import tags_for
from .spreadsheet import spreadsheet_template
from .ticket_import import (
    BatchImporter,
    FileResolver,
    ImportReport,
    ImportStaging,
    TicketForm,
    TicketInputError,
    TicketWriter,
    manifest_template,
    read_manifest,
)
from .validation import DatasetCatalog

log = logging.getLogger(__name__)
DIST = ROOT / "panel" / "dist"


# ============================================================================ contratos
class Expected(BaseModel):
    """Gabarito resumido de um chamado, para comparação na tela."""

    recommendation: str
    score: int | None
    findings: list[str]
    optional: list[str]
    missing: list[str]


class LastAssessment(BaseModel):
    """Último parecer gravado do chamado (lista da Análise)."""

    assessment_id: int
    run_id: str | None
    generated_at: str
    recommendation: str
    score: int | None
    mode: str
    feedback: str | None
    duplicate_of: list[str] = Field(
        default_factory=list,
        description="chamados da mesma agência que o parecer apontou como possível duplicado",
    )


def flagged_related(raw: str | None) -> list[str]:
    """Ids dos chamados marcados como possível duplicado, a partir de `related.tickets` gravado no parecer (JSON)."""
    if not raw:
        return []
    try:
        return [t["ticket_id"] for t in json.loads(raw) if t.get("flagged")]
    except (ValueError, TypeError, KeyError):
        return []


class TicketSummary(BaseModel):
    """Linha da lista de chamados do painel."""

    ticket_id: str
    origin: str
    dataset: str
    workstream: str
    category: str
    category_label: str
    symptom: str
    symptom_label: str
    scope: str
    branch: str = Field(
        description="agência como aparece na tela: nome e código, ou só o que foi informado"
    )
    branch_code: str = ""
    branch_name: str = ""
    environment: str
    supplier: str
    blocks_opening: bool | None = None
    solution_description: str = ""
    quoted_value: float | None
    moment: str
    maintenance_type: str
    n_photos: int
    opened_at: date | None = None
    status: str = Field("", description="situação do chamado, em português")
    is_open: bool | None = Field(
        None, description="ainda aberto, pelas situações encerradas da régua"
    )
    closed_at: date | None = Field(None, description="data de encerramento, quando conhecida")
    import_batch: str = Field("", description="lote da importação em massa (vazio = enviado um a um ou do dataset)")
    external_ref: str = Field("", description="referência no sistema de origem")
    actual_decision: str | None = Field(None, description="decisão real informada na importação")
    expected: Expected | None
    last: LastAssessment | None
    tags: list[str] = (
        []
    )  # cenários de teste que o gabarito descreve (atest/scenarios.py)
    scenario: dict[str, str] | None = (
        None  # catálogo de cenários (0300…): id, título e o que testa
    )


class AttachmentInfo(BaseModel):
    """Anexo com a URL para abrir no painel."""

    index: int
    name: str
    content_type: str
    url: str
    is_image: bool


class TicketDetail(TicketSummary):
    """Chamado completo para a aba Entrada: dados, anexos, orçamento lido e histórico."""

    dates: dict[str, str | None]
    quote: Quote | None
    quote_error: str | None
    attachments: list[AttachmentInfo]


class PhotoFacts(BaseModel):
    """Metadados de uma foto: quando foi tirada (EXIF), quando foi enviada, tamanho e nível de detalhe."""

    file: str
    url: str
    taken_at: datetime | None = Field(
        None, description="data e hora do EXIF (DateTimeOriginal)"
    )
    uploaded_on: date | None = None
    size_bytes: int | None = None
    width: int | None = None
    height: int | None = None
    detail: float | None = None


class TicketFacts(BaseModel):
    """Dados de um chamado para comparar com outro (agência, fornecedor, datas, situação)."""

    ticket_id: str
    source: Literal["tickets", "history"]
    workstream: str
    category_label: str
    symptom_label: str
    scope: str
    branch_code: str
    branch_name: str
    branch_label: str = ""
    environment: str
    supplier_name: str
    supplier_cnpj: str
    quoted_value: float | None
    opening: date
    supplier_submission: date
    manager_review: date | None
    status: str
    n_photos: int
    last_recommendation: str | None = None
    last_score: int | None = None


class ReuseComparison(BaseModel):
    """Foto reaproveitada: o chamado atual, o chamado de origem, as duas fotos e a checagem de ordem no tempo."""

    current: TicketFacts
    current_photo: PhotoFacts
    origin: TicketFacts
    origin_photo: PhotoFacts
    distance: int | None = Field(
        None,
        description="phash + dhash (0 = idênticas), comparando também com recortes da original",
    )
    limit: int
    basis: Literal["exif", "mixed", "dates"] = Field(
        description="exif: data/hora das duas fotos; mixed: só uma tem EXIF; dates: só datas de envio"
    )
    origin_moment: datetime
    current_moment: datetime
    chronology_ok: bool = Field(
        description="a origem é anterior ou igual ao chamado atual"
    )
    gap_hours: float
    same_branch: bool = Field(
        description="mesma agência: pelo código quando os dois têm; senão, pelo nome"
    )
    same_supplier: bool


class RunRequest(BaseModel):
    """Pedido de execução vindo do painel (chamados escolhidos ou conjunto + amostra)."""

    tickets: list[str] = Field(
        default_factory=list, description="ids; ou use conjunto (+ amostra)"
    )
    dataset: str | None = Field(
        None, description="scenarios | validation | itau | casos | uploaded | all"
    )
    sample: int | None = Field(
        None, ge=1, description="amostra aleatória (reprodutível) do conjunto"
    )
    simulated_noise: float = Field(0.0, ge=0, le=0.6, description="só no modo simulado")
    label: str = ""
    mode: Mode = Mode.SIMULATED
    phase: int = Field(2, ge=1, le=2)
    batch_mode: BatchMode = BatchMode.SYNC
    main_model: str | None = None
    fast_model: str | None = None
    provider: str | None = Field(
        None,
        description="provedor escolhido no painel (um de panel.providers); sem ele, vale a configuração",
    )
    refresh: bool = Field(
        False,
        description="executa o agente de novo, sem reaproveitar respostas do modelo salvas no cache em disco",
    )
    backtest: BacktestOptions | None = Field(
        None,
        description="roda como backtest: ordem de abertura, base de comparação e situação na data",
    )


class TicketState(BaseModel):
    """Progresso de um chamado dentro de uma execução."""

    ticket_id: str
    opened_at: date | None = None
    status: Literal["queue", "running", "done", "error"] = "queue"
    stage: Stage | None = None
    completed_stages: list[Stage] = Field(default_factory=list)
    assessment: Assessment | None = None
    recommendation: str | None = None
    score: int | None = None
    comparison: TicketComparison | None = None
    error: str | None = None


class Run(BaseModel):
    """Execução em andamento ou concluída, como o painel acompanha."""

    id: str
    created_at: datetime
    completed_at: datetime | None = None
    status: Literal["running", "completed", "interrupted"] = Field(
        "running", description="interrupted: parou antes do fim (a pedido ou por falha); dá para retomar do checkpoint"
    )
    stopping: bool = Field(False, description="parada pedida: os chamados em andamento estão terminando")
    mode: Mode
    batch_mode: BatchMode
    phase: int
    models: dict[str, str]
    tickets: dict[str, TicketState]
    evaluation: Evaluation | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    cost_brl: float = 0.0
    api_batches: list[str] = Field(default_factory=list)
    output_folder: str | None = None
    label: str = ""
    signature: str = ""
    simulated_noise: float = 0.0
    has_validation: bool = False
    backtest: BacktestOptions | None = None


class Option(BaseModel):
    """Item do cadastro para os campos de escolha (categoria, sintoma, local)."""

    value: str
    label: str
    enabled: bool = True
    workstreams: list[str] = Field(
        default_factory=list,
        description="categoria: esteiras em que vale (vazio = todas)",
    )
    categories: list[str] = Field(
        default_factory=list,
        description="sintoma: categorias em que vale (vazio = todas)",
    )


def catalog_options(catalog: Catalog, kind: str) -> list[Option]:
    return [Option(**e.model_dump(mode="json")) for e in catalog.entries(kind)]


class LoginInput(BaseModel):
    username: str = Field(max_length=80)
    password: str = Field(max_length=200)


class SaveSectionInput(BaseModel):
    data: dict | None = None
    comment: str = Field("", max_length=500)


class NewUserInput(BaseModel):
    username: str = Field(max_length=40)
    password: str = Field(max_length=200)


class PasswordInput(BaseModel):
    current: str = Field(max_length=200)
    new: str = Field(max_length=200)


class DeleteAssessmentsInput(BaseModel):
    """Limpeza do histórico de análises: os pareceres escolhidos ou todos."""

    ids: list[int] = Field(default_factory=list, max_length=100_000)
    all: bool = Field(False, description="apaga todos os pareceres (ignora ids)")


# Suba quando o painel passar a depender de rotas ou campos novos da API (panel/src/api.ts: PANEL_API).
PANEL_API = 11
SectionName = Literal["rubric", "checklists", "catalog", "ui"]


class ProviderChoice(BaseModel):
    """Provedor do seletor do painel (config: [panel.providers]), com os modelos que ele preenche."""

    id: str
    label: str
    main: str = Field(description='"provedor:modelo" principal')
    fast: str
    available: bool = Field(description="há credencial no ambiente")
    credentials: list[str] = Field(
        default_factory=list,
        description="variáveis de ambiente que o provedor exige (só os nomes)",
    )


def provider_choices(cfg: Settings) -> list[ProviderChoice]:
    """Provedores do seletor: o de [models].main (sempre, primeiro, com os modelos de [models]) e os ativos de panel.providers."""
    default = cfg.llm.default_provider

    def full(m: str) -> str:
        return m if ":" in m else f"{default}:{m}"

    def choice(name: str, label: str, main: str, fast: str) -> ProviderChoice:
        return ProviderChoice(
            id=name,
            label=label or name,
            main=main,
            fast=fast,
            available=has_credentials(name),
            credentials=list(KEY_ENV_VAR.get(name, ())),
        )

    main, fast = full(cfg.models.main), full(cfg.models.fast)
    current = providers.split_model(main, default)[0]
    p = cfg.panel.providers.get(current)
    fast_same = providers.split_model(fast, default)[0] == current
    out = {
        current: choice(
            current,
            p.label if p else "",
            main,
            fast if fast_same else (p.fast if p else main),
        )
    }
    for name, p in cfg.panel.providers.items():
        if p.enabled and name not in out:
            out[name] = choice(name, p.label, p.main, p.fast)
    return list(out.values())


class ModelOption(BaseModel):
    """Modelo conhecido pela configuração: da tabela de preços ou já usado em models.*."""

    id: str = Field(
        description='"provedor:modelo", como vai para models.main / models.fast'
    )
    provider: str
    name: str
    input_price: float | None = Field(
        None, description="USD por milhão de tokens de entrada"
    )
    output_price: float | None = None
    detail: str = Field(
        "", description="complemento mostrado no painel, ex.: o backend da IARA"
    )
    text_only: bool = Field(
        False, description="não lê imagens: falha nas tarefas com fotos e anexos"
    )


class AppSettings(BaseModel):
    """Configuração exposta ao painel (modelos, provedores, chaves faltando, limites do portão)."""

    environment: str
    version: str
    api_available: bool
    main_model: str
    fast_model: str
    phase: int
    batch_mode: str
    rubric_version: str
    prompts_version: str
    usd_brl_rate: float
    categories: list[Option]
    symptoms: list[Option]
    locations: list[Option] = []
    # LPU de cada esteira (código, descrição, unidade, preço): o painel troca o código pelo nome nos textos
    lpu: dict[str, list[LpuItem]] = {}
    providers: list[str]
    missing_keys: list[str]
    signature: str
    validation: dict
    rubric: dict = (
        {}
    )  # pesos, descontos por severidade, faixas e confiança: o painel explica o score com eles
    models: list[ModelOption] = (
        []
    )  # sugestões para os campos de modelo (a pessoa pode digitar outro)
    keyed_providers: list[str] = (
        []
    )  # provedores com chave de API no ambiente (só os nomes, nunca a chave)
    provider_choices: list[ProviderChoice] = (
        []
    )  # seletor de provedor do painel (o primeiro é o da configuração)
    panel_api: int = (
        PANEL_API  # revisão do contrato com o painel: front-end mais novo que o servidor avisa para reiniciar
    )
    import_local_paths: bool = True  # lote: o manifesto pode citar caminhos do disco do servidor
    ui: UiSettings = UiSettings()  # o que o painel mostra ([ui] do ambiente + ajustes do portal)


class Dataset(BaseModel):
    """Conjunto de chamados disponível (cenários de teste, validação, Itaú, casos do Salesforce, enviados)."""

    name: str
    label: str
    n: int


# ============================================================================ execuções em segundo plano
class RunManager:
    """Dispara execuções em segundo plano e guarda o progresso em memória (com fallback para o banco)."""

    def __init__(self, cfg_base: Settings, database: Database):
        self.cfg_base = cfg_base
        self.database = database
        self.runs: dict[str, Run] = {}
        self.stops: dict[str, threading.Event] = {}
        self.lock = threading.Lock()
        # Execuções que estavam rodando quando o servidor parou: ficam interrompidas, prontas para retomar.
        if database is not None:
            database.interrupt_orphan_runs()

    def resolve_ids(self, request: RunRequest) -> list[str]:
        """Chamados da execução: os escolhidos na tela ou uma amostra reprodutível de um conjunto."""
        if request.tickets:
            return request.tickets
        catalog = DatasetCatalog(self.cfg_base)
        ids = catalog.sample(catalog.ids(request.dataset or "all"), request.sample)
        if not ids:
            raise HTTPException(422, "Nenhum chamado no conjunto escolhido.")
        return ids

    def run_settings(self, request: RunRequest) -> Settings:
        """Configuração da execução: a base com modo, fase, envio, provedor e modelos escolhidos no painel."""
        base = self.cfg_base
        overrides: dict = {
            "validation.simulated_noise": (
                request.simulated_noise if request.mode == Mode.SIMULATED else 0.0
            ),
            "execution.mode": request.mode,
            "pipeline.phase": request.phase,
            "batch.kind": request.batch_mode,
            "models.main": request.main_model or base.models.main,
            "models.fast": request.fast_model or base.models.fast,
            "llm.refresh_cache": request.refresh,
        }
        if request.provider:
            choice = next(
                (c for c in provider_choices(base) if c.id == request.provider), None
            )
            if choice is None:
                raise HTTPException(
                    422,
                    f"Provedor '{request.provider}' não está em panel.providers (config/settings.toml).",
                )
            overrides["models.main"] = request.main_model or choice.main
            overrides["models.fast"] = request.fast_model or choice.fast

            # tarefas e contingência configuradas para outro provedor não valem quando a pessoa escolhe um provedor
            def same(m: str) -> bool:
                return (
                    providers.split_model(m, base.llm.default_provider)[0] == choice.id
                )

            overrides["models.tasks"] = {
                k: m for k, m in base.models.tasks.items() if same(m)
            }
            overrides["models.fallback"] = {
                k: m for k, m in base.models.fallback.items() if same(m)
            }
        cfg = base.with_overrides(**overrides)
        if cfg.execution.mode == Mode.API and (missing := missing_keys(cfg)):
            raise HTTPException(
                400,
                f"Modo API sem credencial para: {', '.join(missing)}. Preencha config/.secrets.toml ou as variáveis de ambiente.",
            )
        return cfg

    def start(self, request: RunRequest) -> Run:
        """Valida o pedido, cria a execução e roda em uma thread; devolve o estado inicial."""
        ids = self.resolve_ids(request)
        cfg = self.run_settings(request)
        batch_mode = request.batch_mode if request.mode == Mode.API else BatchMode.SYNC
        ex = Run(
            id=new_run_id(),
            created_at=datetime.now(),
            mode=request.mode,
            batch_mode=batch_mode,
            phase=request.phase,
            models={"main": cfg.models.main, "fast": cfg.models.fast},
            tickets={c: TicketState(ticket_id=c, opened_at=self._opening(c)) for c in sorted(ids)},
            label=request.label,
            signature=cfg.signature(),
            simulated_noise=cfg.validation.simulated_noise,
            backtest=request.backtest,
        )
        # o pedido fica gravado com a execução: a retomada usa a mesma configuração (modo, provedor, modelos…)
        req = request.model_copy(update={"tickets": sorted(ids)}).model_dump(mode="json")
        self._launch(ex, cfg, ids, {"request": req})
        return ex

    def _launch(self, ex: Run, cfg: Settings, ids: list[str], options: dict, resume: bool = False) -> None:
        with self.lock:
            self.runs[ex.id] = ex
            self.stops[ex.id] = threading.Event()
        threading.Thread(target=self._run, args=(ex, cfg, ids, options, resume), daemon=True).start()

    def stop(self, ex_id: str) -> Run:
        """Pede a parada: os chamados em andamento terminam e ficam gravados; os demais ficam para a retomada."""
        with self.lock:
            ex, ev = self.runs.get(ex_id), self.stops.get(ex_id)
            if ex is None or ev is None or ex.status != "running":
                raise HTTPException(409, "Esta execução não está rodando.")
            ev.set()
            ex.stopping = True
        return self.get(ex_id, light=True)

    def resume(self, ex_id: str, force: bool = False) -> Run:
        """Retoma uma execução interrompida do checkpoint: roda só os chamados sem parecer (e os que deram erro).

        Args:
            ex_id: id da execução.
            force: retoma mesmo que a configuração (régua, prompts, modelos) tenha mudado desde o início.
        """
        with self.lock:
            if (ex := self.runs.get(ex_id)) and ex.status == "running":
                raise HTTPException(409, "Esta execução já está rodando.")
        row = self.database.run(ex_id)
        if row is None:
            raise HTTPException(404, "execução não encontrada")
        if row["status"] == "completed":
            raise HTTPException(409, "Esta execução já terminou: não há o que retomar.")
        options = row.get("options") or {}
        request = self._request_of(row)
        cfg = self.run_settings(request)
        if not force and row.get("signature") and cfg.signature() != row["signature"]:
            raise HTTPException(
                409,
                "A configuração mudou desde o início da execução (régua, prompts ou modelos): os chamados que faltam "
                "seriam analisados com outra configuração. Confirme para retomar assim mesmo.",
            )
        ids = list(row["tickets"] or [])
        prior = self.get(ex_id, light=True)
        tickets = {t: prior.tickets.get(t) or TicketState(ticket_id=t, opened_at=self._opening(t)) for t in sorted(ids)}
        for st in tickets.values():  # erros de antes rodam de novo
            if st.status != "done":
                st.status, st.error, st.stage, st.completed_stages = "queue", None, None, []
        ex = prior.model_copy(update={"status": "running", "completed_at": None, "stopping": False, "tickets": tickets})
        self._launch(ex, cfg, ids, {**options, "request": request.model_dump(mode="json")}, resume=True)
        return ex

    @staticmethod
    def _request_of(row: dict) -> RunRequest:
        """Pedido original da execução (gravado nas opções); execuções antigas são reconstruídas pelas colunas."""
        options = row.get("options") or {}
        if options.get("request"):
            return RunRequest.model_validate(options["request"])
        models = row.get("models") or {}
        return RunRequest(
            tickets=list(row["tickets"] or []), label=row.get("label") or "", mode=row["mode"], phase=row["phase"],
            batch_mode=row["batch_mode"], main_model=models.get("main"), fast_model=models.get("fast"),
            backtest=options.get("backtest"),
        )

    def _opening(self, tid: str) -> date | None:
        """Data de abertura lida direto do ticket.json (sem listar anexos: lotes grandes)."""
        try:
            raw = json.loads((self.cfg_base.tickets_dir / tid / "ticket.json").read_text(encoding="utf-8"))
            return date.fromisoformat(raw["dates"]["opening"])
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _run(self, ex: Run, cfg: Settings, ids: list[str], options: dict, resume: bool = False) -> None:
        def on_progress(tid: str, stage: Stage) -> None:
            with self.lock:
                st = ex.tickets[tid]
                if st.stage and st.stage not in st.completed_stages:
                    st.completed_stages.append(st.stage)
                st.status, st.stage = "running", stage

        def on_complete(
            tid: str, assessment: Assessment | None, error: str | None
        ) -> None:
            with self.lock:
                st = ex.tickets[tid]
                if assessment:
                    st.status, st.assessment, st.stage = "done", assessment, Stage.DONE
                    st.recommendation, st.score = (
                        assessment.recommendation.value,
                        assessment.score,
                    )
                    st.comparison = GroundTruthEvaluator(cfg.ground_truth_dir).compare(
                        assessment
                    )
                else:
                    st.status, st.error = "error", error

        bt = ex.backtest
        try:
            # backtest: o que a comparação com outros chamados enxerga (base e situação na data) e a ordem
            scope = bt.scope(ids) if bt else None
            res = BatchRunner(
                cfg, ComponentFactory(cfg).orchestrator(scope=scope), self.database
            ).run(
                ids,
                run_id=ex.id,
                on_progress=on_progress,
                on_complete=on_complete,
                label=ex.label,
                chronological=bool(bt and bt.chronological),
                same_day_parallel=bt.same_day_parallel if bt else True,
                options={**options, **({"backtest": bt.model_dump(mode="json")} if bt else {})},
                resume=resume,
                stop=self.stops.get(ex.id),
            )
            with self.lock:
                if res.interrupted:
                    ex.status = "interrupted"
                    for tid in res.pending:  # não começaram: pendentes, não erro
                        st = ex.tickets[tid]
                        st.status, st.stage = "queue", None
                ex.evaluation = res.evaluation
                ex.has_validation = res.validation is not None
                ex.input_tokens, ex.output_tokens = res.tokens
                ex.cost_usd = res.cost_usd
                ex.cost_brl = round(res.cost_usd * cfg.costs.usd_brl_rate, 4)
                ex.api_batches = res.api_batches
                ex.output_folder = BatchRunner._relative(res.output_folder)  # pasta fora do projeto: caminho completo
        except Exception as e:
            log.exception("execução %s falhou", ex.id)
            with self.lock:
                # a execução fica interrompida no banco (checkpoint): os pendentes rodam ao retomar
                ex.status = "interrupted"
                for st in ex.tickets.values():
                    if st.status == "running":
                        st.status, st.error = "error", error_message(e)
        finally:
            with self.lock:
                if ex.status == "running":
                    ex.status = "completed"
                ex.completed_at, ex.stopping = datetime.now(), False
                self.stops.pop(ex.id, None)

    def get(self, ex_id: str, light: bool = False) -> Run:
        """Estado da execução: da memória (em andamento) ou do banco (execuções anteriores)."""
        with self.lock:
            if ex_id in self.runs:
                ex = self.runs[ex_id]
                if light:  # progresso sem os pareceres completos (lotes grandes)
                    return ex.model_copy(
                        update={
                            "tickets": {
                                k: v.model_copy(update={"assessment": None})
                                for k, v in ex.tickets.items()
                            }
                        }
                    )
                return ex.model_copy(deep=True)
        return self._from_db(ex_id, light)

    def _from_db(self, ex_id: str, light: bool = False) -> Run:
        row = self.database.run(ex_id)
        if row is None:
            raise HTTPException(404, "execução não encontrada")
        states = {}
        for p in self.database.run_assessments(ex_id):
            states[p.ticket_id] = TicketState(
                ticket_id=p.ticket_id,
                opened_at=self._opening(p.ticket_id),
                status="done",
                stage=Stage.DONE,
                assessment=None if light else p,
                recommendation=p.recommendation.value,
                score=p.score,
                comparison=GroundTruthEvaluator(self.cfg_base.ground_truth_dir).compare(
                    p
                ),
            )
        for tid, error in (row["errors"] or {}).items():
            if tid not in states:
                states[tid] = TicketState(
                    ticket_id=tid, opened_at=self._opening(tid), status="error", error=error
                )
        for tid in row["tickets"] or []:  # ainda sem parecer (execução interrompida ou em andamento): pendentes
            if tid not in states:
                states[tid] = TicketState(ticket_id=tid, opened_at=self._opening(tid))
        backtest = (row.get("options") or {}).get("backtest")
        return Run(
            id=ex_id,
            created_at=row["created_at"],
            completed_at=row["completed_at"],
            status=row["status"] if row["status"] in ("completed", "interrupted") else "running",
            mode=row["mode"],
            batch_mode=row["batch_mode"],
            phase=row["phase"],
            models=row["models"],
            tickets=states,
            evaluation=row["evaluation"],
            input_tokens=row["input_tokens"],
            output_tokens=row["output_tokens"],
            cost_usd=row["cost_usd"],
            cost_brl=row["cost_brl"],
            api_batches=row["batches"] or [],
            output_folder=row["output_folder"],
            label=row.get("label") or "",
            signature=row.get("signature") or "",
            has_validation=row.get("validation") is not None,
            backtest=BacktestOptions.model_validate(backtest) if backtest else None,
        )


# ============================================================================ app
def create_app(cfg: Settings) -> FastAPI:
    """Cria a aplicação FastAPI do painel: API em /api e front-end compilado na raiz.

    Variáveis principais:
        database: banco do painel (execuções, pareceres, feedbacks, versões do portal).
        admin: portal de administração (usuários, sessões e versões salvas da configuração).
        base_cfg: configuração pura dos TOML, base para "Restaurar padrão".
        manager: execuções disparadas pelo painel, com a configuração efetiva (TOML + versões do portal).

    Args:
        cfg: configuração pura dos TOML (sem `apply_saved_config`).

    Returns:
        A aplicação pronta para o uvicorn.
    """
    configure_logging(cfg)
    database = Database(cfg.database_file)
    admin = AdminStore(database, cfg.admin)
    base_cfg = (
        cfg  # o que está nos TOML; a configuração efetiva fica em manager.cfg_base
    )
    manager = RunManager(admin.apply(base_cfg), database)
    app = FastAPI(title="Atest.AI", version=cfg.version)
    staging = ImportStaging(cfg.cache_dir / "imports")

    def writer() -> TicketWriter:
        """Cadastro de chamados com o cadastro efetivo (TOML + portal)."""
        return TicketWriter(manager.cfg_base, manager.cfg_base.catalog)

    def summary(folder: Path) -> TicketSummary:
        ch = load_ticket(folder)
        d = ch.data
        g = load_ground_truth(cfg.ground_truth_dir, ch.id)
        hist = database.ticket_history(ch.id)
        last = (
            LastAssessment(
                assessment_id=hist[0]["id"],
                run_id=hist[0]["run_id"],
                generated_at=hist[0]["generated_at"],
                recommendation=hist[0]["recommendation"],
                score=hist[0]["score"],
                mode=hist[0]["mode"],
                feedback=hist[0]["feedback"],
                duplicate_of=flagged_related(hist[0].get("related_tickets")),
            )
            if hist
            else None
        )
        return TicketSummary(
            ticket_id=ch.id,
            origin=d.origin,
            dataset=d.dataset,
            workstream=d.workstream.value,
            category=d.category.value,
            category_label=d.category.label,
            symptom=d.symptom.value,
            symptom_label=d.symptom.label,
            scope=d.requested_scope,
            branch=d.branch.label,
            branch_code=d.branch.code,
            branch_name=d.branch.name,
            environment=d.branch.environment,
            supplier=d.supplier.name,
            blocks_opening=d.blocks_opening,
            solution_description=d.solution_description,
            quoted_value=d.quoted_value,
            moment=d.moment.value,
            maintenance_type=d.maintenance_type.value,
            n_photos=sum(a.is_image for a in ch.attachments),
            opened_at=d.dates.opening,
            status=status_label(d.status),
            is_open=manager.cfg_base.rubric.related_tickets.is_open(d.status),
            closed_at=d.dates.closing,
            import_batch=d.import_batch,
            external_ref=d.external_ref,
            actual_decision=d.actual_decision.value if d.actual_decision else None,
            last=last,
            expected=(
                Expected(
                    recommendation=g.recommendation.value,
                    score=g.score,
                    findings=g.findings,
                    optional=g.optional,
                    missing=g.missing,
                )
                if g
                else None
            ),
            tags=tags_for(g, manager.cfg_base.rubric),
            scenario=g.scenario if g else None,
        )

    def attachment_info(tid: str, a: Attachment) -> AttachmentInfo:
        return AttachmentInfo(
            index=a.index,
            name=a.name,
            content_type=a.content_type,
            is_image=a.is_image,
            url=f"/api/tickets/{tid}/attachments/{a.name}",
        )

    def folder_of(tid: str) -> Path:
        folder = (cfg.tickets_dir / tid).resolve()
        if (
            not folder.is_relative_to(cfg.tickets_dir.resolve())
            or not (folder / "ticket.json").exists()
        ):
            raise HTTPException(404, "chamado não encontrado")
        return folder

    def model_options() -> list[ModelOption]:
        """Modelos da tabela de preços + os já configurados, sem repetir, com o provedor explícito."""
        default = cfg.llm.default_provider

        def full(m: str) -> str:
            return m if ":" in m else f"{default}:{m}"

        ids = [full(m) for m in cfg.costs.prices]
        ids += [
            full(m)
            for m in [
                cfg.models.main,
                cfg.models.fast,
                *cfg.models.tasks.values(),
                *cfg.models.fallback.values(),
            ]
            if m
        ]
        ids += [m for c in provider_choices(cfg) for m in (c.main, c.fast)]
        # catálogo de um provedor ([llm.provider_options.<p>.models] = {grupo: [modelos]}, ex.: backends da IARA)
        detail: dict[str, str] = {}
        text_only: set[str] = set()
        for prov, opts in cfg.llm.provider_options.items():
            for group, names in (opts.get("models") or {}).items():
                for name in names:
                    ids.append(f"{prov}:{name}")
                    detail.setdefault(f"{prov}:{name}", group)
            text_only |= {f"{prov}:{name}" for name in opts.get("text_only") or ()}
        out = []
        for mid in dict.fromkeys(ids):
            provider, name = mid.split(":", 1)
            price = cfg.costs.prices.get(name) or cfg.costs.prices.get(mid)
            out.append(
                ModelOption(
                    id=mid,
                    provider=provider,
                    name=name,
                    input_price=price.input if price else None,
                    output_price=price.output if price else None,
                    detail=detail.get(mid, ""),
                    text_only=mid in text_only,
                )
            )
        return out

    # ------------------------------------------------------------------ portal de configuração (com login)
    @app.exception_handler(AdminError)
    def admin_error(_: Request, e: AdminError) -> JSONResponse:
        return JSONResponse({"detail": str(e)}, status_code=e.status)

    def portal_open() -> None:
        """[ui.sections] admin = false (só pelo arquivo): o portal some do painel e a API dele também fecha."""
        if not base_cfg.ui.sections.admin:
            raise HTTPException(404, "O portal de configuração está desligado neste ambiente ([ui.sections] admin).")

    def ui_allows(flag: bool, what: str) -> None:
        """Ação desligada em [ui] (arquivo ou portal): a API recusa também, não só esconde o botão."""
        if not flag:
            raise HTTPException(403, f"{what} está desligado neste painel (Configuração › Painel ou [ui] em config/settings.toml).")

    def admin_user(authorization: str | None) -> str:
        portal_open()
        token = authorization.removeprefix("Bearer ").strip() if authorization else None
        user = admin.user_for(token)
        if not user:
            raise HTTPException(401, "Sessão expirada ou inválida. Entre de novo.")
        return user

    def overview() -> dict:
        eff = manager.cfg_base
        pairs: dict[str, set[str]] = {}
        total = 0
        for folder in list_tickets(cfg.tickets_dir):
            d = load_ticket(folder).data
            total += 1
            pairs.setdefault(d.category.value, set()).add(d.symptom.value)
        usage = catalog_usage(base_cfg, eff.checklists.model_dump(mode="json"))

        def used(kind: str, code: str) -> dict[str, int]:
            return usage[kind].get(code, {"tickets": 0, "ground_truth": 0, "rules": 0})

        sections = {}
        for sec in SECTIONS:
            latest = admin.latest(sec)
            sections[sec] = {
                "data": admin.section_data(sec, base_cfg),
                "base": admin.base_data(sec, base_cfg),
                "overridden": bool(latest and latest["data"] is not None),
                "version_id": latest["id"] if latest else None,
            }
        lpu = References(base_cfg).lpu
        return {
            "sections": sections,
            "catalog": {  # cadastro em uso, com onde cada código aparece (o editável fica em sections.catalog)
                "categories": [
                    {
                        **e.model_dump(mode="json"),
                        "tickets": used("categories", e.value)["tickets"],
                        "usage": used("categories", e.value),
                        "symptoms_seen": sorted(pairs.get(e.value, set())),
                    }
                    for e in eff.catalog.categories
                ],
                "symptoms": [
                    {
                        **e.model_dump(mode="json"),
                        "tickets": used("symptoms", e.value)["tickets"],
                        "usage": used("symptoms", e.value),
                    }
                    for e in eff.catalog.symptoms
                ],
                "locations": [
                    {
                        **e.model_dump(mode="json"),
                        "tickets": used("locations", e.value)["tickets"],
                        "usage": used("locations", e.value),
                    }
                    for e in eff.catalog.locations
                ],
                "usage": usage,
                "tickets": total,
            },
            "lpu": {
                ws: [i.model_dump() for i in items.values()]
                for ws, items in lpu.items()
            },
            "system": {
                "rubric_version": eff.rubric.version,
                "prompts_version": cfg.prompts.version,
                "signature": eff.signature(),
                "base_signature": base_cfg.signature(),
                "main_model": cfg.models.main,
                "fast_model": cfg.models.fast,
                "phase": cfg.pipeline.phase,
                "validation": cfg.validation.model_dump(),
                "environment": cfg.environment,
                "version": cfg.version,
            },
        }

    @app.post("/api/admin/login")
    def admin_login(body: LoginInput) -> dict:
        portal_open()
        token, expires = admin.login(body.username, body.password)
        event("admin_login", user=body.username.strip().lower())
        return {
            "token": token,
            "username": body.username.strip().lower(),
            "expires_at": expires.isoformat(timespec="seconds"),
        }

    @app.post("/api/admin/logout", status_code=204)
    def admin_logout(authorization: Annotated[str | None, Header()] = None) -> Response:
        admin_user(authorization)
        admin.logout(authorization.removeprefix("Bearer ").strip())  # type: ignore[union-attr]
        return Response(status_code=204)

    @app.get("/api/admin/me")
    def admin_me(authorization: Annotated[str | None, Header()] = None) -> dict:
        return {"username": admin_user(authorization)}

    @app.get("/api/admin/overview")
    def admin_overview(authorization: Annotated[str | None, Header()] = None) -> dict:
        admin_user(authorization)
        return overview()

    def apply_and_overview(vid: int, user: str, section: str) -> dict:
        manager.cfg_base = admin.apply(base_cfg)
        event(
            "admin_config_saved",
            user=user,
            section=section,
            version_id=vid,
            signature=manager.cfg_base.signature(),
        )
        return overview()

    @app.put("/api/admin/config/{section}")
    def admin_save(
        section: SectionName,
        body: SaveSectionInput,
        authorization: Annotated[str | None, Header()] = None,
    ) -> dict:
        user = admin_user(authorization)
        if body.data is None:
            raise HTTPException(422, "Envie a seção completa em 'data'.")
        vid = admin.save(section, body.data, base_cfg, user, body.comment)
        return apply_and_overview(vid, user, section)

    @app.post("/api/admin/config/{section}/reset")
    def admin_reset(
        section: SectionName,
        body: SaveSectionInput,
        authorization: Annotated[str | None, Header()] = None,
    ) -> dict:
        user = admin_user(authorization)
        vid = admin.save(section, None, base_cfg, user, body.comment)
        return apply_and_overview(vid, user, section)

    @app.post("/api/admin/history/{vid}/restore")
    def admin_restore(
        vid: int,
        body: SaveSectionInput,
        authorization: Annotated[str | None, Header()] = None,
    ) -> dict:
        user = admin_user(authorization)
        old = admin.version(vid)
        comment = body.comment or f"Restaurou a versão #{vid}"
        new = admin.save(old["section"], old["data"], base_cfg, user, comment)
        return apply_and_overview(new, user, old["section"])

    @app.get("/api/admin/history")
    def admin_history(
        authorization: Annotated[str | None, Header()] = None,
    ) -> list[dict]:
        admin_user(authorization)
        return admin.history()

    @app.get("/api/admin/assessments")
    def admin_assessments(
        authorization: Annotated[str | None, Header()] = None,
    ) -> list[dict]:
        admin_user(authorization)
        return database.list_assessments()

    @app.post("/api/admin/assessments/delete")
    def admin_delete_assessments(
        body: DeleteAssessmentsInput,
        authorization: Annotated[str | None, Header()] = None,
    ) -> dict:
        """Limpa o histórico de análises: pareceres, feedbacks e chamadas ao modelo; execuções vazias saem junto."""
        user = admin_user(authorization)
        if not body.all and not body.ids:
            raise HTTPException(422, "Escolha ao menos uma análise para apagar.")
        result = database.delete_assessments(None if body.all else body.ids)
        with (
            manager.lock
        ):  # execuções concluídas guardadas em memória passam a ser lidas do banco (já sem os pareceres)
            for rid in result["runs_touched"]:
                if (ex := manager.runs.get(rid)) and ex.status == "completed":
                    del manager.runs[rid]
        event(
            "admin_assessments_deleted",
            user=user,
            all=body.all,
            assessments=result["assessments"],
            runs=len(result["runs_removed"]),
        )
        return result

    @app.get("/api/admin/users")
    def admin_users(
        authorization: Annotated[str | None, Header()] = None,
    ) -> list[dict]:
        admin_user(authorization)
        return admin.users()

    @app.post("/api/admin/users", status_code=201)
    def admin_add_user(
        body: NewUserInput, authorization: Annotated[str | None, Header()] = None
    ) -> list[dict]:
        user = admin_user(authorization)
        admin.add_user(body.username, body.password, user)
        event("admin_user_created", user=user, new_user=body.username.strip().lower())
        return admin.users()

    @app.post("/api/admin/password", status_code=204)
    def admin_password(
        body: PasswordInput, authorization: Annotated[str | None, Header()] = None
    ) -> Response:
        user = admin_user(authorization)
        admin.change_password(user, body.current, body.new)
        event("admin_password_changed", user=user)
        return Response(status_code=204)

    # ------------------------------------------------------------------ contratos dos fornecedores
    contracts = ContractStore(cfg.contracts_dir)  # data/references/contracts, versionado no git

    @app.exception_handler(ContractError)
    def contract_error(_: Request, e: ContractError) -> JSONResponse:
        return JSONResponse({"detail": str(e)}, status_code=e.status)

    @app.get("/api/admin/contracts")
    def admin_contracts(authorization: Annotated[str | None, Header()] = None) -> list[Contract]:
        admin_user(authorization)
        return contracts.all()

    @app.post("/api/admin/contracts", status_code=201)
    def admin_contract_upload(
        file: Annotated[UploadFile, File()],
        mode: Annotated[Mode, Form()] = Mode.API,
        authorization: Annotated[str | None, Header()] = None,
    ) -> Contract:
        """Lê o PDF com o modelo e cria um rascunho para revisar (o PDF fica na pasta do contrato, em data/references/contracts)."""
        user = admin_user(authorization)
        content = file.file.read()
        name = Path(file.filename or "contrato.pdf").name
        if not content.startswith(b"%PDF"):
            raise HTTPException(400, "Envie o contrato em PDF.")
        ecfg = manager.cfg_base.with_overrides(**{"execution.mode": mode})
        if mode == Mode.API and (missing := missing_keys(ecfg)):
            raise HTTPException(400, f"Modo API sem credencial para: {', '.join(missing)}.")
        client = ComponentFactory(ecfg).client() if mode == Mode.SIMULATED else ProviderClient(ecfg)
        session = LlmSession(client, ecfg, "contrato")
        try:
            draft = extract_contract(session, content, name)
        except ProviderError as e:
            raise HTTPException(502, f"O modelo não conseguiu ler o contrato: {e}") from e
        created = contracts.create(draft, user, pdf=(content, name))
        event("contract_extracted", user=user, contract_id=created.id, coverages=len(created.coverages), prices=len(created.prices))
        return created

    @app.get("/api/admin/contracts/{cid:path}")
    def admin_contract(cid: str, authorization: Annotated[str | None, Header()] = None) -> Contract:
        admin_user(authorization)
        return contracts.get(cid)

    @app.put("/api/admin/contracts/{cid:path}")
    def admin_contract_save(cid: str, body: Contract, authorization: Annotated[str | None, Header()] = None) -> Contract:
        user = admin_user(authorization)
        return contracts.save(cid, body, user)

    @app.post("/api/admin/contracts/{cid:path}/publish")
    def admin_contract_publish(cid: str, authorization: Annotated[str | None, Header()] = None) -> Contract:
        user = admin_user(authorization)
        c = contracts.publish(cid, user)
        event("contract_published", user=user, contract_id=cid, key=c.key)
        return c

    @app.delete("/api/admin/contracts/{cid:path}", status_code=204)
    def admin_contract_delete(cid: str, authorization: Annotated[str | None, Header()] = None) -> Response:
        admin_user(authorization)
        contracts.delete(cid)
        return Response(status_code=204)

    @app.get("/api/contracts/pdf/{sha}")
    def contract_pdf(sha: str) -> Response:
        """PDF do contrato (o parecer abre na página da cláusula com #page=N)."""
        found = contracts.pdf(sha)
        if found is None:
            raise HTTPException(404, "PDF do contrato não encontrado")
        name, content = found
        return Response(content, media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="{name}"'})

    # ------------------------------------------------------------------ configuração e métricas
    @app.get("/api/config")
    def config() -> AppSettings:
        return AppSettings(
            environment=cfg.environment,
            version=cfg.version,
            import_local_paths=cfg.panel.import_local_paths,
            api_available=any(c.available for c in provider_choices(cfg)),
            main_model=cfg.models.main,
            fast_model=cfg.models.fast,
            phase=cfg.pipeline.phase,
            batch_mode=cfg.batch.kind.value,
            rubric_version=manager.cfg_base.rubric.version,
            prompts_version=cfg.prompts.version,
            usd_brl_rate=cfg.costs.usd_brl_rate,
            categories=catalog_options(manager.cfg_base.catalog, "categories"),
            symptoms=catalog_options(manager.cfg_base.catalog, "symptoms"),
            locations=catalog_options(manager.cfg_base.catalog, "locations"),
            lpu={
                ws: list(items.values())
                for ws, items in References(manager.cfg_base).lpu.items()
            },
            providers=sorted(used_providers(cfg)),
            missing_keys=missing_keys(cfg),
            signature=manager.cfg_base.signature(),
            validation=cfg.validation.model_dump(),
            rubric={
                **manager.cfg_base.rubric.model_dump(
                    mode="json",
                    include={
                        "weights",
                        "discount_by_severity",
                        "bands",
                        "confidence",
                        "proportional_floor",
                        "relevant_amount_at_issue_pct",
                        "max_amount_at_issue_for_approve_pct",
                        "max_amount_at_issue_for_caveats_pct",
                    },
                ),
                "absorbs": {
                    k: t.absorbs
                    for k, t in manager.cfg_base.rubric.finding_types.items()
                    if t.absorbs
                },
                # flags atuais de cada tipo: o painel reaplica a régua de hoje a pareceres gravados com régua antiga
                "finding_flags": {
                    k: {
                        "reduces_confidence": t.reduces_confidence,
                        "returns": t.returns,
                        "lock": t.lock,
                        "review": t.review,
                        "caveats": t.caveats,
                    }
                    for k, t in manager.cfg_base.rubric.finding_types.items()
                },
            },
            models=model_options(),
            keyed_providers=sorted(p for p in KEY_ENV_VAR if has_credentials(p)),
            provider_choices=provider_choices(cfg),
            ui=manager.cfg_base.ui,
        )

    @app.get("/api/datasets")
    def datasets() -> list[Dataset]:
        labels = {
            "validation": "Validação (defeitos injetados)",
            "itau": "Itaú",
            "casos": "Casos Itaú - Salesforce",
            "scenarios": "Cenários de teste (casos do deck e um por tipo de problema)",
            "uploaded": "Enviados pelo painel",
        }
        counts = DatasetCatalog(cfg).counts()
        found = [
            Dataset(name=k, label=labels.get(k, k), n=v)
            for k, v in sorted(counts.items())
        ]
        return [*found, Dataset(name="all", label="Todos", n=sum(counts.values()))]

    @app.get("/api/scenarios")
    def scenarios() -> list[dict[str, str]]:
        """Tipos de cenário de teste, na ordem de exibição; cada chamado traz os seus em `tags`."""
        return scenario_catalog()

    @app.get("/api/guide")
    def guide() -> DemoGuide:
        """Guia de demonstração (data/demo_guide.toml): o que esperar de cada conjunto e o roteiro dos Casos Salesforce."""
        return load_demo_guide(cfg.data_dir / "demo_guide.toml")

    @app.get("/api/metrics")
    def metrics() -> dict:
        return database.metrics()

    # ------------------------------------------------------------------ chamados
    @app.get("/api/tickets")
    def tickets() -> list[TicketSummary]:
        return [summary(p) for p in list_tickets(cfg.tickets_dir)]

    @app.get("/api/tickets/{tid}")
    def ticket(tid: str) -> TicketDetail:
        folder = folder_of(tid)
        ch = load_ticket(folder)
        quote, error = None, None
        if ch.spreadsheets:
            try:
                quote = read_ticket_quote(ch)
            except QuoteError as e:
                error = str(e)
        else:
            error = "sem planilha de orçamento"
        dates = {
            k: (v.isoformat() if v else None)
            for k, v in ch.data.dates.model_dump().items()
        }
        return TicketDetail(
            **summary(folder).model_dump(),
            dates=dates,
            quote=quote,
            quote_error=error,
            attachments=[attachment_info(tid, a) for a in ch.attachments],
        )

    @app.get("/api/tickets/{tid}/history")
    def ticket_history(tid: str) -> list[dict]:
        return database.ticket_history(tid)

    def any_folder(tid: str) -> tuple[Path, Literal["tickets", "history"]]:
        """Pasta do chamado entre os atuais e o histórico (onde ficam os chamados antigos usados na checagem de integridade)."""
        if not tid.isdigit() or len(tid) != 8:
            raise HTTPException(404, f"chamado {tid} não encontrado")
        for base, source in (
            (cfg.tickets_dir, "tickets"),
            (cfg.history_dir, "history"),
        ):
            folder = (base / tid).resolve()
            if (
                folder.is_relative_to(base.resolve())
                and (folder / "ticket.json").exists()
            ):
                return folder, source  # type: ignore[return-value]
        raise HTTPException(404, f"chamado {tid} não encontrado")

    def ticket_facts(tid: str) -> tuple[TicketFacts, Path]:
        folder, source = any_folder(tid)
        ch = load_ticket(folder)
        d = ch.data
        hist = database.ticket_history(tid)
        facts = TicketFacts(
            ticket_id=d.ticket_id,
            source=source,
            workstream=d.workstream.value,
            category_label=d.category.label,
            symptom_label=d.symptom.label,
            scope=d.requested_scope,
            branch_code=d.branch.code,
            branch_name=d.branch.name,
            branch_label=d.branch.label,
            environment=d.branch.environment,
            supplier_name=d.supplier.name,
            supplier_cnpj=d.supplier.cnpj,
            quoted_value=d.quoted_value,
            opening=d.dates.opening,
            supplier_submission=d.dates.supplier_submission,
            manager_review=d.dates.manager_review,
            status=d.status,
            n_photos=sum(a.is_image for a in ch.attachments),
            last_recommendation=hist[0]["recommendation"] if hist else None,
            last_score=hist[0]["score"] if hist else None,
        )
        return facts, folder

    def photo_facts(tid: str, folder: Path, name: str) -> tuple[PhotoFacts, Path]:
        base = (folder / "attachments").resolve()
        path = (base / name).resolve()
        if not path.is_relative_to(base) or not path.is_file():
            raise HTTPException(404, f"foto {name} não encontrada no chamado {tid}")
        meta = next(
            (a for a in load_ticket(folder).data.attachments if a.file_name == name),
            None,
        )
        try:
            with Image.open(path) as img:
                w, h = img.size
            detail = round(detail_level(path), 1)
        except OSError as e:  # inclui arquivo que não é imagem
            raise HTTPException(422, f"{name} não é uma imagem legível") from e
        return (
            PhotoFacts(
                file=name,
                url=f"/api/tickets/{tid}/attachments/{name}",
                taken_at=exif_date(path),
                uploaded_on=meta.data_upload if meta else None,
                size_bytes=path.stat().st_size,
                width=w,
                height=h,
                detail=detail,
            ),
            path,
        )

    @app.get("/api/tickets/{tid}/reuse")
    def photo_reuse(
        tid: str, file: str, origin: str, origin_file: str
    ) -> ReuseComparison:
        """Compara a foto `file` do chamado `tid` com a foto `origin_file` do chamado `origin`, de onde ela teria sido reaproveitada."""
        cur, cur_folder = ticket_facts(tid)
        org, org_folder = ticket_facts(origin)
        cur_photo, cur_path = photo_facts(tid, cur_folder, file)
        org_photo, org_path = photo_facts(origin, org_folder, origin_file)
        try:
            dist = min(
                distance(compute_hashes(cur_path), h)
                for h in hashes_with_crops(org_path, manager.cfg_base.rubric.hash_crops)
            )
        except OSError:
            dist = None
        low = (
            min(cur_photo.detail or 100, org_photo.detail or 100)
            < manager.cfg_base.rubric.hash_min_detail
        )

        # momento de cada foto: data e hora do EXIF; sem EXIF (comum em foto reenviada por WhatsApp), o dia do envio
        def moment(ph: PhotoFacts, t: TicketFacts) -> datetime:
            return ph.taken_at or datetime.combine(
                ph.uploaded_on or t.supplier_submission, datetime.min.time()
            )

        o_m, c_m = moment(org_photo, org), moment(cur_photo, cur)
        n_exif = bool(org_photo.taken_at) + bool(cur_photo.taken_at)
        basis = "exif" if n_exif == 2 else "mixed" if n_exif == 1 else "dates"
        return ReuseComparison(
            current=cur,
            current_photo=cur_photo,
            origin=org,
            origin_photo=org_photo,
            distance=dist,
            limit=(
                manager.cfg_base.rubric.hash_max_distance_low_detail
                if low
                else manager.cfg_base.rubric.hash_max_distance
            ),
            basis=basis,
            origin_moment=o_m,
            current_moment=c_m,
            chronology_ok=o_m <= c_m,
            gap_hours=round((c_m - o_m).total_seconds() / 3600, 1),
            same_branch=Branch(code=cur.branch_code, name=cur.branch_name).same_as(
                Branch(code=org.branch_code, name=org.branch_name)
            ),
            same_supplier=cur.supplier_cnpj == org.supplier_cnpj,
        )

    @app.get("/api/tickets/{tid}/attachments/{name}")
    def attachment(tid: str, name: str) -> FileResponse:
        for base in (cfg.tickets_dir, cfg.history_dir):
            path = (base / tid / "attachments" / name).resolve()
            if path.is_relative_to(base.resolve()) and path.is_file():
                return FileResponse(path)
        raise HTTPException(404, "anexo não encontrado")

    @app.get("/api/spreadsheet-template")
    def download_template() -> Response:
        """Modelo da planilha de orçamento: só a aba Itens (os dados do chamado vêm do formulário do Novo chamado)."""
        return Response(
            spreadsheet_template(),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={
                "Content-Disposition": 'attachment; filename="modelo_orcamento_atest.xlsx"'
            },
        )

    @app.post("/api/tickets", status_code=201)
    def send_ticket(
        workstream: Annotated[Workstream, Form()],
        category: Annotated[str, Form(min_length=1)],
        symptom: Annotated[str, Form(min_length=1)],
        maintenance_type: Annotated[MaintenanceType, Form()],
        moment: Annotated[Moment, Form()],
        scope: Annotated[str, Form(min_length=3)],
        branch_name: Annotated[
            str, Form(max_length=120)
        ] = "",  # nome e/ou código: pelo menos um
        branch_code: Annotated[str, Form(max_length=12)] = "",  # de 0 a 9999
        environment: Annotated[str, Form()] = "",  # local do chamado
        supplier_name: Annotated[
            str, Form()
        ] = "",  # em branco: usa o fornecedor da planilha
        supplier_cnpj: Annotated[str, Form()] = "",
        opened_on: Annotated[date | None, Form()] = None,
        blocks_opening: Annotated[bool, Form()] = False,
        solution_description: Annotated[str, Form(max_length=4000)] = "",
        spreadsheet: Annotated[UploadFile, File()] = ...,  # type: ignore[assignment]
        attachments: Annotated[list[UploadFile], File()] = [],  # noqa: B006
    ) -> TicketSummary:
        ui_allows(manager.cfg_base.ui.run_bar.new_ticket, "Enviar chamados pelo painel")
        form = TicketForm(
            workstream=workstream,
            category=category,
            symptom=symptom,
            maintenance_type=maintenance_type,
            moment=moment,
            scope=scope,
            branch_name=branch_name,
            branch_code=branch_code,
            environment=environment,
            supplier_name=supplier_name,
            supplier_cnpj=supplier_cnpj,
            opened_on=opened_on,
            blocks_opening=blocks_opening,
            solution_description=solution_description,
        )
        w = writer()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            spreadsheet_path = tmp_dir / Path(spreadsheet.filename or "quote.xlsx").name
            spreadsheet_path.write_bytes(spreadsheet.file.read())
            files = []
            for up in attachments:
                name = Path(up.filename or "").name
                if not name:
                    raise HTTPException(422, "Anexo sem nome.")
                target = tmp_dir / "attachments" / name
                target.parent.mkdir(exist_ok=True)
                target.write_bytes(up.file.read())
                files.append(target)
            try:
                with w.ids_lock:
                    tid = w.allocate_ids(1)[0]
                    ticket, _ = w.build(form, tid, spreadsheet_path, files)
                    final_target = w.write(ticket, spreadsheet_path, files)
            except TicketInputError as e:
                raise HTTPException(422, str(e)) from e
        event("ticket_uploaded", ticket=tid, category=category, attachments=len(files) + 1)
        return summary(final_target)

    # ------------------------------------------------------------------ chamados em lote (manifesto + arquivos)
    @app.exception_handler(TicketInputError)
    def ticket_input_error(_: Request, e: TicketInputError) -> JSONResponse:
        return JSONResponse({"detail": str(e)}, status_code=422)

    @app.get("/api/imports/template")
    def import_template() -> Response:
        """Modelo do manifesto do lote: aba Chamados, Instruções e Listas (cadastro ativo)."""
        return Response(
            manifest_template(manager.cfg_base.catalog),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": 'attachment; filename="modelo_lote_chamados_atest.xlsx"'},
        )

    @app.post("/api/imports", status_code=201)
    def import_start(
        manifest: Annotated[UploadFile, File()],
        base_dir: Annotated[str, Form(max_length=500)] = "",
        batch: Annotated[str, Form(max_length=80)] = "",
    ) -> dict:
        """Abre uma importação: guarda o manifesto e as opções numa área temporária; devolve o token."""
        ui = manager.cfg_base.ui.run_bar
        ui_allows(ui.new_ticket and ui.batch_import, "Cadastrar chamados em lote")
        name = batch.strip() or f"Lote {datetime.now():%d/%m/%Y %H:%M}"
        token = staging.create(manifest.filename or "", manifest.file.read(), base_dir=base_dir, batch=name)
        rows, unknown = read_manifest(staging.manifest(token))  # recusa já um manifesto ilegível
        return {"token": token, "batch": name, "rows": len(rows), "unknown_columns": unknown}

    @app.post("/api/imports/{token}/files")
    def import_files(
        token: str,
        files: Annotated[list[UploadFile], File()],
        paths: Annotated[list[str], Form()] = [],  # noqa: B006 — caminho relativo de cada arquivo (mesma ordem)
    ) -> dict:
        """Recebe uma parte dos arquivos da pasta do lote (o painel envia em blocos), com o caminho relativo."""
        for i, up in enumerate(files):
            rel = paths[i] if i < len(paths) and paths[i] else (up.filename or "")
            staging.add_file(token, rel, up.file.read())
        return {"received": len(files), "total": len(staging.uploads(token))}

    def import_plan(token: str):
        meta = staging.meta(token)
        rows, unknown = read_manifest(staging.manifest(token))
        base = meta.get("base_dir") or ""
        resolver = FileResolver(
            uploads=staging.uploads(token),
            base_dir=Path(base).expanduser() if base else None,
            allow_local=manager.cfg_base.panel.import_local_paths,
            roots=list(manager.cfg_base.panel.import_roots),
        )
        importer = BatchImporter(writer())
        report, planned = importer.plan(rows, resolver, meta["batch"], token)
        report.unknown_columns = unknown
        return importer, report, planned

    @app.post("/api/imports/{token}/plan")
    def import_preview(token: str) -> ImportReport:
        """Prévia: valida cada linha (dados, cadastro, arquivos, orçamento) sem gravar nada."""
        return import_plan(token)[1]

    @app.post("/api/imports/{token}/commit")
    def import_commit(token: str, only_valid: bool = True) -> ImportReport:
        """Cria os chamados válidos (ids em ordem de abertura) e apaga a área temporária.

        Args:
            only_valid: False recusa a importação inteira se alguma linha tiver erro.
        """
        importer, report, planned = import_plan(token)
        if not only_valid and len(planned) < len(report.rows):
            raise HTTPException(422, f"{len(report.rows) - len(planned)} linha(s) com erro: corrija o manifesto ou importe só as válidas.")
        if not planned:
            raise HTTPException(422, "Nenhuma linha válida para importar.")
        importer.commit(report, planned)
        staging.drop(token)
        event("tickets_imported", batch=report.batch, tickets=len(report.created), rows=len(report.rows))
        return report

    @app.delete("/api/imports/{token}", status_code=204)
    def import_cancel(token: str) -> Response:
        staging.drop(token)
        return Response(status_code=204)

    @app.delete("/api/tickets/{tid}", status_code=204)
    def delete_ticket(tid: str) -> Response:
        ui_allows(manager.cfg_base.ui.actions.delete_uploaded, "Apagar chamados enviados")
        folder = folder_of(tid)
        if load_ticket(folder).data.origin != "upload":
            raise HTTPException(
                403, "Só chamados enviados pelo painel podem ser apagados."
            )
        shutil.rmtree(folder)
        event("ticket_deleted", ticket=tid)
        return Response(status_code=204)

    # ------------------------------------------------------------------ execuções
    @app.post("/api/runs")
    def start(request: RunRequest) -> Run:
        """Valida o pedido, cria a execução e roda em uma thread; devolve o estado inicial."""
        return manager.start(request)

    @app.post("/api/runs/{ex_id}/stop")
    def stop_run(ex_id: str) -> Run:
        """Para a execução no próximo checkpoint: os chamados em andamento terminam e ficam gravados."""
        return manager.stop(ex_id)

    @app.post("/api/runs/{ex_id}/resume")
    def resume_run(ex_id: str, force: bool = False) -> Run:
        """Retoma a execução interrompida de onde parou (só os chamados sem parecer e os que deram erro)."""
        return manager.resume(ex_id, force)

    @app.get("/api/runs")
    def list_runs() -> list[dict]:
        return database.list_runs(30)

    @app.get("/api/runs/{ex_id}")
    def execution(ex_id: str, light: bool = False) -> Run:
        return manager.get(ex_id, light)

    @app.get("/api/runs/{ex_id}/validation")
    def validation_report(ex_id: str) -> dict:
        rel = database.validation(ex_id)
        if rel is None:
            raise HTTPException(
                404,
                "execução sem relatório de validação (ainda rodando ou sem gabarito)",
            )
        return rel

    @app.get("/api/validations")
    def validations() -> list[dict]:
        return [e for e in database.list_runs(100) if e["validation"]]

    @app.get("/api/backtests")
    def backtests() -> list[dict]:
        return [e for e in database.list_runs(200) if (e.get("options") or {}).get("backtest")]

    def build_backtest(ex_id: str) -> tuple[BacktestReport, list[Assessment]]:
        """Relatório completo do backtest e os pareceres da rodada."""
        ex = manager.get(ex_id, light=True)
        row = database.run(ex_id)
        ids = (row["tickets"] if row and row["tickets"] else None) or list(ex.tickets)
        errors = {k: v.error or "" for k, v in ex.tickets.items() if v.status == "error"}
        assessments = database.run_assessments(ex_id)
        labels = {k: t.description for k, t in manager.cfg_base.rubric.finding_types.items()}
        meta = RunMeta(
            label=ex.label, mode=ex.mode.value, batch_mode=ex.batch_mode.value, models=ex.models, signature=ex.signature,
            phase=ex.phase, created_at=ex.created_at, completed_at=ex.completed_at, status=ex.status,
        )  # fmt: skip
        report = BacktestReporter(cfg.tickets_dir, cfg.ground_truth_dir, labels).build(
            ex_id, ids, assessments, errors, ex.backtest, meta
        )
        return report, assessments

    @app.get("/api/runs/{ex_id}/backtest")
    def backtest_report(ex_id: str) -> BacktestReport:
        """Relatório do backtest: por chamado (score, notas, apontamentos com os textos, itens do orçamento) e agregados
        (score, tipos de apontamento, recortes, orçamento, matrizes, operação e concordância)."""
        return build_backtest(ex_id)[0]

    @app.get("/api/runs/{ex_id}/backtest/compare/{other_id}")
    def backtest_compare(ex_id: str, other_id: str) -> BacktestComparison:
        """Compara esta rodada (B) com outra (A) nos chamados em comum."""
        return compare_backtests(build_backtest(other_id)[0], build_backtest(ex_id)[0])

    @app.get("/api/runs/{ex_id}/backtest/export")
    def backtest_export(ex_id: str, format: Literal["xlsx", "json"] = "xlsx", compare: str | None = None) -> Response:
        """Baixa o backtest em Excel (uma aba por recorte) ou JSON (relatório + pareceres completos).

        Args:
            compare: id de outra rodada: acrescenta a comparação (aba Comparação no Excel).
        """
        report, assessments = build_backtest(ex_id)
        comparison = compare_backtests(build_backtest(compare)[0], report) if compare else None
        slug = re.sub(r"[^A-Za-z0-9_-]+", "_", report.meta.label or "backtest").strip("_")[:50] or "backtest"
        name = f"backtest_{slug}_{ex_id}.{format}"
        if format == "json":
            content, media = to_json(report, assessments, comparison), "application/json"
        else:
            labels = {k: t.description for k, t in manager.cfg_base.rubric.finding_types.items()}
            content = to_xlsx(report, assessments, labels, comparison)
            media = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        return Response(content, media_type=media, headers={"Content-Disposition": f'attachment; filename="{name}"'})

    # ------------------------------------------------------------------ pareceres e feedback
    @app.get("/api/assessments/{pid}")
    def assessment(pid: int) -> Assessment:
        p = database.assessment(pid)
        if p is None:
            raise HTTPException(404, "parecer não encontrado")
        return p

    @app.get("/api/assessments/{pid}/feedback")
    def feedbacks(pid: int) -> list[Feedback]:
        return database.feedbacks(pid)

    @app.post("/api/assessments/{pid}/feedback", status_code=201)
    def register_feedback(pid: int, fb: FeedbackInput) -> Feedback:
        try:
            saved = database.save_feedback(pid, fb)
        except KeyError as e:
            raise HTTPException(404, "parecer não encontrado") from e
        event(
            "feedback",
            ticket=saved.ticket_id,
            assessment_id=pid,
            action=fb.action.value,
            final_decision=fb.final_decision.value if fb.final_decision else None,
            unfounded=fb.unfounded_findings,
        )
        return saved

    @app.get("/api/assessments/{pid}/findings/feedback")
    def finding_feedbacks(pid: int) -> list[FindingFeedback]:
        return database.finding_feedbacks(pid)

    @app.post("/api/assessments/{pid}/findings/{index}/feedback", status_code=201)
    def register_finding_feedback(
        pid: int, index: int, fb: FindingFeedbackInput
    ) -> FindingFeedback:
        try:
            saved = database.save_finding_feedback(pid, index, fb)
        except KeyError as e:
            raise HTTPException(404, "parecer não encontrado") from e
        except IndexError as e:
            raise HTTPException(404, f"o parecer não tem o apontamento {index}") from e
        event(
            "finding_feedback",
            ticket=saved.ticket_id,
            assessment_id=pid,
            finding=saved.finding_kind,
            verdict=fb.verdict.value,
        )
        return saved

    if DIST.exists():
        app.mount("/", StaticFiles(directory=DIST, html=True), name="panel")
    return app
