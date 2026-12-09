"""Portal de configuração: usuários, sessões e versões da régua, dos checklists e do cadastro editadas pelo painel.

As edições não reescrevem os TOML de config/. Cada "Salvar" grava uma versão completa da seção no banco
(tabela config_versions); a configuração efetiva é a dos TOML com a última versão salva por cima. Assim:
- dá para ver quem mudou o quê e quando, e voltar a qualquer versão;
- "Restaurar padrão" grava uma versão vazia (volta ao que está nos TOML);
- a assinatura da configuração (gravada em cada parecer) muda junto, então dá para saber com qual regra cada parecer saiu.

A seção "ui" (o que o painel mostra) é diferente: guarda só as chaves que o portal mudou em relação ao TOML do
ambiente. O resto continua seguindo o arquivo (ex.: [production.ui] esconde Cenários sem o portal "congelar" o
valor antigo), e ela não entra na assinatura, porque não muda o resultado da análise.

Senhas: PBKDF2-SHA256 com sal aleatório. Sessões: token aleatório; no banco fica só o SHA-256 do token.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import threading
from datetime import datetime, timedelta
from typing import Any, Literal

from pydantic import ValidationError

from .config import AdminSettings, Checklists, Settings, UiSettings, after_service_only
from .database import Database
from .domain import (
    MAINTENANCE_PT,
    MOMENT_PT,
    SEVERITY_PT,
    Catalog,
    Category,
    Rubric,
    Workstream,
    use_catalog,
)
from .formatting import pt_validation_error

Section = Literal["rubric", "checklists", "catalog", "ui"]
SECTIONS: tuple[Section, ...] = ("rubric", "checklists", "catalog", "ui")
SECTION_MODEL: dict[str, Any] = {
    "rubric": Rubric,
    "checklists": Checklists,
    "catalog": Catalog,
    "ui": UiSettings,
}
CATALOG_PT = {
    "categories": ("categoria", "categorias"),
    "symptoms": ("sintoma", "sintomas"),
    "locations": ("local", "locais"),
}
CODE = re.compile(r"^[a-z0-9_]{2,40}$")
PBKDF2_ITERATIONS = 390_000
USERNAME = re.compile(r"^[a-z0-9._-]{3,40}$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS admin_users (
    username TEXT PRIMARY KEY,
    password_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    created_by TEXT,
    last_login TEXT
);
CREATE TABLE IF NOT EXISTS admin_sessions (
    token_hash TEXT PRIMARY KEY,
    username TEXT NOT NULL REFERENCES admin_users(username) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS config_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    section TEXT NOT NULL,
    data TEXT,
    author TEXT NOT NULL,
    comment TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_config_versions_section ON config_versions(section, id);
"""


class AdminError(Exception):
    """Erro de regra do portal (credencial, bloqueio, validação), com status HTTP sugerido."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


# ============================================================================ senhas
def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${base64.b64encode(salt).decode()}${base64.b64encode(digest).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, iterations, salt, digest = stored.split("$")
        if scheme != "pbkdf2_sha256":
            return False
        calc = hashlib.pbkdf2_hmac(
            "sha256", password.encode(), base64.b64decode(salt), int(iterations)
        )
        return hmac.compare_digest(calc, base64.b64decode(digest))
    except (ValueError, TypeError):
        return False


def check_password_policy(password: str) -> None:
    if len(password) < 8:
        raise AdminError("A senha precisa ter pelo menos 8 caracteres.", 422)
    if password.isalpha() or password.isdigit():
        raise AdminError("Use letras e números (ou símbolos) na senha.", 422)


# ============================================================================ validação das seções
VALID_MAINTENANCE = {"*", "corrective", "preventive"}
VALID_MOMENT = {"*", "quote", "execution"}
VALID_WORKSTREAM = {"*", *(w.value for w in Workstream)}


def validate_section(
    section: Section,
    data: dict[str, Any],
    base: Settings,
    catalog: Catalog | None = None,
) -> dict[str, Any]:
    """Valida a seção inteira (tipos pelo Pydantic + regras de negócio) e devolve a versão normalizada.

    `catalog` é o cadastro em uso (para conferir as categorias das regras de checklist); sem ele, o dos TOML.
    """
    try:
        model = SECTION_MODEL[section].model_validate(data)
    except ValidationError as e:
        raise AdminError(
            f"Valor inválido: {pt_validation_error(e.errors())}", 422
        ) from e

    if isinstance(model, Catalog):
        return validate_catalog(model)

    if isinstance(model, UiSettings):
        return validate_ui(model, base)

    if isinstance(model, Rubric):
        if sum(model.weights.values()) != 100:
            raise AdminError(
                f"Os pesos de escopo, orçamento e fotos precisam somar 100 (hoje somam {sum(model.weights.values())}).",
                422,
            )
        if any(w < 0 for w in model.weights.values()) or any(
            not 0 <= d <= 100 for d in model.discount_by_severity.values()
        ):
            raise AdminError(
                "Pesos não podem ser negativos e descontos ficam entre 0 e 100.", 422
            )
        mins = sorted(b.score_min for b in model.bands)
        if (
            mins[0] != 0
            or len(set(mins)) != len(mins)
            or any(not 0 <= m <= 100 for m in mins)
        ):
            raise AdminError(
                "As faixas precisam começar em 0, ter mínimos diferentes e ficar entre 0 e 100.",
                422,
            )
        if set(model.finding_types) != set(base.rubric.finding_types):
            raise AdminError(
                "Os tipos de apontamento são definidos no código: dá para ativar, desativar e ajustar, mas não criar ou apagar.",
                422,
            )
        for kind, spec in model.finding_types.items():
            for other in spec.absorbs:
                target = model.finding_types.get(other)
                if (
                    other == kind
                    or target is None
                    or target.validation != spec.validation
                ):
                    name = f"“{target.description}”" if target else f"'{other}'"
                    msg = f"“{spec.description}” só pode absorver outro tipo existente da mesma validação ({name} não serve)."
                    raise AdminError(msg, 422)
        if (
            model.confidence.medium_with_n_reducers
            > model.confidence.low_with_n_reducers
        ):
            raise AdminError(
                "A confiança média precisa de menos redutores do que a baixa.", 422
            )
        rel = model.related_tickets
        if rel.show_probability > rel.min_probability:
            raise AdminError(
                "Chamados da agência: a chance que aparece no parecer precisa ser menor ou igual à que vira apontamento.",
                422,
            )
        approve, back = (
            model.max_amount_at_issue_for_approve_pct,
            model.max_amount_at_issue_for_caveats_pct,
        )
        if approve and back and back < approve:
            msg = f"O valor em questão que devolve ao fornecedor ({back:g}%) precisa ser maior que o que impede aprovar direto ({approve:g}%)."
            raise AdminError(msg, 422)
        return model.model_dump(mode="json")

    assert isinstance(model, Checklists)
    categories = set((catalog or base.catalog).codes("categories")) | {"*"}
    if set(model.attachment_categories) != set(base.checklists.attachment_categories):
        raise AdminError(
            "As categorias de anexo são definidas no código: dá para ajustar a descrição, mas não criar ou apagar.",
            422,
        )
    seen: set[tuple[str, str, str, str]] = set()
    for n, rule in enumerate(model.rules, 1):
        where = f"regra {n} ({rule_label(rule.category, rule.maintenance, rule.moment, rule.workstream)})"
        if rule.category not in categories:
            raise AdminError(f"{where}: categoria desconhecida.", 422)
        if (
            rule.maintenance not in VALID_MAINTENANCE
            or rule.moment not in VALID_MOMENT
            or rule.workstream not in VALID_WORKSTREAM
        ):
            raise AdminError(
                f"{where}: esteira, tipo de manutenção ou etapa inválidos.", 422
            )
        key = (rule.workstream, rule.category, rule.maintenance, rule.moment)
        if key in seen:
            raise AdminError(
                f"{where}: já existe outra regra para a mesma combinação.", 422
            )
        seen.add(key)
        if not rule.requirements:
            raise AdminError(
                f"{where}: precisa de pelo menos uma exigência (ou desative a regra).",
                422,
            )
        ids = [r.id for r in rule.requirements]
        if len(set(ids)) != len(ids):
            raise AdminError(f"{where}: há exigências com o mesmo identificador.", 422)
        for r in rule.requirements:
            if not re.fullmatch(r"[a-z0-9_]{2,40}", r.id):
                raise AdminError(
                    f"{where}: identificador '{r.id}' inválido (use minúsculas, números e _).",
                    422,
                )
            if not r.description.strip() or not r.accepted:
                raise AdminError(
                    f"{where}: exigência '{r.id}' precisa de descrição e de pelo menos um tipo de anexo aceito.",
                    422,
                )
            if rule.moment in ("quote", "*") and r.enabled and after_service_only(r):
                raise AdminError(
                    f"{where}: a exigência “{r.description}” só aceita foto do depois ou termo de conclusão, e na aprovação do "
                    "orçamento o serviço ainda não foi feito. Use a etapa “execução” para essa exigência.",
                    422,
                )
    return model.model_dump(mode="json")


def validate_ui(model: UiSettings, base: Settings) -> dict[str, Any]:
    """Painel: o portal não esconde a si mesmo, e a seção e o conjunto abertos ao entrar precisam estar visíveis."""
    if model.sections.admin != base.ui.sections.admin:
        raise AdminError(
            "A seção Configuração só pode ser escondida pelo arquivo config/settings.toml ([ui.sections] admin): "
            "pelo portal, ninguém conseguiria voltar atrás.",
            422,
        )
    if not model.view_visible(model.default_view):
        label = UI_VIEW_PT.get(model.default_view, model.default_view)
        raise AdminError(
            f"A seção aberta ao entrar ({label}) está escondida: mostre-a ou escolha outra.",
            422,
        )
    hidden = {d.strip() for d in model.ticket_list.hidden_datasets if d.strip()}
    if model.ticket_list.default_dataset in hidden:
        raise AdminError(
            "O conjunto aberto ao entrar está entre os escondidos: escolha outro ou mostre-o.",
            422,
        )
    data = model.model_dump(mode="json")
    data["ticket_list"]["hidden_datasets"] = sorted(hidden)
    data["notice"] = model.notice.strip()
    return data


# Nomes das chaves de [ui], para o histórico e as mensagens do portal.
UI_VIEW_PT = {
    "analysis": "Análise",
    "scenarios": "Cenários",
    "validation": "Validação",
    "metrics": "Operação",
    "admin": "Configuração",
}
UI_LABEL_PT: dict[str, str] = {
    "default_view": "Seção aberta ao entrar",
    "notice": "Aviso no topo",
    "sections.scenarios": "Seção Cenários",
    "sections.validation": "Seção Validação",
    "sections.backtest": "Backtest (em Validação)",
    "sections.metrics": "Seção Operação",
    "sections.admin": "Seção Configuração",
    "ticket_tabs.scope": "Aba Escopo",
    "ticket_tabs.related": "Aba Agência",
    "ticket_tabs.quote": "Aba Orçamento",
    "ticket_tabs.photos": "Aba Fotos",
    "ticket_tabs.documents": "Aba Documentos",
    "ticket_tabs.calls": "Aba Chamadas ao modelo",
    "run_bar.provider": "Seletor de provedor",
    "run_bar.models": "Escolha dos modelos",
    "run_bar.send_mode": "Síncrono × Lote",
    "run_bar.new_ticket": "Novo chamado",
    "run_bar.batch_import": "Cadastrar em lote",
    "ticket_list.default_dataset": "Conjunto aberto ao entrar",
    "ticket_list.hidden_datasets": "Conjuntos escondidos",
    "actions.export": "Exportar parecer",
    "actions.delete_uploaded": "Apagar chamado enviado",
    "help.environment_badge": "Selo do ambiente",
    "help.api_badge": "Selo da API",
    "help.help_menu": "Menu Ajuda",
    "help.onboarding": "Boas-vindas na primeira visita",
}


def flatten(d: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    """{"a": {"b": 1}} → {"a.b": 1} (listas ficam como valor)."""
    out: dict[str, Any] = {}
    for k, v in d.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(flatten(v, f"{key}."))
        else:
            out[key] = v
    return out


def deep_merge(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    """`base` com as chaves de `over` por cima, nível a nível (listas e valores simples substituem)."""
    out = dict(base)
    for k, v in over.items():
        out[k] = (
            deep_merge(out[k], v)
            if isinstance(v, dict) and isinstance(out.get(k), dict)
            else v
        )
    return out


def diff_from(base: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
    """Só as chaves de `data` que diferem de `base`, na mesma estrutura aninhada."""
    out: dict[str, Any] = {}
    for k, v in data.items():
        b = base.get(k)
        if isinstance(v, dict) and isinstance(b, dict):
            sub = diff_from(b, v)
            if sub:
                out[k] = sub
        elif v != b:
            out[k] = v
    return out


def describe_ui_value(key: str, v: Any) -> str:
    if isinstance(v, bool):
        return "visível" if v else "escondido"
    if key == "default_view":
        return UI_VIEW_PT.get(v, v)
    if isinstance(v, list):
        return ", ".join(v) if v else "nenhum"
    return f"“{v}”" if v else "vazio"


def validate_catalog(model: Catalog) -> dict[str, Any]:
    """Cadastro: códigos únicos e válidos, nomes preenchidos e vínculos (sintoma → categoria) existentes."""
    for kind, (one, many) in CATALOG_PT.items():
        entries = model.entries(kind)
        codes = [e.value.strip() for e in entries]
        if len(set(codes)) != len(codes):
            dup = next(c for c in codes if codes.count(c) > 1)
            raise AdminError(f"Há {many} com o mesmo código ('{dup}').", 422)
        labels = [e.label.strip().lower() for e in entries if e.enabled]
        if len(set(labels)) != len(labels):
            dup = next(
                e.label
                for e in entries
                if e.enabled and labels.count(e.label.strip().lower()) > 1
            )
            raise AdminError(f"Há {many} ativos com o mesmo nome (“{dup}”).", 422)
        for e in entries:
            if not e.label.strip():
                raise AdminError(
                    f"Todo {one} precisa de um nome ('{e.value}' está sem).", 422
                )
            if kind != "locations" and not CODE.fullmatch(e.value):
                raise AdminError(
                    f"Código '{e.value}' inválido para {one}: use de 2 a 40 letras minúsculas, números e _.",
                    422,
                )
            if kind == "symptoms" and e.workstreams:
                raise AdminError(
                    f"Só categorias e locais têm esteira (veja “{e.label}”).", 422
                )
            if kind != "symptoms" and e.categories:
                raise AdminError(
                    f"Só sintomas se ligam a categorias (veja “{e.label}”).", 422
                )
    if not [c for c in model.categories if c.enabled] or not [
        y for y in model.symptoms if y.enabled
    ]:
        raise AdminError("Deixe ao menos uma categoria e um sintoma ativos.", 422)
    known = set(model.codes("categories"))
    for sy in model.symptoms:
        if unknown := [c for c in sy.categories if c not in known]:
            raise AdminError(
                f"O sintoma “{sy.label}” está ligado a categoria inexistente: {', '.join(unknown)}.",
                422,
            )
    data = model.model_dump(mode="json")
    for kind in CATALOG_PT:
        for e in data[kind]:
            e["value"], e["label"] = e["value"].strip(), e["label"].strip()
    return data


# ============================================================================ resumo das mudanças (histórico)
# Parâmetros numéricos da régua → nome em português (histórico do portal).
FIELD_PT = {
    "price_tolerance_pct": "Tolerância de preço (%)",
    "photo_date_tolerance_days": "Tolerância da data da foto (dias)",
    "spreadsheet_value_tolerance": "Tolerância de valor da planilha (R$)",
    "hash_max_distance": "Distância máxima de semelhança das fotos",
    "hash_max_distance_low_detail": "Distância máxima de semelhança (foto com pouco detalhe)",
    "hash_min_detail": "Detalhe mínimo da foto",
    "relevant_amount_at_issue_pct": "Valor em questão que limita a nota de Orçamento (% do orçamento)",
    "max_amount_at_issue_for_caveats_pct": "Valor em questão que devolve ao fornecedor (% do orçamento)",
    "proportional_floor": "Piso do desconto proporcional (fração da severidade)",
    "photo_quantity_tolerance_pct": "Tolerância da quantidade sobre as fotos (%)",
    "max_amount_at_issue_for_approve_pct": "Valor em questão que impede aprovar direto (% do orçamento)",
    "market_price_tolerance_pct": "Tolerância sobre o preço de mercado (%)",
}


# Parâmetros da comparação com chamados da mesma agência ([rubric.related_tickets]) → português (histórico do portal).
RELATED_PT = {
    "enabled": "ativa",
    "window_days": "janela (dias)",
    "include_still_open": "inclui os ainda abertos",
    "closed_statuses": "situações de encerrado",
    "min_probability": "chance que vira apontamento (%)",
    "show_probability": "chance que aparece no parecer (%)",
    "max_candidates": "máximo de chamados comparados",
}


# Como o desconto de um tipo cresce com o que foi enviado (régua: extent) → português.
EXTENT_PT = {
    "value": "valor em questão",
    "photos": "fotos atingidas",
    "items": "itens atingidos",
    "documents": "documentos atingidos",
    "services": "serviços pedidos sem item",
    "whole": "chamado inteiro",
}


def rule_label(
    category: str, maintenance: str, moment: str, workstream: str = "*"
) -> str:
    """Regra do checklist em português: "Pintura / qualquer manutenção / atestação do serviço" (+ " / SETA")."""
    cat = "qualquer categoria" if category == "*" else Category(category).label
    man = (
        "qualquer manutenção"
        if maintenance == "*"
        else MAINTENANCE_PT.get(maintenance, maintenance)
    )
    mom = "qualquer etapa" if moment == "*" else MOMENT_PT.get(moment, moment)
    return f"{cat} / {man} / {mom}" + ("" if workstream == "*" else f" / {workstream}")


def describe_changes(
    section: Section, before: dict[str, Any], after: dict[str, Any]
) -> list[str]:
    """Frases curtas com o que mudou entre duas versões da seção, para o histórico."""
    out: list[str] = []
    if section == "rubric":
        for kind, a in after.get("finding_types", {}).items():
            b = before.get("finding_types", {}).get(kind, {})
            name = a.get("description", kind)
            if b.get("enabled", True) != a.get("enabled", True):
                out.append(
                    f"{'Ativou' if a.get('enabled', True) else 'Desativou'} “{name}”"
                )
            if b.get("severity") != a.get("severity"):
                out.append(
                    f"“{name}”: severidade {SEVERITY_PT.get(b.get('severity'), b.get('severity'))} → {SEVERITY_PT.get(a['severity'], a['severity'])}"
                )
            if b.get("phase") != a.get("phase"):
                out.append(f"“{name}”: fase {b.get('phase')} → {a.get('phase')}")
            if b.get("extent", "whole") != a.get("extent", "whole"):
                out.append(
                    f"“{name}”: proporcional a {EXTENT_PT.get(a.get('extent', 'whole'), a.get('extent'))}"
                )
            for flag, label in (
                ("lock", "trava"),
                ("reduces_confidence", "reduz confiança"),
                ("returns", "devolve ao fornecedor"),
                ("review", "pede conferência"),
            ):
                if bool(b.get(flag)) != bool(a.get(flag)):
                    out.append(
                        f"“{name}”: {label} {'ligada' if a.get(flag) else 'desligada'}"
                    )
            if sorted(b.get("absorbs", [])) != sorted(a.get("absorbs", [])):
                types = after.get("finding_types", {})
                absorbed = [
                    f"“{types.get(k, {}).get('description', k)}”"
                    for k in a.get("absorbs", [])
                ]
                out.append(f"“{name}”: absorve {', '.join(absorbed) or 'nenhum'}")
            ob, oa = b.get("by_workstream") or {}, a.get("by_workstream") or {}
            for ws in sorted(set(ob) | set(oa)):
                wb, wa = ob.get(ws) or {}, oa.get(ws) or {}
                if wb == wa:
                    continue
                if not any(v is not None for v in wa.values()):
                    out.append(f"“{name}” em {ws}: volta ao padrão")
                    continue
                if wa.get("enabled") is not None and wa.get("enabled") != wb.get(
                    "enabled"
                ):
                    out.append(
                        f"“{name}” em {ws}: {'ativa' if wa['enabled'] else 'desativada'}"
                    )
                if wa.get("severity") and wa.get("severity") != wb.get("severity"):
                    out.append(
                        f"“{name}” em {ws}: severidade {SEVERITY_PT.get(wa['severity'], wa['severity'])}"
                    )
        for key, label in (
            ("weights", "Pesos"),
            ("discount_by_severity", "Descontos por severidade"),
            ("bands", "Faixas"),
            ("confidence", "Confiança"),
        ):
            if before.get(key) != after.get(key):
                out.append(f"{label} alterados")
        for key, label in FIELD_PT.items():
            if before.get(key) != after.get(key):
                out.append(f"{label}: {before.get(key)} → {after.get(key)}")
        rb, ra = before.get("related_tickets") or {}, after.get("related_tickets") or {}
        for key, label in RELATED_PT.items():
            if rb.get(key) != ra.get(key):
                out.append(
                    f"Chamados da agência, {label}: {rb.get(key)} → {ra.get(key)}"
                )
    elif section == "ui":
        fb, fa = flatten(before), flatten(after)
        for k, a in fa.items():
            if fb.get(k) != a:
                out.append(
                    f"{UI_LABEL_PT.get(k, k)}: {describe_ui_value(k, fb.get(k))} → {describe_ui_value(k, a)}"
                )
    elif section == "catalog":
        for kind, (one, _) in CATALOG_PT.items():
            eb = {e["value"]: e for e in before.get(kind, [])}
            ea = {e["value"]: e for e in after.get(kind, [])}
            for v in ea.keys() - eb.keys():
                out.append(f"Novo {one}: “{ea[v]['label']}”")
            for v in eb.keys() - ea.keys():
                out.append(f"Apagou o {one} “{eb[v]['label']}”")
            for v in ea.keys() & eb.keys():
                a, b = ea[v], eb[v]
                if a["label"] != b["label"]:
                    out.append(f"Renomeou o {one} “{b['label']}” para “{a['label']}”")
                if a.get("enabled", True) != b.get("enabled", True):
                    out.append(
                        f"{'Ativou' if a.get('enabled', True) else 'Desativou'} o {one} “{a['label']}”"
                    )
                if sorted(a.get("workstreams", [])) != sorted(b.get("workstreams", [])):
                    out.append(
                        f"“{a['label']}”: esteira {' e '.join(a.get('workstreams') or ['SETA', 'SISR'])}"
                    )
                if sorted(a.get("categories", [])) != sorted(b.get("categories", [])):
                    out.append(f"“{a['label']}”: categorias em que vale alteradas")
    else:

        def key(r: dict) -> str:
            return rule_label(
                r["category"], r["maintenance"], r["moment"], r.get("workstream", "*")
            )

        rb = {key(r): r for r in before.get("rules", [])}
        ra = {key(r): r for r in after.get("rules", [])}
        for k in ra.keys() - rb.keys():
            out.append(f"Nova regra {k}")
        for k in rb.keys() - ra.keys():
            out.append(f"Removeu a regra {k}")
        for k in ra.keys() & rb.keys():
            a, b = ra[k], rb[k]
            if a.get("enabled", True) != b.get("enabled", True):
                out.append(
                    f"{'Ativou' if a.get('enabled', True) else 'Desativou'} a regra {k}"
                )
            qa = {q["id"]: q for q in a["requirements"]}
            qb = {q["id"]: q for q in b["requirements"]}
            for q in qa.keys() - qb.keys():
                out.append(f"{k}: nova exigência “{qa[q]['description']}”")
            for q in qb.keys() - qa.keys():
                out.append(f"{k}: removeu “{qb[q]['description']}”")
            for q in qa.keys() & qb.keys():
                if qa[q].get("enabled", True) != qb[q].get("enabled", True):
                    out.append(
                        f"{k}: {'ativou' if qa[q].get('enabled', True) else 'desativou'} “{qa[q]['description']}”"
                    )
                elif qa[q] != qb[q]:
                    out.append(f"{k}: alterou “{qa[q]['description']}”")
        if before.get("attachment_categories") != after.get("attachment_categories"):
            out.append("Descrições das categorias de anexo alteradas")
    return out or ["Sem mudanças de conteúdo"]


# ============================================================================ armazenamento
class AdminStore:
    """Usuários, sessões e versões de configuração no mesmo banco do painel."""

    def __init__(self, database: Database, settings: AdminSettings):
        self.db = database
        self.settings = settings
        self._failures: dict[str, tuple[int, datetime]] = {}
        self._lock = threading.Lock()
        with self.db._transaction() as con:
            con.executescript(SCHEMA)
            for seed in settings.seed_users:
                con.execute(
                    "INSERT OR IGNORE INTO admin_users(username, password_hash, created_at, created_by) VALUES (?, ?, ?, 'config')",
                    (
                        seed.username.lower(),
                        seed.password_hash,
                        datetime.now().isoformat(timespec="seconds"),
                    ),
                )

    # ------------------------------------------------------------------ autenticação
    def login(self, username: str, password: str) -> tuple[str, datetime]:
        user = username.strip().lower()
        with self._lock:
            count, until = self._failures.get(user, (0, datetime.min))
            if until > datetime.now():
                minutes = max(1, round((until - datetime.now()).total_seconds() / 60))
                raise AdminError(
                    f"Muitas tentativas. Tente de novo em {minutes} min.", 429
                )
        row = self.db._rows(
            "SELECT password_hash FROM admin_users WHERE username = ?", (user,)
        )
        if not row or not verify_password(password, row[0]["password_hash"]):
            with self._lock:
                count += 1
                lock = (
                    datetime.now() + timedelta(minutes=self.settings.lockout_minutes)
                    if count >= self.settings.max_failed_logins
                    else datetime.min
                )
                self._failures[user] = (0 if lock > datetime.now() else count, lock)
            raise AdminError("Usuário ou senha incorretos.", 401)
        with self._lock:
            self._failures.pop(user, None)
        token = secrets.token_urlsafe(32)
        now = datetime.now()
        expires = now + timedelta(hours=self.settings.session_hours)
        with self.db._transaction() as con:
            con.execute(
                "DELETE FROM admin_sessions WHERE expires_at < ?", (now.isoformat(),)
            )
            con.execute(
                "INSERT INTO admin_sessions VALUES (?, ?, ?, ?)",
                (self._digest(token), user, now.isoformat(), expires.isoformat()),
            )
            con.execute(
                "UPDATE admin_users SET last_login = ? WHERE username = ?",
                (now.isoformat(timespec="seconds"), user),
            )
        return token, expires

    def user_for(self, token: str | None) -> str | None:
        if not token:
            return None
        rows = self.db._rows(
            "SELECT username, expires_at FROM admin_sessions WHERE token_hash = ?",
            (self._digest(token),),
        )
        if not rows or datetime.fromisoformat(rows[0]["expires_at"]) < datetime.now():
            return None
        return rows[0]["username"]

    def logout(self, token: str) -> None:
        with self.db._transaction() as con:
            con.execute(
                "DELETE FROM admin_sessions WHERE token_hash = ?",
                (self._digest(token),),
            )

    @staticmethod
    def _digest(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    # ------------------------------------------------------------------ usuários
    def users(self) -> list[dict[str, Any]]:
        return self.db._rows(
            "SELECT username, created_at, created_by, last_login FROM admin_users ORDER BY username"
        )

    def add_user(self, username: str, password: str, by: str) -> None:
        user = username.strip().lower()
        if not USERNAME.fullmatch(user):
            raise AdminError(
                "Usuário: 3 a 40 caracteres, só minúsculas, números, ponto, hífen ou _.",
                422,
            )
        check_password_policy(password)
        if self.db._rows("SELECT 1 FROM admin_users WHERE username = ?", (user,)):
            raise AdminError("Esse usuário já existe.", 409)
        with self.db._transaction() as con:
            con.execute(
                "INSERT INTO admin_users(username, password_hash, created_at, created_by) VALUES (?, ?, ?, ?)",
                (
                    user,
                    hash_password(password),
                    datetime.now().isoformat(timespec="seconds"),
                    by,
                ),
            )

    def change_password(self, username: str, current: str, new: str) -> None:
        row = self.db._rows(
            "SELECT password_hash FROM admin_users WHERE username = ?", (username,)
        )
        if not row or not verify_password(current, row[0]["password_hash"]):
            raise AdminError("A senha atual não confere.", 403)
        check_password_policy(new)
        if current == new:
            raise AdminError("A nova senha precisa ser diferente da atual.", 422)
        with self.db._transaction() as con:
            con.execute(
                "UPDATE admin_users SET password_hash = ? WHERE username = ?",
                (hash_password(new), username),
            )
            con.execute(
                "DELETE FROM admin_sessions WHERE username = ?", (username,)
            )  # derruba as outras sessões

    # ------------------------------------------------------------------ versões de configuração
    def latest(self, section: Section) -> dict[str, Any] | None:
        rows = self.db._rows(
            "SELECT id, data FROM config_versions WHERE section = ? ORDER BY id DESC LIMIT 1",
            (section,),
        )
        return (
            {
                "id": rows[0]["id"],
                "data": json.loads(rows[0]["data"]) if rows[0]["data"] else None,
            }
            if rows
            else None
        )

    def history(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = self.db._rows(
            "SELECT id, section, author, comment, summary, created_at, data IS NULL AS is_default FROM config_versions ORDER BY id DESC LIMIT ?",
            (limit,),
        )
        for r in rows:
            r["summary"] = json.loads(r["summary"])
            r["is_default"] = bool(r["is_default"])
        return rows

    def version(self, vid: int) -> dict[str, Any]:
        rows = self.db._rows(
            "SELECT id, section, data FROM config_versions WHERE id = ?", (vid,)
        )
        if not rows:
            raise AdminError("Versão não encontrada.", 404)
        return {
            "id": rows[0]["id"],
            "section": rows[0]["section"],
            "data": json.loads(rows[0]["data"]) if rows[0]["data"] else None,
        }

    def save(
        self,
        section: Section,
        data: dict[str, Any] | None,
        base: Settings,
        author: str,
        comment: str,
    ) -> int:
        """Grava uma versão da seção (None = voltar ao padrão dos TOML) e devolve o id."""
        if not comment.strip():
            raise AdminError(
                "Descreva o motivo da alteração: ele fica no histórico.", 422
            )
        before = self.section_data(section, base)
        catalog = Catalog.model_validate(self.section_data("catalog", base))
        if section == "catalog" and data is not None:
            data = {
                k: v for k, v in data.items() if k != REMOVED_KEY
            }  # restaurar uma versão antiga traz a marcação junto
        if section == "ui" and data is not None:
            # aceita a seção inteira ou só as chaves mudadas (versões salvas guardam só a diferença)
            data = deep_merge(self.base_data(section, base), data)
        normalized = (
            validate_section(section, data, base, catalog) if data is not None else None
        )
        after = normalized if normalized is not None else self.base_data(section, base)
        stored = normalized
        if section == "ui" and normalized is not None:
            # só o que difere do arquivo: o resto continua seguindo o TOML do ambiente; igual ao arquivo = padrão
            stored = diff_from(self.base_data(section, base), normalized) or None
        if section == "catalog":
            self.check_removed_codes(before, after, base)
            if (
                normalized is not None
            ):  # o que saiu do padrão fica marcado, para não voltar quando o arquivo ganhar itens novos
                stored = {
                    **normalized,
                    REMOVED_KEY: removed_from_base(base, normalized),
                }
        summary = (
            describe_changes(section, before, after)
            if normalized is not None
            else ["Voltou ao padrão dos arquivos de configuração"]
        )
        if section == "ui" and normalized is not None and stored is None:
            summary = [*summary, "Ficou igual ao arquivo: voltou ao padrão"]
        with self.db._transaction() as con:
            cur = con.execute(
                "INSERT INTO config_versions(section, data, author, comment, summary, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    section,
                    (
                        json.dumps(stored, ensure_ascii=False)
                        if stored is not None
                        else None
                    ),
                    author,
                    comment.strip()[:500],
                    json.dumps(summary, ensure_ascii=False),
                    datetime.now().isoformat(timespec="seconds"),
                ),
            )
            return int(cur.lastrowid)

    def check_removed_codes(
        self, before: dict[str, Any], after: dict[str, Any], base: Settings
    ) -> None:
        """Só deixa apagar do cadastro o que nenhum chamado, gabarito ou regra de checklist usa (o resto, desative)."""
        usage = catalog_usage(base, self.section_data("checklists", base))
        for kind, (one, _) in CATALOG_PT.items():
            removed = {e["value"] for e in before.get(kind, [])} - {
                e["value"] for e in after.get(kind, [])
            }
            for code in sorted(removed):
                n = usage[kind].get(code, {})
                if any(n.values()):
                    where = ", ".join(f"{v} {USAGE_PT[k]}" for k, v in n.items() if v)
                    label = next(e["label"] for e in before[kind] if e["value"] == code)
                    raise AdminError(
                        f"O {one} “{label}” não pode ser apagado: está em uso ({where}). Desative-o em vez de apagar.",
                        409,
                    )

    @staticmethod
    def base_data(section: Section, base: Settings) -> dict[str, Any]:
        return getattr(base, section).model_dump(mode="json")

    def section_data(self, section: Section, base: Settings) -> dict[str, Any]:
        latest = self.latest(section)
        if not latest or latest["data"] is None:
            return self.base_data(section, base)
        data = dict(latest["data"])
        if section == "ui":
            return self.merge_ui(base, data)
        if section == "rubric":
            data["finding_types"] = self.merge_finding_types(
                base, data.get("finding_types", {})
            )
        if section == "catalog":
            data = merge_catalog(base, data)
        if (
            section == "checklists"
        ):  # tipo de anexo novo no código entra também nas versões salvas antes dele
            data["attachment_categories"] = {
                **base.checklists.attachment_categories,
                **data.get("attachment_categories", {}),
            }
        return data

    @staticmethod
    def merge_ui(base: Settings, saved: dict[str, Any]) -> dict[str, Any]:
        """Painel: o TOML do ambiente com as chaves mudadas pelo portal por cima.

        Uma chave que saiu do código é descartada (não derruba a validação); a Configuração segue sempre o arquivo.
        """
        base_data = base.ui.model_dump(mode="json")
        merged = deep_merge(base_data, saved)
        known = set(flatten(base_data))
        flat = {k: v for k, v in flatten(merged).items() if k in known}
        flat["sections.admin"] = base.ui.sections.admin
        out: dict[str, Any] = {}
        for k, v in flat.items():
            *parents, leaf = k.split(".")
            node = out
            for p in parents:
                node = node.setdefault(p, {})
            node[leaf] = v
        return out

    @staticmethod
    def merge_finding_types(base: Settings, saved: dict[str, Any]) -> dict[str, Any]:
        """Tipos de apontamento da versão salva, completados pelo código.

        Os tipos são definidos no código: um tipo novo (ou um campo novo, como `absorbs`) que não existia quando a
        versão foi salva vem do TOML; um tipo que saiu do código é descartado.
        """
        out = {}
        for kind, spec in base.rubric.finding_types.items():
            out[kind] = {**spec.model_dump(mode="json"), **saved.get(kind, {})}
        return out

    def apply(self, base: Settings) -> Settings:
        """Configuração efetiva: os TOML com a última versão salva de cada seção por cima (o cadastro passa a valer).

        A régua ganha a versão "<versão do TOML>+portal.<id>"; tipos de apontamento, cadastro e categorias de
        anexo são mesclados com o padrão (o que entrou no TOML depois da versão salva também aparece).

        Args:
            base: configuração pura dos TOML.

        Returns:
            A configuração efetiva (a própria `base` se nada foi salvo). O cadastro dela passa a valer no processo.
        """
        changes: dict[str, Any] = {}
        for section in SECTIONS:
            # Última versão salva da seção; data None significa "restaurado para o padrão" (vale o TOML).
            latest = self.latest(section)
            if latest and latest["data"] is not None:
                data = dict(latest["data"])
                if section == "ui":
                    changes[section] = self.merge_ui(base, data)
                    continue
                if section == "rubric":  # a versão da régua mostra que veio do portal
                    data["version"] = f"{base.rubric.version}+portal.{latest['id']}"
                    data["finding_types"] = self.merge_finding_types(
                        base, data.get("finding_types", {})
                    )
                if section == "catalog":
                    data = merge_catalog(base, data)
                if section == "checklists":
                    data["attachment_categories"] = {
                        **base.checklists.attachment_categories,
                        **data.get("attachment_categories", {}),
                    }
                changes[section] = data
        # Troca as seções inteiras de uma vez e revalida; o cadastro resultante passa a valer no processo.
        cfg = base.with_overrides(**changes) if changes else base
        use_catalog(cfg.catalog)
        return cfg


USAGE_PT = {
    "tickets": "chamado(s)",
    "ground_truth": "gabarito(s)",
    "rules": "regra(s) de checklist",
}
REMOVED_KEY = (
    "removed"  # na versão salva do cadastro: códigos do padrão que o portal apagou
)


def removed_from_base(base: Settings, data: dict[str, Any]) -> dict[str, list[str]]:
    """Códigos do cadastro padrão (TOML) que não estão na versão salva, por tipo."""
    return {
        k: sorted(set(base.catalog.codes(k)) - {e["value"] for e in data.get(k, [])})
        for k in CATALOG_PT
    }


def merge_catalog(base: Settings, saved: dict[str, Any]) -> dict[str, Any]:
    """Cadastro salvo pelo portal com os itens novos do padrão (TOML) acrescentados.

    A versão salva vale para os itens que ela tem (nome, ativo, vínculos). Um item que entrou no arquivo depois que a
    versão foi salva aparece também; um item que o portal apagou (marcado em `removed`) continua fora.
    """
    removed = saved.get(REMOVED_KEY) or {}
    out: dict[str, Any] = {}
    for kind in CATALOG_PT:
        entries = list(saved.get(kind, []))
        have = {e["value"] for e in entries}
        gone = set(removed.get(kind, []))
        entries += [
            e.model_dump(mode="json")
            for e in base.catalog.entries(kind)
            if e.value not in have and e.value not in gone
        ]
        out[kind] = entries
    return out


def catalog_usage(
    cfg: Settings, checklists: dict[str, Any]
) -> dict[str, dict[str, dict[str, int]]]:
    """Onde cada código do cadastro aparece: chamados (atuais e histórico), gabaritos e regras de checklist."""
    out: dict[str, dict[str, dict[str, int]]] = {k: {} for k in CATALOG_PT}

    def bump(kind: str, code: str, where: str) -> None:
        if code:
            out[kind].setdefault(code, dict.fromkeys(USAGE_PT, 0))[where] += 1

    for folder in (cfg.tickets_dir, cfg.history_dir):
        for f in sorted(folder.glob("*/ticket.json")) if folder.exists() else []:
            try:
                t = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            bump("categories", t.get("category", ""), "tickets")
            bump("symptoms", t.get("symptom", ""), "tickets")
            bump("locations", (t.get("branch") or {}).get("environment", ""), "tickets")
    for f in (
        sorted(cfg.ground_truth_dir.glob("*.json"))
        if cfg.ground_truth_dir.exists()
        else []
    ):
        try:
            g = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        bump("categories", g.get("category", ""), "ground_truth")
        bump("symptoms", g.get("symptom", ""), "ground_truth")
    for r in checklists.get("rules", []):
        if r.get("category", "*") != "*":
            bump("categories", r["category"], "rules")
    return out


def apply_saved_config(cfg: Settings) -> Settings:
    """Atalho para a linha de comando: aplica as versões salvas no portal, se houver banco.

    Args:
        cfg: configuração pura dos TOML.

    Returns:
        A configuração efetiva (`AdminStore.apply`); a própria `cfg` se o arquivo do banco não existe.
    """
    if not cfg.database_file.exists():
        return cfg
    return AdminStore(Database(cfg.database_file), cfg.admin).apply(cfg)
