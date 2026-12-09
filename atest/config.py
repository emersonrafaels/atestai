"""Configuração do Atest.AI: Dynaconf lê os TOML de config/ e o Pydantic valida e tipa.

    config/settings.toml    execução, modelos, LLM, pipeline, lote, caminhos, painel (e o que ele mostra: [ui]), logs, custos
    config/rubric.toml       pesos, severidades, faixas, tolerâncias e tipos de apontamento
    config/checklists.toml  checklist mínimo por categoria (+ manutenção e momento)
    config/prompts.toml     prompts de sistema por tarefa (versionados)
    config/.secrets.toml    ANTHROPIC_API_KEY (fora do git)

Ambiente: ATEST_ENV=desenvolvimento|producao. Sobrescrita pontual: ATEST_<SECAO>__<CHAVE>=valor.
"""

from __future__ import annotations

import os
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from dynaconf import Dynaconf, Validator
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .domain import AttachmentCategory, Catalog, Rubric

ROOT = Path(__file__).resolve().parent.parent
DIR_CONFIG = ROOT / "config"


class Mode(StrEnum):
    """Modo de execução: chamadas reais ao provedor ou respostas simuladas pelo gabarito."""

    API = "api"
    SIMULATED = "simulated"


class BatchMode(StrEnum):
    """Envio síncrono (uma requisição por vez) ou pela Message Batches API."""

    SYNC = "sync"
    BATCH = "batch"


class Action(StrEnum):
    """O que `python main.py` faz."""

    PANEL = "panel"
    BATCH = "batch"
    VALIDATE = "validate"  # roda o conjunto de validação e aplica o portão de qualidade


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ExecutionSettings(_Section):
    """Seção [execution]: ação, modo e chamados da execução."""

    action: Action = Action.PANEL
    mode: Mode = Mode.SIMULATED
    tickets: list[str] = Field(default_factory=list)
    evaluate_against_ground_truth: bool = True


class ModelSettings(_Section):
    """Modelos no formato "provedor:modelo" (sem prefixo = llm.default_provider)."""

    main: str
    fast: str
    tasks: dict[str, str] = Field(
        default_factory=dict,
        description="Sobrescreve o modelo de uma tarefa específica",
    )
    fallback: dict[str, str] = Field(
        default_factory=dict,
        description="Modelo usado se o principal/rápido falhar por erro transitório",
    )


class LlmSettings(_Section):
    """Seção [llm]: parâmetros comuns às chamadas ao modelo."""

    default_provider: str = "anthropic"
    max_tokens: int = Field(8000, ge=256)
    effort: str = ""
    timeout_s: float = 180
    max_retries: int = Field(4, ge=0)
    # limite de tempo por chamada, calculado pelo tamanho do pedido (llm.call_timeout): base + por imagem + por PDF + por
    # mil tokens de resposta, entre o mínimo e o máximo. O vigia encerra a chamada em ~2x esse limite (uma nova tentativa).
    timeout_base_s: float = Field(45, ge=0)
    timeout_per_image_s: float = Field(6, ge=0)
    timeout_per_document_s: float = Field(20, ge=0)
    timeout_per_1k_tokens_s: float = Field(8, ge=0)
    timeout_min_s: float = Field(60, ge=1)
    timeout_max_s: float = Field(600, ge=1)
    image_max_side: int = 1568
    # imagens/anexos por chamada ao modelo: acima disso as etapas de anexos, fotos e documentos dividem em lotes
    # (resposta cabe no limite de saída e respeita o máximo de imagens por pedido dos provedores)
    max_images_per_call: int = Field(20, ge=1)
    use_disk_cache: bool = True
    refresh_cache: bool = Field(
        False,
        description="Ignora as respostas já salvas no cache em disco (chama o modelo de novo), mas grava as novas",
    )
    provider_options: dict[str, dict[str, Any]] = Field(
        default_factory=dict,
        description="Opções extras por provedor, repassadas à sua fábrica (ex.: [llm.provider_options.iara])",
    )


class PipelineSettings(_Section):
    """Seção [pipeline]: fase da régua e paralelismo."""

    phase: int = Field(2, ge=1, le=2)
    parallel: int = Field(3, ge=1, le=32)
    related_skip_datasets: list[str] = Field(
        default_factory=list,
        description="conjuntos fora da comparação com chamados da mesma agência (agência e data sorteadas pelo gerador)",
    )


class BatchSettings(_Section):
    """Seção [batch]: modo de envio e tempos da Message Batches API."""

    kind: BatchMode = BatchMode.SYNC
    batch_collect_window_s: float = 2.0
    batch_poll_interval_s: float = 20
    batch_max_hours: float = 24


class Paths(_Section):
    """Seção [paths]: pastas de dados, saídas, cache, banco e logs (relativas à raiz do projeto)."""

    data: Path
    references: Path | None = None  # LPU e contratos; None = <data>/references (os testes apontam para uma pasta temporária)
    output: Path
    cache: Path
    database: Path
    logs: Path
    upload_id_prefix: str = "9"


class PanelProvider(_Section):
    """Provedor oferecido no seletor do painel, com os modelos que ele preenche ao ser escolhido."""

    label: str = ""
    main: str = Field(
        description='Modelo principal ("provedor:modelo" ou só o id do modelo)'
    )
    fast: str = Field(description="Modelo rápido")
    enabled: bool = True


class PanelSettings(_Section):
    """Seção [panel]: endereço do painel web e provedores que aparecem no seletor."""

    host: str = "0.0.0.0"
    port: int = 8000
    simulated_delay_s: float = 0.45
    import_local_paths: bool = Field(
        True,
        description="importação em lote: aceita caminhos do disco da máquina do servidor (além dos arquivos enviados pelo navegador)",
    )
    import_roots: list[Path] = Field(
        default_factory=list,
        description="importação em lote: se preenchido, caminhos do disco só valem dentro destas pastas",
    )
    providers: dict[str, PanelProvider] = Field(
        default_factory=dict,
        description="Provedores do seletor do painel, na ordem do arquivo",
    )

    @field_validator("providers")
    @classmethod
    def _models_belong_to_provider(
        cls, v: dict[str, PanelProvider]
    ) -> dict[str, PanelProvider]:
        """Completa o prefixo "provedor:" dos modelos e recusa modelo de outro provedor (erro de digitação no TOML)."""
        out = {}
        for name, p in v.items():
            models = {}
            for role in ("main", "fast"):
                model = getattr(p, role)
                if ":" not in model:
                    model = f"{name}:{model}"
                elif model.split(":", 1)[0].strip().lower() != name:
                    raise ValueError(
                        f"panel.providers.{name}.{role} = {model!r} é de outro provedor (use {name}:<modelo>)"
                    )
                models[role] = model
            out[name] = p.model_copy(update=models)
        return out


class AdminUserSeed(_Section):
    """Usuário criado no primeiro uso do portal (só o hash da senha fica no arquivo)."""

    username: str
    password_hash: str


class AdminSettings(_Section):
    """Seção [admin]: portal de configuração (usuários iniciais, duração da sessão, bloqueio por tentativas)."""

    session_hours: float = 8
    max_failed_logins: int = 5
    lockout_minutes: int = 5
    seed_users: list[AdminUserSeed] = Field(default_factory=list)


ViewName = Literal["analysis", "scenarios", "validation", "metrics", "admin"]


class UiSections(_Section):
    """Seções do topo do painel. A Análise sempre aparece."""

    scenarios: bool = True  # Cenários
    validation: bool = True  # Validação (com gabarito)
    backtest: bool = True  # sub-aba Backtest, dentro de Validação
    metrics: bool = True  # Operação
    # Configuração: só o arquivo desliga (o portal não pode se esconder). Desligada, a API do portal também fecha.
    admin: bool = True


class UiTicketTabs(_Section):
    """Abas do chamado na Análise. Entrada do chamado e Parecer sempre aparecem."""

    scope: bool = True
    related: bool = True  # Agência
    quote: bool = True
    photos: bool = True
    documents: bool = True
    calls: bool = True  # Chamadas ao modelo


class UiRunBar(_Section):
    """Barra de execução (Análise e Operação): o que a pessoa pode escolher antes de analisar."""

    provider: bool = True  # seletor de provedor
    models: bool = True  # campos dos modelos principal e rápido
    send_mode: bool = True  # Síncrono × Lote
    new_ticket: bool = True  # botão Novo chamado (desligado, a API recusa o envio)
    batch_import: bool = True  # Cadastrar em lote, dentro do Novo chamado (desligado, a API recusa a importação)


class UiTicketList(_Section):
    """Lista de chamados à esquerda da Análise."""

    default_dataset: str = Field(
        "scenarios",
        description='conjunto aberto ao entrar ("all" = todos); se estiver escondido ou sem chamados, abre Todos',
    )
    hidden_datasets: list[str] = Field(
        default_factory=list,
        description="conjuntos que não aparecem no painel (ex.: scenarios, validation, itau)",
    )


class UiActions(_Section):
    """Ações sobre o chamado e o parecer."""

    export: bool = True  # menu Exportar do parecer (PDF, planilha...)
    delete_uploaded: bool = True  # apagar chamado enviado pelo painel (desligado, a API recusa)


class UiHelp(_Section):
    """Cabeçalho e ajuda."""

    environment_badge: bool = True  # selo do ambiente (Desenvolvimento, Produção...)
    api_badge: bool = True  # selo "API conectada"
    help_menu: bool = True  # menu Ajuda (boas-vindas, tour, glossário)
    onboarding: bool = True  # boas-vindas automáticas na primeira visita


class UiSettings(_Section):
    """Seção [ui]: o que o painel web mostra. Vale por ambiente ([production.ui] ...) e o portal pode ajustar."""

    default_view: ViewName = "analysis"  # seção aberta ao entrar (se estiver oculta, abre a Análise)
    notice: str = Field(
        "",
        max_length=300,
        description="aviso fixo no topo do painel (ex.: 'Ambiente de homologação: dados de teste'); vazio = sem aviso",
    )
    sections: UiSections = Field(default_factory=UiSections)
    ticket_tabs: UiTicketTabs = Field(default_factory=UiTicketTabs)
    run_bar: UiRunBar = Field(default_factory=UiRunBar)
    ticket_list: UiTicketList = Field(default_factory=UiTicketList)
    actions: UiActions = Field(default_factory=UiActions)
    help: UiHelp = Field(default_factory=UiHelp)

    def view_visible(self, view: str) -> bool:
        return view == "analysis" or bool(getattr(self.sections, view, False))


class ValidationResult(_Section):
    """Portão de qualidade: uma rodada no conjunto de validação abaixo destes limites reprova a versão."""

    dataset: str = "validation"
    accuracy_min: float = 0.85
    kappa_min: float = 0.75
    finding_f1_min: float = 0.80
    score_error_max: float = 8.0
    bootstrap_samples: int = 1000
    simulated_noise: float = 0.0


class ObservabilitySettings(_Section):
    """Seção [observability]: nível e destinos dos logs."""

    level: str = "INFO"
    log_json: bool = True
    log_console: bool = True
    console_level: str = (
        "INFO"  # INFO: acompanha a análise no terminal; WARNING: só avisos e erros
    )
    heartbeat_s: float = (
        30  # enquanto espera o modelo ou um lote, avisa a cada N segundos (0 desliga)
    )


class Price(_Section):
    """Preço em USD por milhão de tokens."""

    input: float
    output: float
    cache_write: float
    cache_read: float


class CostSettings(_Section):
    """Seção [costs]: cotação, desconto do batch e preços por modelo."""

    usd_brl_rate: float = 5.40
    batch_discount: float = 0.5
    prices: dict[str, Price] = Field(default_factory=dict)


class ChecklistRequirement(_Section):
    """Um item obrigatório do checklist e as categorias de anexo que o atendem."""

    id: str
    description: str
    accepted: list[AttachmentCategory]
    enabled: bool = True


class ChecklistRule(_Section):
    """Regra de checklist para uma combinação esteira × categoria × manutenção × momento."""

    workstream: str = "*"
    category: str = "*"
    maintenance: str = "*"
    moment: str = "*"
    requirements: list[ChecklistRequirement]
    enabled: bool = True

    def house(
        self, category: str, maintenance: str, moment: str, workstream: str = "*"
    ) -> int | None:
        """Especificidade da regra (quanto maior, mais específica) ou None se não casa."""
        points = 0
        pairs = (
            (self.category, category),
            (self.maintenance, maintenance),
            (self.moment, moment),
            (self.workstream, workstream),
        )
        for rule_value, value in pairs:
            if rule_value == "*":
                continue
            if rule_value != value:
                return None
            points += 1
        return points


# Tipos de anexo que só existem depois do serviço feito: não podem ser exigidos na aprovação do orçamento.
AFTER_SERVICE_CATEGORIES = frozenset({"room_after_photo", "completion_certificate_doc"})


def after_service_only(requirement: ChecklistRequirement) -> bool:
    """A exigência só se cumpre com prova do serviço feito (foto do depois ou termo de conclusão)?"""
    return (
        bool(requirement.accepted)
        and set(requirement.accepted) <= AFTER_SERVICE_CATEGORIES
    )


class Checklists(_Section):
    """Checklists mínimos (config/checklists.toml)."""

    attachment_categories: dict[str, str]
    rules: list[ChecklistRule]

    def requirements(
        self, category: str, maintenance: str, moment: str, workstream: str = "*"
    ) -> list[ChecklistRequirement]:
        """Requisitos ativos da regra ativa mais específica que casa com categoria, manutenção, momento e esteira.

        Na aprovação do orçamento o serviço ainda não foi feito: exigência que só aceita prova do depois (regra de
        "qualquer etapa" ou salva antes desta checagem) não vale.
        """
        rule = self.rule_for(category, maintenance, moment, workstream)
        reqs = [r for r in rule.requirements if r.enabled] if rule else []
        return (
            [r for r in reqs if not after_service_only(r)]
            if moment == "quote"
            else reqs
        )

    def rule_for(
        self, category: str, maintenance: str, moment: str, workstream: str = "*"
    ) -> ChecklistRule | None:
        """Regra ativa mais específica (em empate, a que vem por último no arquivo)."""
        candidates = [
            (r.house(category, maintenance, moment, workstream), i, r)
            for i, r in enumerate(self.rules)
            if r.enabled
        ]
        valid = [(p, i, r) for p, i, r in candidates if p is not None]
        return max(valid, key=lambda x: (x[0], x[1]))[2] if valid else None


class Prompts(_Section):
    """Prompts de sistema por tarefa (config/prompts.toml, em português) e sua versão."""

    version: str
    engineer: str = (
        ""  # preâmbulo comum a todas as tarefas: o olhar do engenheiro que aprova orçamentos e atesta serviços
    )
    identify_attachments: str
    scope: str
    quote_review: str
    photos: str
    documents: str
    related_tickets: str = ""
    coherence: str = ""
    contract_check: str = ""
    contract_extraction: str = ""
    assessment: str


class Settings(BaseModel):
    """Visão tipada e validada das configurações. Use `load_settings()` para obter."""

    model_config = ConfigDict(extra="ignore")

    environment: str = "development"
    version: str = "0.3.0"
    execution: ExecutionSettings
    models: ModelSettings
    llm: LlmSettings
    pipeline: PipelineSettings
    batch: BatchSettings
    paths: Paths
    panel: PanelSettings
    admin: AdminSettings = Field(default_factory=AdminSettings)
    ui: UiSettings = Field(default_factory=UiSettings)
    observability: ObservabilitySettings
    validation: ValidationResult = Field(default_factory=ValidationResult)
    costs: CostSettings
    rubric: Rubric
    checklists: Checklists
    catalog: Catalog
    prompts: Prompts

    # atalhos de caminho (absolutos)
    def _abs(self, p: Path) -> Path:
        return p if p.is_absolute() else ROOT / p

    @property
    def data_dir(self) -> Path:
        return self._abs(self.paths.data)

    @property
    def tickets_dir(self) -> Path:
        return self.data_dir / "tickets"

    @property
    def history_dir(self) -> Path:
        return self.data_dir / "history"

    @property
    def references_dir(self) -> Path:
        """Referências versionadas no git, uma pasta por tipo de dado (lpu/, contracts/, catalog/)."""
        return self._abs(self.paths.references) if self.paths.references else self.data_dir / "references"

    @property
    def lpu_dir(self) -> Path:
        return self.references_dir / "lpu"

    @property
    def catalog_file(self) -> Path | None:
        """Base de categorias, sintomas e locais (colunas esteira, categoria, sintoma, local): catalogo.xlsx ou
        catalogo.csv (com os dois, vale a .xlsx); None sem nenhum."""
        from .reference_sheet import find_sheet

        return find_sheet(self.references_dir / "catalog", "catalogo")

    @property
    def contracts_dir(self) -> Path:
        return self.references_dir / "contracts"

    @property
    def ground_truth_dir(self) -> Path:
        return self.data_dir / "ground_truth"

    @property
    def output_dir(self) -> Path:
        return self._abs(self.paths.output)

    @property
    def cache_dir(self) -> Path:
        return self._abs(self.paths.cache)

    @property
    def database_file(self) -> Path:
        return self._abs(self.paths.database)

    @property
    def logs_dir(self) -> Path:
        return self._abs(self.paths.logs)

    def signature(self) -> str:
        """Impressão digital do que muda o resultado: régua, prompts, modelos, LLM e fase. Vai gravada em cada parecer.

        Returns:
            Os 12 primeiros caracteres do SHA-256 de régua, checklists, cadastro, prompts, modelos, parte de [llm]
            e fase. Mesma assinatura = mesma configuração de análise.
        """
        import hashlib
        import json

        # Só o que muda o resultado da análise entra; caminhos, painel, custos e log ficam de fora.
        target = {
            "rubric": self.rubric.model_dump(mode="json"),
            "checklists": self.checklists.model_dump(mode="json"),
            "catalog": self.catalog.model_dump(
                mode="json"
            ),  # os nomes vão no resumo do chamado enviado ao modelo
            "prompts": self.prompts.model_dump(),
            "models": self.models.model_dump(),
            "llm": self.llm.model_dump(
                include={"default_provider", "effort", "max_tokens", "image_max_side"}
            ),
            "phase": self.pipeline.phase,
            "related_skip_datasets": sorted(self.pipeline.related_skip_datasets),
        }
        # sort_keys=True: a mesma configuração gera sempre o mesmo texto, independentemente da ordem das chaves.
        return hashlib.sha256(
            json.dumps(target, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()[:12]

    def with_overrides(self, **changes: Any) -> Settings:
        """Cópia com mudanças por caminho pontilhado, ex.: cfg.with_overrides(**{"execution.mode": "api", "pipeline.phase": 1}).

        Args:
            **changes: caminho pontilhado → novo valor (o valor substitui a seção ou o campo inteiro).

        Returns:
            Nova configuração validada; a original não muda.

        Raises:
            KeyError: caminho intermediário inexistente.
            pydantic.ValidationError: o valor novo não passa na validação.
        """
        # Trabalha sobre uma cópia em dicionário; a configuração original não é alterada.
        data = self.model_dump()
        for path, value in changes.items():
            # "pipeline.phase" → desce até data["pipeline"] e troca a chave "phase".
            target = data
            *country, key = path.split(".")
            for p in country:
                target = target[p]
            target[key] = value
        # Valida de novo: um valor inválido falha aqui, não no meio da análise.
        return Settings.model_validate(data)


VALIDATORS = [
    Validator("execution.mode", is_in=["api", "simulated"]),
    Validator("execution.action", is_in=["panel", "batch", "validate"]),
    Validator("batch.kind", is_in=["sync", "batch"]),
    Validator("pipeline.phase", is_in=[1, 2]),
    Validator("models.main", "models.fast", must_exist=True),
    Validator("rubric.weights", "rubric.bands", "prompts.version", must_exist=True),
]


def _lowercase(d: Any) -> Any:
    """Chaves de dicionários (também os aninhados em listas) em minúsculas: o Dynaconf devolve algumas em maiúsculas."""
    if isinstance(d, dict):
        return {str(k).lower(): _lowercase(v) for k, v in d.items()}
    if isinstance(d, list):
        return [_lowercase(v) for v in d]
    return d


def build_dynaconf(environment: str | None = None) -> Dynaconf:
    """Carrega os TOML de config/ no ambiente pedido (ou em ATEST_ENV) com Dynaconf.

    Args:
        environment: Ambiente a selecionar; se omitido, usa ATEST_ENV ou "development".

    Os argumentos passados ao Dynaconf:
        root_path: Diretório base usado para localizar os arquivos de configuração.
        settings_files: Arquivos de configuração carregados, na ordem informada.
        secrets: Arquivo separado para configurações secretas.
        environments: Habilita configurações específicas por ambiente nos arquivos.
        env_switcher: Nome da variável de ambiente que pode selecionar o ambiente.
        env: Ambiente ativo nesta instância do Dynaconf.
        envvar_prefix: Prefixo exigido em variáveis de ambiente que sobrescrevem configurações.
        merge_enabled: Permite mesclar valores de configuração em vez de substituir estruturas inteiras.
        validators: Validadores executados para verificar os valores carregados.
    """
    return Dynaconf(
        root_path=str(DIR_CONFIG),
        settings_files=[
            "settings.toml",
            "rubric.toml",
            "checklists.toml",
            "catalog.toml",
            "prompts.toml",
        ],
        secrets=".secrets.toml",
        environments=True,
        env_switcher="ATEST_ENV",
        env=environment or os.getenv("ATEST_ENV", "development"),
        envvar_prefix="ATEST",
        merge_enabled=True,
        validators=VALIDATORS,
    )


@lru_cache(maxsize=4)
def load_settings(environment: str | None = None) -> Settings:
    """Configuração validada (Pydantic) do ambiente; resultado em cache por processo.

    As chaves de config/.secrets.toml viram variáveis de ambiente (sem sobrescrever as que já existem) e saem
    do objeto de configuração, para não irem parar em logs ou pareceres.

    Args:
        environment: ambiente do Dynaconf ("development", "production"...); None usa ATEST_ENV ou "development".

    Returns:
        A configuração validada, com `environment` preenchido.

    Raises:
        dynaconf.ValidationError: falha nos validadores (ex.: execution.mode fora de "api"/"simulated").
        pydantic.ValidationError: TOML fora do formato dos modelos de configuração.
    """

    # Instanciando as configurações do dynaconf, o ambiente é selecionado e os validadores são aplicados. Se houver falha, uma ValidationError é lançada.
    settings = build_dynaconf(environment)

    # As chaves de config/.secrets.toml viram variáveis de ambiente (sem sobrescrever as que já existem) e saem do objeto de configuração, para não irem parar em logs ou pareceres.
    for secret, variable in SECRETS.items():
        if (value := settings.get(secret)) and not os.getenv(variable):
            os.environ[variable] = value

    # Converte a configuração do Dynaconf para o modelo Pydantic, com todos os campos em minúsculas e o ambiente atual.
    data = _lowercase(settings.as_dict())
    for secret in SECRETS:
        data.pop(secret, None)
    data["environment"] = settings.current_env.lower()
    cfg = Settings.model_validate(data)
    return cfg.model_copy(update={"catalog": reference_catalog(cfg)})


def reference_catalog(cfg: Settings) -> Catalog:
    """Cadastro visível: o da base data/references/catalog/catalogo.xlsx (ou .csv), com os códigos de config/catalog.toml.

    Sem a base (ex.: testes com referências numa pasta temporária), vale o cadastro do TOML.
    """
    from .catalog_reference import load_catalog  # import tardio: o módulo depende de domain

    path = cfg.catalog_file
    return load_catalog(path, cfg.catalog) if path else cfg.catalog


SECRETS = {
    "anthropic_api_key": "ANTHROPIC_API_KEY",
    "openai_api_key": "OPENAI_API_KEY",
    "gemini_api_key": "GEMINI_API_KEY",
    "iara_client_id": "IARA_CLIENT_ID",
    "iara_client_secret": "IARA_CLIENT_SECRET",
    "iara_access_token": "IARA_ACCESS_TOKEN",
}
# variáveis de ambiente que um provedor precisa (todas) para funcionar
KEY_ENV_VAR: dict[str, tuple[str, ...]] = {
    "anthropic": ("ANTHROPIC_API_KEY",),
    "openai": ("OPENAI_API_KEY",),
    "google": ("GEMINI_API_KEY",),
    "iara": ("IARA_CLIENT_ID", "IARA_CLIENT_SECRET"),
}


def has_credentials(provider: str) -> bool:
    """True se todas as variáveis de credencial do provedor estão no ambiente (provedor desconhecido: True)."""
    return all(os.getenv(v) for v in KEY_ENV_VAR.get(provider, ()))


def used_providers(cfg: Settings) -> set[str]:
    """Provedores de LLM citados em models (principal, rápido, tarefas e contingência)."""
    models = [
        cfg.models.main,
        cfg.models.fast,
        *cfg.models.tasks.values(),
        *cfg.models.fallback.values(),
    ]
    # O provedor é o prefixo antes de ":"; sem prefixo, vale [llm.default_provider].
    return {
        m.split(":", 1)[0].lower() if ":" in m else cfg.llm.default_provider
        for m in models
        if m
    }


def missing_keys(cfg: Settings) -> list[str]:
    """Provedores configurados sem credencial (chave de API ou client_id/secret) no ambiente.

    Args:
        cfg: configuração; os provedores vêm de [models] (principal, rápido, tarefas e contingência).

    Returns:
        Nomes dos provedores sem credencial, em ordem alfabética; vazia se todos têm.
    """
    return sorted(p for p in used_providers(cfg) if not has_credentials(p))


def api_available(cfg: Settings | None = None) -> bool:
    """True se há chave para todos os provedores que a configuração usa."""
    if cfg is None:
        return bool(os.getenv("ANTHROPIC_API_KEY"))
    return not missing_keys(cfg)
