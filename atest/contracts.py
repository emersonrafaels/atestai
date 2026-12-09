"""Contratos dos fornecedores: o que a manutenção contratada já cobre, preços contratados e o objeto do contrato.

Cada empresa tem um contrato em PDF por produto (a categoria do chamado: Elétrica, Civil, Tesouraria segura…). O
contrato é extraído UMA vez, no admin: o texto do PDF vai ao modelo (`contract_extraction`), a pessoa revisa as
coberturas e os preços e publica uma versão. A análise só consulta o contrato publicado; não lê o PDF de novo.

Na análise (`ContractStage`, logo depois do orçamento):
- acha o contrato pelo CNPJ (ou, sem CNPJ, pelo nome) do fornecedor + a categoria do chamado, vigente na abertura;
- sem contrato: só fica registrado no parecer, sem desconto e sem chamada ao modelo;
- com contrato: o modelo cruza cada item com as coberturas e os preços numerados (`contract_check`), e a régua decide:
  `item_covered_by_contract` (item já incluído), `limited_contract_coverage` (incluído até um limite),
  `price_above_contract` (acima do preço contratado; o preço contratado tem prioridade sobre a LPU) e
  `service_outside_contract` (o serviço pedido não é do objeto do contrato).
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import re
import shutil
import threading
from datetime import date, datetime
from pathlib import Path
from typing import Literal

from pydantic import Field

from .analysis import AnalysisContext, AnalysisStage
from .documents import parse_date
from .domain import (
    ContractCheck,
    DomainModel,
    EvaluatedItem,
    Finding,
    Match,
    Stage,
    Supplier,
    current_catalog,
)
from .formatting import brl, normalize_text, same_unit
from .llm import LlmSession
from .llm_schemas import ContractExtraction, ContractReview, CoverageKind, CoverageStatus
from .observability import event
from .providers import ProviderError, TextPart
from .quote import amount_at_issue

log = logging.getLogger(__name__)

MAX_PDF_CHARS = 180_000  # texto do contrato enviado ao modelo na extração (contratos longos são cortados)
KIND_PT = {"service": "serviço", "part": "peça", "labor": "mão de obra"}
COVERED_PT = {"included": "incluído", "excluded": "excluído", "limited": "com limite"}


# ============================================================================ modelos
class Coverage(DomainModel):
    """O que o contrato inclui, exclui ou limita, com a fonte (cláusula, página e trecho literal)."""

    what: str
    kind: CoverageKind = "service"
    covered: CoverageStatus = "included"
    limit: str = ""
    clause: str = ""
    page: int = 0
    excerpt: str = ""
    check: bool = Field(False, description="o trecho não foi achado no texto da página: conferir no PDF")


class ContractPrice(DomainModel):
    """Preço contratado de um serviço ou peça."""

    description: str
    unit: str = ""
    price: float = Field(ge=0)
    clause: str = ""
    page: int = 0
    excerpt: str = ""
    check: bool = False


class Contract(DomainModel):
    """Uma versão de um contrato. Versões do mesmo contrato têm a mesma `key`; vale a publicada mais recente."""

    id: str = ""  # "<chave>.v<NNN>"
    key: str = ""
    status: Literal["draft", "published"] = "draft"
    supplier_name: str = ""
    supplier_cnpj: str = ""
    categories: list[str] = Field(default_factory=list)
    workstream: str = ""
    valid_from: date | None = None
    valid_to: date | None = None
    version: str = ""
    object: str = ""
    coverages: list[Coverage] = Field(default_factory=list)
    prices: list[ContractPrice] = Field(default_factory=list)
    pdf_sha: str = ""
    pdf_name: str = ""
    author: str = ""
    created_at: datetime | None = None
    published_at: datetime | None = None

    def ref(self, **extra) -> ContractCheck:
        """O que vai para o parecer."""
        return ContractCheck(
            found=True,
            contract_id=self.id,
            key=self.key,
            version=self.version,
            supplier_name=self.supplier_name,
            categories=self.categories,
            valid_from=self.valid_from,
            valid_to=self.valid_to,
            object=self.object,
            pdf_sha=self.pdf_sha,
            pdf_name=self.pdf_name,
            **extra,
        )


def digits(text: str) -> str:
    return re.sub(r"\D", "", text or "")


def same_supplier(contract: Contract, supplier: Supplier) -> bool:
    """CNPJ igual (só dígitos) quando os dois têm; senão o nome normalizado igual."""
    a, b = digits(contract.supplier_cnpj), digits(supplier.cnpj)
    if a and b:
        return a == b
    return bool(contract.supplier_name.strip()) and normalize_text(contract.supplier_name) == normalize_text(supplier.name)


def in_force(contract: Contract, day: date) -> bool:
    return (contract.valid_from is None or contract.valid_from <= day) and (
        contract.valid_to is None or day <= contract.valid_to
    )


# ============================================================================ armazenamento
# data/references/contracts/<chave>/
#     v001.json, v002.json …   uma versão por arquivo (rascunho ou publicada), versionadas no git
#     <sha256[:16]>.pdf        o PDF de onde a versão foi extraída
_PART = r"[a-z0-9][a-z0-9-]{0,80}"
_KEY = re.compile(rf"^{_PART}/{_PART}$")  # "<empresa>/<data>": a pasta da empresa e, dentro dela, a do contrato
_VERSION = re.compile(r"^v(\d{3,})\.json$")


class ContractError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def slug(text: str) -> str:
    return re.sub(r"-+", "-", normalize_text(text).replace(" ", "-")).strip("-")[:50]


class ContractStore:
    """Contratos em arquivos versionados: uma pasta por empresa, dentro dela uma por contrato, com um JSON por versão
    e o PDF ao lado.

    Rascunho é editado no próprio arquivo; editar uma versão publicada cria o próximo vNNN como rascunho, e a anterior
    fica para os pareceres que a usaram. A chave é "<empresa>/<data>" e o id de uma versão é "<chave>.v<NNN>".
    """

    def __init__(self, root: Path):
        self.root = Path(root)
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ caminhos
    @staticmethod
    def _parse(cid: str) -> tuple[str, int]:
        key, _, n = cid.rpartition(".v")
        if not _KEY.match(key) or not n.isdigit():
            raise ContractError("Contrato não encontrado.", 404)
        return key, int(n)

    def _file(self, key: str, n: int) -> Path:
        return self.root / key / f"v{n:03d}.json"

    def _versions(self, key: str) -> list[int]:
        folder = self.root / key
        if not folder.is_dir():
            return []
        return sorted(int(m.group(1)) for p in folder.iterdir() if (m := _VERSION.match(p.name)))

    def _read(self, key: str, n: int) -> Contract:
        data = json.loads(self._file(key, n).read_text(encoding="utf-8"))
        return Contract.model_validate({**data, "id": f"{key}.v{n:03d}", "key": key})

    def _write(self, c: Contract, n: int) -> Contract:
        path = self._file(c.key, n)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(c.model_dump(mode="json", exclude={"id"}), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(path)  # gravação atômica: quem lê nunca vê o arquivo pela metade
        return self._read(c.key, n)

    # ------------------------------------------------------------------ PDF
    def pdf(self, sha: str) -> tuple[str, bytes] | None:
        """O PDF pelo sha256 (nome e conteúdo), procurando nas pastas dos contratos."""
        if not re.fullmatch(r"[0-9a-f]{16,64}", sha) or not self.root.is_dir():
            return None
        for path in self.root.glob(f"*/*/{sha[:16]}.pdf"):
            name = next((c.pdf_name for c in self.all() if c.pdf_sha == sha and c.pdf_name), path.name)
            return name, path.read_bytes()
        return None

    # ------------------------------------------------------------------ versões
    def get(self, cid: str) -> Contract:
        key, n = self._parse(cid)
        if not self._file(key, n).is_file():
            raise ContractError("Contrato não encontrado.", 404)
        return self._read(key, n)

    def all(self) -> list[Contract]:
        """Todas as versões, da mais nova para a mais antiga."""
        if not self.root.is_dir():
            return []
        keys = [f"{e.name}/{d.name}" for e in self.root.iterdir() if e.is_dir() for d in e.iterdir() if d.is_dir()]
        out = [self._read(key, n) for key in keys if _KEY.match(key) for n in self._versions(key)]
        return sorted(out, key=lambda c: (c.created_at or datetime.min, c.id), reverse=True)

    def create(self, c: Contract, author: str, pdf: tuple[bytes, str] | None = None) -> Contract:
        """Novo rascunho. Sem `key`, é um contrato novo: fica na pasta da empresa (nome do fornecedor; sem nome, o CNPJ),
        numa pasta com a data.

        Args:
            pdf: (conteúdo, nome do arquivo) do contrato, guardado na pasta dele.
        """
        with self._lock:
            key = c.key
            if not key:  # contrato novo: pasta própria, mesmo com dois envios do mesmo fornecedor no mesmo segundo
                company = slug(c.supplier_name) or digits(c.supplier_cnpj) or "sem-nome"
                base = f"{company}/{datetime.now():%Y%m%d-%H%M%S}"
                key, i = base, 1
                while (self.root / key).exists():
                    i += 1
                    key = f"{base}-{i}"
            update: dict = {"key": key, "status": "draft", "author": author, "created_at": datetime.now(), "published_at": None}
            if pdf is not None:
                content, name = pdf
                sha = hashlib.sha256(content).hexdigest()
                (self.root / key).mkdir(parents=True, exist_ok=True)
                (self.root / key / f"{sha[:16]}.pdf").write_bytes(content)
                update |= {"pdf_sha": sha, "pdf_name": name}
            n = (self._versions(key) or [0])[-1] + 1
            return self._write(c.model_copy(update=update), n)

    def save(self, cid: str, data: Contract, author: str) -> Contract:
        """Salva a edição. Rascunho é alterado no lugar; publicado vira o próximo vNNN como rascunho."""
        with self._lock:
            current = self.get(cid)
            update = {"key": current.key, "pdf_sha": data.pdf_sha or current.pdf_sha, "pdf_name": data.pdf_name or current.pdf_name}
            if current.status == "draft":
                keep = {"status": "draft", "author": author, "created_at": current.created_at, "published_at": None}
                draft = data.model_copy(update={**update, **keep})
                return self._write(draft, self._parse(cid)[1])
            return self.create(data.model_copy(update=update), author)

    def publish(self, cid: str, author: str) -> Contract:
        with self._lock:
            c = self.get(cid)
            if not c.supplier_name.strip() and not digits(c.supplier_cnpj):
                raise ContractError("Informe o nome ou o CNPJ do fornecedor antes de publicar.")
            if not c.categories:
                raise ContractError("Informe ao menos uma categoria (o produto do contrato) antes de publicar.")
            return self._write(c.model_copy(update={"status": "published", "author": author, "published_at": datetime.now()}), self._parse(cid)[1])

    def delete(self, cid: str) -> None:
        """Apaga um rascunho; sem versões na pasta, a pasta (e o PDF) também sai, e a da empresa, se ficar vazia."""
        with self._lock:
            c = self.get(cid)
            if c.status != "draft":
                raise ContractError("Só rascunhos podem ser apagados; a versão publicada fica para os pareceres que a usaram.")
            key, n = self._parse(cid)
            self._file(key, n).unlink()
            if not self._versions(key):
                shutil.rmtree(self.root / key, ignore_errors=True)
                company = (self.root / key).parent
                if company.is_dir() and not any(company.iterdir()):
                    company.rmdir()

    def find(self, supplier: Supplier, category: str, day: date) -> Contract | None:
        """Contrato publicado do fornecedor para a categoria, vigente no dia; de cada contrato vale a versão publicada mais nova."""
        latest: dict[str, Contract] = {}
        for c in self.all():  # da mais nova para a mais antiga
            if c.status == "published" and c.key not in latest:
                latest[c.key] = c
        found = [c for c in latest.values() if same_supplier(c, supplier) and category in c.categories and in_force(c, day)]
        return max(found, key=lambda c: c.published_at or datetime.min) if found else None


# ============================================================================ extração (admin)
def pdf_pages(content: bytes) -> list[str]:
    """Texto de cada página do PDF (vazio para página sem texto)."""
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(content))
        return [(p.extract_text() or "").strip() for p in reader.pages]
    except Exception as e:  # PDF corrompido ou protegido: a mensagem vai para a tela
        raise ContractError(f"Não foi possível ler o PDF: {e}") from e


def _found(excerpt: str, pages: list[str], page: int) -> bool:
    """O trecho está no texto (na página indicada ou, se ela estiver errada, em qualquer página)?"""
    needle = normalize_text(excerpt)[:120]
    if not needle:
        return False
    texts = [pages[page - 1]] if 1 <= page <= len(pages) else []
    return any(needle in normalize_text(t) for t in texts + pages)


def extract_contract(session: LlmSession, content: bytes, name: str) -> Contract:
    """Lê o PDF e pede ao modelo coberturas, preços, objeto e vigência; a régua limpa o que veio.

    Returns:
        Um rascunho (sem id), com cada trecho que não aparece no texto do PDF marcado para conferir.

    Raises:
        ContractError: PDF ilegível ou sem texto (contrato escaneado precisa de outra via).
        ProviderError: erro do provedor.
    """
    pages = pdf_pages(content)
    if not any(pages):
        raise ContractError("O PDF não tem texto selecionável (parece escaneado). Envie a versão digital do contrato.")
    text = "\n\n".join(f"[página {n}]\n{t}" for n, t in enumerate(pages, 1))[:MAX_PDF_CHARS]
    catalog = current_catalog()
    cats = [e for e in catalog.categories if e.enabled]
    prompt = (
        f"CONTRATO ({name}, {len(pages)} página(s)):\n{text}\n\n"
        "CATEGORIAS DO CADASTRO (código: nome — esteira):\n"
        + "\n".join(f"- {e.value}: {e.label} — {', '.join(e.workstreams) or 'todas'}" for e in cats)
    )
    out = session.ask("contract_extraction", [TextPart(prompt)], ContractExtraction, max_tokens=12000)
    codes = {e.value for e in cats}
    categories = [c for c in dict.fromkeys(x.strip() for x in out.categories) if c in codes]
    workstreams = {w for e in cats if e.value in categories for w in e.workstreams}
    return Contract(
        supplier_name=out.supplier_name.strip(),
        supplier_cnpj=out.supplier_cnpj.strip(),
        categories=categories,
        workstream=workstreams.pop() if len(workstreams) == 1 else "",
        valid_from=parse_date(out.valid_from),
        valid_to=parse_date(out.valid_to),
        version=out.version.strip(),
        object=out.object.strip(),
        coverages=[
            Coverage(**c.model_dump(), check=not _found(c.excerpt, pages, c.page)) for c in out.coverages if c.what.strip()
        ],
        prices=[
            ContractPrice(**p.model_dump(), check=not _found(p.excerpt, pages, p.page)) for p in out.prices if p.price > 0
        ],
        pdf_name=name,
    )


# ============================================================================ etapa da análise
def source(clause: str, page: int) -> str:
    """'cláusula 4.2, p. 7' (o que houver)."""
    parts = ([f"cláusula {clause}"] if clause else []) + ([f"p. {page}"] if page else [])
    return ", ".join(parts)


class ContractStage(AnalysisStage):
    """Confere os itens do orçamento com o contrato do fornecedor para a categoria do chamado."""

    name = "contract"
    progress = Stage.QUOTE  # aparece no progresso como parte do orçamento

    def __init__(self, *args, store: ContractStore | None = None, **kwargs):
        """
        Args:
            *args, **kwargs: os de `AnalysisStage` (cfg, references, scorer).
            store: contratos; None lê data/references/contracts (ou [paths.references]/contracts).
        """
        super().__init__(*args, **kwargs)
        self.store = store or ContractStore(self.cfg.contracts_dir)

    def run(self, ctx: AnalysisContext) -> None:
        """Preenche `ctx.contract` e acrescenta os apontamentos do contrato.

        Os argumentos passados ao session.ask:
            task: "contract_check" (prompt de sistema em config/prompts.toml).
            parts: um texto (chamado, itens do orçamento, objeto, coberturas e preços numerados).
            output: `ContractReview`; max_tokens: proporcional aos itens.
        """
        t = ctx.ticket.data
        category = t.category.value
        if not any(k in self.rubric.finding_types for k in CONTRACT_KINDS):
            return
        contract = self.store.find(t.supplier, category, t.dates.opening)
        if contract is None:
            ctx.contract = ContractCheck(
                note=f"Sem contrato publicado de {t.supplier.name} para {t.category.label} vigente em {t.dates.opening:%d/%m/%Y}"
            )
            return
        if not ctx.items:
            ctx.contract = contract.ref(note="Orçamento não lido: itens não conferidos com o contrato")
            return
        try:
            review = ctx.session.ask(
                "contract_check",
                [TextPart(self.prompt(ctx, contract))],
                ContractReview,
                max_tokens=min(8000, 800 + 220 * len(ctx.items)),
                meta={"contract": contract.id},
            )
        except ProviderError as e:
            event("contract_degraded", logging.WARNING, error=str(e)[:300])
            ctx.confidence_reducers.append("contract_not_checked")
            ctx.contract = contract.ref(note="O modelo não respondeu: itens não conferidos com o contrato")
            return
        ctx.contract = contract.ref(object_fits=review.object_fits.value, note=review.object_note)
        ctx.findings = self.apply(ctx.findings, ctx.items, contract, review)

    # ------------------------------------------------------------------ regra
    def apply(self, findings: list[Finding], items: list[EvaluatedItem], contract: Contract, review: ContractReview) -> list[Finding]:
        """Transforma a leitura do modelo em apontamentos e no preço contratado de cada item.

        O preço contratado tem prioridade sobre a LPU: item com preço contratado perde o `price_above_reference`.

        Returns:
            A lista de apontamentos do chamado, já com os do contrato e sem os de LPU substituídos.
        """
        kinds = self.rubric.finding_types
        by_n = {i.n: i for i in items}
        tol = self.rubric.price_tolerance_pct / 100
        new: list[Finding] = []
        replaced: set[int] = set()  # itens cujo preço passa a ser conferido pelo contrato

        def add(kind: str, item: EvaluatedItem | None, evidence: str, headline: str, amount: float = 0.0) -> None:
            if kind not in kinds:
                return
            ref = f"item {item.n}: {item.description}" if item else "contrato"
            f = self.scorer.finding(kind, evidence, ref, amount).model_copy(update={"headline": headline})
            new.append(f)
            if item is not None:
                item.findings.append(f)

        if review.object_fits == Match.NO:
            add(
                "service_outside_contract",
                None,
                f"O serviço pedido não faz parte do objeto do contrato {contract.version or ''} de {contract.supplier_name}: "
                f"{review.object_note}".replace("  ", " "),
                f"fora do objeto do contrato de {contract.supplier_name}",
            )
        for j in review.items:
            item = by_n.get(j.item)
            if item is None:
                continue
            cov = contract.coverages[j.coverage - 1] if 1 <= j.coverage <= len(contract.coverages) else None
            covered = False
            if cov is not None and cov.covered == "included":
                covered = True
                where = source(cov.clause, cov.page)
                add(
                    "item_covered_by_contract",
                    item,
                    f"O contrato já inclui {KIND_PT[cov.kind]} “{cov.what}”"
                    + (f" ({where})" if where else "")
                    + (f": “{cov.excerpt}”" if cov.excerpt else "")
                    + (f". {j.note}" if j.note else ""),
                    f"item {item.n}: já coberto pelo contrato" + (f" ({where})" if where else ""),
                    item.total_value,
                )
            elif cov is not None and cov.covered == "limited":
                where = source(cov.clause, cov.page)
                add(
                    "limited_contract_coverage",
                    item,
                    f"O contrato inclui “{cov.what}” até um limite ({cov.limit or 'ver contrato'})"
                    + (f", {where}" if where else "")
                    + ": conferir se este item passa do limite"
                    + (f". {j.note}" if j.note else ""),
                    f"item {item.n}: coberto até {cov.limit or 'um limite'}",
                )
            price = contract.prices[j.price - 1] if 1 <= j.price <= len(contract.prices) else None
            if price is None or covered or not same_unit(item.unit, price.unit or item.unit, item.quantity):
                continue
            where = source(price.clause, price.page)
            item.contract_price = price.price
            item.contract_clause = where
            replaced.add(item.n)
            if price.price > 0 and item.unit_value > price.price * (1 + tol):
                excess = round((item.unit_value - price.price) * item.quantity, 2)
                pct = 100 * (item.unit_value / price.price - 1)
                add(
                    "price_above_contract",
                    item,
                    f"{brl(item.unit_value)} por {item.unit} contra o preço contratado de {brl(price.price)} "
                    f"(“{price.description}”{', ' + where if where else ''}; +{pct:.0f}%; excedente {brl(excess)})",
                    f"item {item.n}: {pct:.0f}% acima do preço contratado ({brl(excess)})",
                    excess,
                )
        # o preço contratado substitui a LPU como referência do item
        def lpu_replaced(f: Finding, n: int) -> bool:
            return f.kind == "price_above_reference" and n in replaced

        for item in items:
            if item.n in replaced:
                item.findings = [f for f in item.findings if not lpu_replaced(f, item.n)]
            if item.findings:
                item.amount_at_issue = amount_at_issue(item, item.findings, self.rubric)
        kept = [
            f
            for f in findings
            if not (f.kind == "price_above_reference" and any(f.reference == f"item {n}" or f.reference.startswith(f"item {n}:") for n in replaced))
        ]
        return kept + new

    # ------------------------------------------------------------------ pedido
    @staticmethod
    def prompt(ctx: AnalysisContext, contract: Contract) -> str:
        t = ctx.ticket.data
        items = "\n".join(
            f"{i.n}. {i.description} — {i.quantity:g} {i.unit} a {brl(i.unit_value)} ({'LPU' if i.lpu else 'Não LPU'})" for i in ctx.items
        )
        coverages = "\n".join(
            f"{n}. [{COVERED_PT[c.covered]}] ({KIND_PT[c.kind]}) {c.what}" + (f" — limite: {c.limit}" if c.limit else "")
            for n, c in enumerate(contract.coverages, 1)
        ) or "(nenhuma cobertura cadastrada)"
        prices = "\n".join(
            f"{n}. {p.description} — {brl(p.price)}" + (f" por {p.unit}" if p.unit else "") for n, p in enumerate(contract.prices, 1)
        ) or "(nenhum preço contratado)"
        return (
            f"{t.summary_text()}\n\nITENS DO ORÇAMENTO:\n{items}\n\n"
            f"CONTRATO {contract.version} — {contract.supplier_name}\nOBJETO: {contract.object or '(não informado)'}\n\n"
            f"COBERTURAS DO CONTRATO:\n{coverages}\n\nPREÇOS CONTRATADOS:\n{prices}"
        )


CONTRACT_KINDS = ("item_covered_by_contract", "limited_contract_coverage", "price_above_contract", "service_outside_contract")
