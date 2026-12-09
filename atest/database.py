"""Persistência em SQLite: execuções, pareceres, chamadas ao modelo, feedback do modo copiloto e validações.

SQLite atende ao piloto (um arquivo, sem servidor). Para produção, o mesmo esquema migra para Postgres.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from .domain import Assessment, Recommendation
from .formatting import align_summary, lpu_terms

log = logging.getLogger(__name__)

# Pareceres gravados antes das mudanças de nome: agência "(cód. 0418)" → "(núm. do ponto 0418)"; agência e
# fornecedor sem "(fictícia)"/"(fictício)".
_OLD_CODE = re.compile(r"(\(|Agência )cód\. (\d{4})\b")


def _stored(raw: str) -> Assessment:
    """Parecer gravado, com os nomes de hoje e a manchete do resumo igual à recomendação da régua."""
    a = _validate_stored(_current_terms(raw))
    labels = [r.label for r in Recommendation]
    summary = align_summary(a.summary, a.recommendation.label, labels)
    return a.model_copy(update={"summary": summary}) if summary != a.summary else a


def _validate_stored(raw: str) -> Assessment:
    """Valida o JSON gravado. Parecer gravado por uma versão mais nova (campos que esta versão não conhece)
    carrega sem esses campos, em vez de derrubar o painel; qualquer outro erro continua subindo.
    """
    try:
        return Assessment.model_validate_json(raw)
    except ValidationError as e:
        errors = e.errors()
        if not errors or any(err["type"] != "extra_forbidden" for err in errors):
            raise
        data = json.loads(raw)
        for err in errors:
            *parent, key = err["loc"]
            node = data
            for step in parent:
                node = node[step]
            node.pop(key, None)
        log.warning(
            "parecer %s gravado por versão mais nova; campos ignorados: %s",
            data.get("record_id"),
            sorted({".".join(map(str, err["loc"])) for err in errors}),
        )
        return Assessment.model_validate(data)


def _current_terms(raw: str) -> str:
    """JSON de um parecer gravado com os nomes de hoje (LPU, número do ponto, sem \"(fictícia)\"/\"(fictício)\")."""
    raw = _OLD_CODE.sub(
        lambda m: f"{m.group(1)}núm. do ponto {m.group(2)}", lpu_terms(raw)
    )
    return raw.replace(" (fictícia)", "").replace(" (fictício)", "")


SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, created_at TEXT NOT NULL, completed_at TEXT, status TEXT NOT NULL,
    mode TEXT NOT NULL, batch_mode TEXT NOT NULL, phase INTEGER NOT NULL, environment TEXT,
    models TEXT NOT NULL, tickets TEXT NOT NULL,
    input_tokens INTEGER DEFAULT 0, output_tokens INTEGER DEFAULT 0, cost_usd REAL DEFAULT 0, cost_brl REAL DEFAULT 0,
    evaluation TEXT, errors TEXT, output_folder TEXT, batches TEXT, label TEXT, signature TEXT, validation TEXT
);
CREATE TABLE IF NOT EXISTS assessments (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, ticket_id TEXT NOT NULL, generated_at TEXT NOT NULL,
    workstream TEXT, category TEXT, recommendation TEXT NOT NULL, score INTEGER, confidence TEXT,
    quoted_value REAL, amount_at_issue REAL, cost_usd REAL, cost_brl REAL, duration_s REAL,
    mode TEXT, rubric_version TEXT, prompts_version TEXT, json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_assessments_ticket ON assessments(ticket_id);
CREATE INDEX IF NOT EXISTS ix_assessments_run ON assessments(run_id);
CREATE TABLE IF NOT EXISTS llm_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT, assessment_id INTEGER REFERENCES assessments(id), run_id TEXT, ticket_id TEXT,
    task TEXT, model TEXT, started_at TEXT, duration_s REAL, input_tokens INTEGER, output_tokens INTEGER,
    cache_read_tokens INTEGER, cache_write_tokens INTEGER, cost_usd REAL, from_cache INTEGER, via_batch INTEGER,
    batch_id TEXT, simulated INTEGER
);
CREATE TABLE IF NOT EXISTS feedbacks (
    id INTEGER PRIMARY KEY AUTOINCREMENT, assessment_id INTEGER NOT NULL REFERENCES assessments(id), ticket_id TEXT NOT NULL,
    created_at TEXT NOT NULL, action TEXT NOT NULL, final_decision TEXT, atest_recommendation TEXT,
    unfounded_findings TEXT, comment TEXT, author TEXT
);
CREATE TABLE IF NOT EXISTS finding_feedbacks (
    id INTEGER PRIMARY KEY AUTOINCREMENT, assessment_id INTEGER NOT NULL REFERENCES assessments(id), ticket_id TEXT NOT NULL,
    finding_index INTEGER NOT NULL, finding_kind TEXT NOT NULL, validation TEXT NOT NULL, finding_description TEXT,
    verdict TEXT NOT NULL, comment TEXT, author TEXT, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_finding_feedbacks_assessment ON finding_feedbacks(assessment_id);
"""

# Colunas adicionadas depois da primeira versão do esquema: (tabela, coluna, tipo).
MIGRATIONS: list[tuple[str, str, str]] = [
    ("runs", "options", "TEXT"),  # configuração da execução (ex.: opções do backtest), em JSON
]


class FeedbackAction(StrEnum):
    """Decisão da pessoa analista sobre um parecer."""

    ACCEPT = "accept"  # concorda com o parecer
    ADJUST = "adjust"  # concorda em parte: marca apontamentos improcedentes e/ou muda a decisão
    DISAGREE = "disagree"  # discorda da recomendação


class FeedbackInput(BaseModel):
    """Feedback enviado pelo painel."""

    action: FeedbackAction
    final_decision: Recommendation | None = None
    unfounded_findings: list[str] = Field(
        default_factory=list, description="tipos de apontamento marcados como errados"
    )
    comment: str = Field("", max_length=2000)
    author: str = Field("analyst", max_length=80)


class Feedback(FeedbackInput):
    """Feedback gravado, com o parecer a que se refere."""

    id: int
    assessment_id: int
    ticket_id: str
    created_at: datetime
    atest_recommendation: Recommendation


class FindingVerdict(StrEnum):
    """Avaliação da pessoa analista sobre um apontamento."""

    CORRECT = "correct"  # o apontamento acertou
    WRONG = "wrong"  # o apontamento errou


class FindingFeedbackInput(BaseModel):
    """Feedback de um apontamento, enviado pelo painel."""

    verdict: FindingVerdict
    comment: str = Field("", max_length=2000)
    author: str = Field("analyst", max_length=80)


class FindingFeedback(FindingFeedbackInput):
    """Feedback de apontamento gravado. Guarda uma cópia do tipo, da validação e da descrição para a calibração."""

    id: int
    assessment_id: int
    ticket_id: str
    finding_index: int = Field(
        description="posição do apontamento na lista `findings` do parecer"
    )
    finding_kind: str
    validation: str
    finding_description: str
    created_at: datetime


class Database:
    """Acesso ao banco. Thread-safe: o painel grava de várias execuções em paralelo."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._con = sqlite3.connect(self.path, check_same_thread=False)
        self._con.row_factory = sqlite3.Row
        self._con.execute("PRAGMA journal_mode=WAL")
        self._con.execute("PRAGMA foreign_keys=ON")
        self._con.executescript(SCHEMA)
        self._migrate()

    def _migrate(self) -> None:
        for table, column, kind in MIGRATIONS:
            columns = {r[1] for r in self._con.execute(f"PRAGMA table_info({table})")}
            if column not in columns:
                self._con.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock, self._con:
            yield self._con

    def _rows(self, sql: str, args: tuple = ()) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._con.execute(sql, args).fetchall()]

    def _one(self, sql: str, args: tuple = ()) -> dict[str, Any]:
        return self._rows(sql, args)[0]

    # ------------------------------------------------------------------ execuções
    def create_run(
        self,
        run_id: str,
        *,
        mode: str,
        batch_mode: str,
        phase: int,
        environment: str,
        models: dict,
        tickets: list[str],
        label: str = "",
        signature: str = "",
        options: dict | None = None,
    ) -> None:
        """Registra o início de uma execução (`options`: configuração extra, ex.: as opções do backtest)."""
        with self._transaction() as c:
            c.execute(
                """INSERT INTO runs (id, created_at, status, mode, batch_mode, phase, environment, models, tickets, label, signature,
                   options) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    run_id,
                    datetime.now().isoformat(),
                    "running",
                    mode,
                    batch_mode,
                    phase,
                    environment,
                    json.dumps(models),
                    json.dumps(tickets),
                    label,
                    signature,
                    json.dumps(options, ensure_ascii=False) if options else None,
                ),
            )

    def complete_run(
        self,
        run_id: str,
        *,
        input_tokens: int,
        output_tokens: int,
        cost_usd: float,
        cost_brl: float,
        evaluation: dict | None,
        errors: dict,
        output_folder: str | None,
        batches: list[str],
    ) -> None:
        """Fecha a execução com totais de tokens e custo, avaliação e erros."""
        with self._transaction() as c:
            c.execute(
                """UPDATE runs SET status='completed', completed_at=?, input_tokens=?, output_tokens=?, cost_usd=?, cost_brl=?,
                   evaluation=?, errors=?, output_folder=?, batches=? WHERE id=?""",
                (
                    datetime.now().isoformat(),
                    input_tokens,
                    output_tokens,
                    cost_usd,
                    cost_brl,
                    json.dumps(evaluation) if evaluation else None,
                    json.dumps(errors),
                    output_folder,
                    json.dumps(batches),
                    run_id,
                ),
            )

    def save_run_errors(self, run_id: str, errors: dict[str, str]) -> None:
        """Checkpoint dos erros: grava os erros da execução a cada chamado que termina (antes só no fim)."""
        with self._transaction() as c:
            c.execute("UPDATE runs SET errors=? WHERE id=?", (json.dumps(errors), run_id))

    def interrupt_run(self, run_id: str, *, input_tokens: int, output_tokens: int, cost_usd: float, cost_brl: float,
                      errors: dict) -> None:
        """Marca a execução como interrompida (parada a pedido ou por falha), com os totais até ali; dá para retomar."""
        with self._transaction() as c:
            c.execute(
                """UPDATE runs SET status='interrupted', completed_at=?, input_tokens=?, output_tokens=?, cost_usd=?,
                   cost_brl=?, errors=? WHERE id=?""",
                (datetime.now().isoformat(), input_tokens, output_tokens, cost_usd, cost_brl, json.dumps(errors), run_id),
            )

    def reopen_run(self, run_id: str) -> None:
        """Volta a execução para "em andamento" ao retomar do checkpoint."""
        with self._transaction() as c:
            c.execute("UPDATE runs SET status='running', completed_at=NULL WHERE id=?", (run_id,))

    def interrupt_orphan_runs(self, keep: set[str] | frozenset[str] = frozenset()) -> list[str]:
        """Execuções gravadas como "em andamento" sem ninguém rodando (o servidor parou no meio) viram interrompidas.

        Args:
            keep: ids que de fato estão rodando neste processo.

        Returns:
            Os ids marcados como interrompidos.
        """
        with self._transaction() as c:
            ids = [r[0] for r in c.execute("SELECT id FROM runs WHERE status='running'") if r[0] not in keep]
            c.executemany(
                "UPDATE runs SET status='interrupted', completed_at=? WHERE id=?",
                [(datetime.now().isoformat(), i) for i in ids],
            )
        return ids

    def run(self, run_id: str) -> dict[str, Any] | None:
        """Uma execução, no mesmo formato de `list_runs`."""
        rows = self._rows("SELECT * FROM runs WHERE id=?", (run_id,))
        return self._decode_run(rows[0]) if rows else None

    def save_validation(self, run_id: str, report: dict) -> None:
        """Guarda o relatório de validação (métricas contra o gabarito) da execução."""
        with self._transaction() as c:
            c.execute(
                "UPDATE runs SET validation=? WHERE id=?",
                (json.dumps(report, ensure_ascii=False), run_id),
            )

    def validation(self, run_id: str) -> dict | None:
        r = self._rows("SELECT validation FROM runs WHERE id=?", (run_id,))
        return json.loads(r[0]["validation"]) if r and r[0]["validation"] else None

    def list_runs(self, limit: int = 50) -> list[dict[str, Any]]:
        """Execuções mais recentes, com um resumo da validação (o relatório completo sai em /api/runs/{id}/validation)."""
        rows = self._rows(
            "SELECT * FROM runs ORDER BY created_at DESC LIMIT ?", (limit,)
        )
        for r in rows:
            self._decode_run(r)
        return rows

    def _decode_run(self, r: dict[str, Any]) -> dict[str, Any]:
        for k in ("models", "tickets", "evaluation", "errors", "batches", "options"):
            r[k] = json.loads(r[k]) if r[k] else None
        v = json.loads(r.pop("validation") or "null")
        r["validation"] = None if v is None else self._validation_summary(v)
        return r

    @staticmethod
    def _validation_summary(v: dict) -> dict[str, Any]:
        return {
            "n": v["n"],
            "accuracy": v["accuracy"],
            "kappa": v["kappa"],
            "finding_f1": v["findings_micro"]["f1"],
            "problem_catch_f1": v["problem_catch"]["f1"],
            "score_mae": v["score_mae"],
            "gate_passed": v["gate_passed"],
        }

    # ------------------------------------------------------------------ pareceres
    def save_assessment(self, p: Assessment) -> int:
        """Grava o parecer e as chamadas ao modelo; devolve o id do registro (também preenchido em `p.record_id`)."""
        with self._transaction() as c:
            cur = c.execute(
                """INSERT INTO assessments (run_id, ticket_id, generated_at, workstream, category, recommendation, score, confidence,
                   quoted_value, amount_at_issue, cost_usd, cost_brl, duration_s, mode, rubric_version, prompts_version, json)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    p.run_id,
                    p.ticket_id,
                    p.generated_at.isoformat(),
                    p.workstream.value,
                    p.category.value,
                    p.recommendation.value,
                    p.score,
                    p.confidence.value if p.confidence else None,
                    p.quoted_value,
                    p.amount_at_issue,
                    p.cost_usd,
                    p.cost_brl,
                    p.duration_s,
                    p.mode,
                    p.rubric_version,
                    p.prompts_version,
                    "{}",
                ),
            )
            pid = int(cur.lastrowid)
            p.record_id = pid
            c.execute(
                "UPDATE assessments SET json=? WHERE id=?", (p.model_dump_json(), pid)
            )
            c.executemany(
                """INSERT INTO llm_calls (assessment_id, run_id, ticket_id, task, model, started_at, duration_s, input_tokens,
                   output_tokens, cache_read_tokens, cache_write_tokens, cost_usd, from_cache, via_batch, batch_id, simulated)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                [
                    (
                        pid,
                        p.run_id,
                        p.ticket_id,
                        call.task,
                        call.model,
                        call.start.isoformat(),
                        call.duration_s,
                        call.input_tokens,
                        call.output_tokens,
                        call.cache_read_tokens,
                        call.cache_write_tokens,
                        call.cost_usd,
                        int(call.from_cache),
                        int(call.via_batch),
                        call.batch_id,
                        int(call.simulated),
                    )
                    for call in p.llm_calls
                ],
            )
        return pid

    def assessment(self, pid: int) -> Assessment | None:
        r = self._rows("SELECT json FROM assessments WHERE id=?", (pid,))
        # pareceres antigos aparecem com os nomes de hoje (LPU, número do ponto) e a manchete coerente
        return _stored(r[0]["json"]) if r else None

    def run_assessments(self, run_id: str) -> list[Assessment]:
        rows = self._rows(
            "SELECT json FROM assessments WHERE run_id=? ORDER BY ticket_id", (run_id,)
        )
        return [_stored(r["json"]) for r in rows]

    def ticket_history(self, ticket_id: str) -> list[dict[str, Any]]:
        """Pareceres anteriores do chamado, do mais novo ao mais antigo, com o último feedback de cada um."""
        return self._rows(
            """SELECT p.id, p.run_id, p.generated_at, p.recommendation, p.score, p.mode, p.cost_brl,
                      (SELECT action FROM feedbacks f WHERE f.assessment_id = p.id ORDER BY f.id DESC LIMIT 1) AS feedback,
                      json_extract(p.json, '$.related.tickets') AS related_tickets
               FROM assessments p WHERE ticket_id=? ORDER BY p.id DESC""",
            (ticket_id,),
        )

    def list_assessments(self) -> list[dict[str, Any]]:
        """Todos os pareceres gravados (portal: limpeza do histórico), do mais novo ao mais antigo."""
        return self._rows(
            """SELECT p.id, p.run_id, p.ticket_id, p.generated_at, p.recommendation, p.score, p.mode, p.cost_brl,
                      r.label AS run_label, r.status AS run_status,
                      (SELECT COUNT(*) FROM feedbacks f WHERE f.assessment_id = p.id) AS feedbacks
               FROM assessments p LEFT JOIN runs r ON r.id = p.run_id ORDER BY p.id DESC"""
        )

    def delete_assessments(self, ids: list[int] | None) -> dict[str, Any]:
        """Apaga pareceres com o feedback e as chamadas ao modelo de cada um (`ids=None` apaga todos).

        Execuções que ficam sem nenhum parecer saem junto (com o relatório de validação), menos as que ainda estão rodando.
        Devolve as contagens e as execuções afetadas (`runs_touched`) e removidas (`runs_removed`).
        """
        with self._transaction() as c:
            if ids is None:
                touched = [
                    r[0]
                    for r in c.execute("SELECT id FROM runs WHERE status <> 'running'")
                ]
                n_fb = c.execute("DELETE FROM feedbacks").rowcount
                c.execute("DELETE FROM finding_feedbacks")
                c.execute("DELETE FROM llm_calls")
                n = c.execute("DELETE FROM assessments").rowcount
                c.execute("DELETE FROM runs WHERE status <> 'running'")
                return {
                    "assessments": n,
                    "feedbacks": n_fb,
                    "runs_touched": touched,
                    "runs_removed": touched,
                }
            n = n_fb = 0
            touched_set: set[str] = set()
            unique = sorted(set(ids))
            for i in range(0, len(unique), 500):  # limite de parâmetros do SQLite
                chunk = unique[i : i + 500]
                marks = ",".join("?" * len(chunk))
                touched_set |= {
                    r[0]
                    for r in c.execute(
                        f"SELECT DISTINCT run_id FROM assessments WHERE id IN ({marks})",
                        chunk,
                    )
                    if r[0]
                }
                n_fb += c.execute(
                    f"DELETE FROM feedbacks WHERE assessment_id IN ({marks})", chunk
                ).rowcount
                c.execute(
                    f"DELETE FROM finding_feedbacks WHERE assessment_id IN ({marks})",
                    chunk,
                )
                c.execute(
                    f"DELETE FROM llm_calls WHERE assessment_id IN ({marks})", chunk
                )
                n += c.execute(
                    f"DELETE FROM assessments WHERE id IN ({marks})", chunk
                ).rowcount
            removed = []
            for rid in sorted(touched_set):
                left = c.execute(
                    "SELECT COUNT(*) FROM assessments WHERE run_id=?", (rid,)
                ).fetchone()[0]
                if (
                    not left
                    and c.execute(
                        "DELETE FROM runs WHERE id=? AND status <> 'running'", (rid,)
                    ).rowcount
                ):
                    c.execute("DELETE FROM llm_calls WHERE run_id=?", (rid,))
                    removed.append(rid)
            return {
                "assessments": n,
                "feedbacks": n_fb,
                "runs_touched": sorted(touched_set),
                "runs_removed": removed,
            }

    # ------------------------------------------------------------------ feedback
    def save_feedback(self, assessment_id: int, fb: FeedbackInput) -> Feedback:
        """Grava a decisão da pessoa analista. Levanta KeyError se o parecer não existir."""
        p = self.assessment(assessment_id)
        if p is None:
            raise KeyError(assessment_id)
        created = datetime.now()
        with self._transaction() as c:
            cur = c.execute(
                """INSERT INTO feedbacks (assessment_id, ticket_id, created_at, action, final_decision, atest_recommendation,
                   unfounded_findings, comment, author) VALUES (?,?,?,?,?,?,?,?,?)""",
                (
                    assessment_id,
                    p.ticket_id,
                    created.isoformat(),
                    fb.action.value,
                    fb.final_decision.value if fb.final_decision else None,
                    p.recommendation.value,
                    json.dumps(fb.unfounded_findings),
                    fb.comment,
                    fb.author,
                ),
            )
        return Feedback(
            **fb.model_dump(),
            id=int(cur.lastrowid),
            assessment_id=assessment_id,
            ticket_id=p.ticket_id,
            created_at=created,
            atest_recommendation=p.recommendation,
        )

    def feedbacks(self, assessment_id: int) -> list[Feedback]:
        out = []
        for r in self._rows(
            "SELECT * FROM feedbacks WHERE assessment_id=? ORDER BY id",
            (assessment_id,),
        ):
            r["unfounded_findings"] = json.loads(r["unfounded_findings"] or "[]")
            out.append(Feedback.model_validate(r))
        return out

    def save_finding_feedback(
        self, assessment_id: int, index: int, fb: FindingFeedbackInput
    ) -> FindingFeedback:
        """Grava se um apontamento acertou ou errou. Levanta KeyError se o parecer não existir e
        IndexError se o parecer não tiver apontamento nessa posição. Cada envio é um registro novo (histórico).
        """
        p = self.assessment(assessment_id)
        if p is None:
            raise KeyError(assessment_id)
        if not 0 <= index < len(p.findings):
            raise IndexError(index)
        f = p.findings[index]
        created = datetime.now()
        with self._transaction() as c:
            cur = c.execute(
                """INSERT INTO finding_feedbacks (assessment_id, ticket_id, finding_index, finding_kind, validation,
                   finding_description, verdict, comment, author, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (
                    assessment_id,
                    p.ticket_id,
                    index,
                    f.kind,
                    f.validation.value,
                    f.description,
                    fb.verdict.value,
                    fb.comment,
                    fb.author,
                    created.isoformat(),
                ),
            )
        return FindingFeedback(
            **fb.model_dump(),
            id=int(cur.lastrowid),
            assessment_id=assessment_id,
            ticket_id=p.ticket_id,
            finding_index=index,
            finding_kind=f.kind,
            validation=f.validation.value,
            finding_description=f.description,
            created_at=created,
        )

    def finding_feedbacks(self, assessment_id: int) -> list[FindingFeedback]:
        """Feedbacks dos apontamentos de um parecer, do mais antigo ao mais novo (o último de cada posição vale)."""
        rows = self._rows(
            "SELECT * FROM finding_feedbacks WHERE assessment_id=? ORDER BY id",
            (assessment_id,),
        )
        return [FindingFeedback.model_validate(r) for r in rows]

    # ------------------------------------------------------------------ métricas (observabilidade + calibração)
    def metrics(self) -> dict[str, Any]:
        """Números da aba Operação: volume, custo, tempo, uso por tarefa e concordância do feedback."""
        general = self._one(
            """SELECT COUNT(*) AS assessments, COUNT(DISTINCT ticket_id) AS tickets,
                      COALESCE(SUM(CASE WHEN mode='api' THEN cost_usd END),0) AS cost_usd,
                      COALESCE(SUM(CASE WHEN mode='api' THEN cost_brl END),0) AS cost_brl,
                      AVG(CASE WHEN mode='api' THEN cost_brl END) AS avg_cost_brl,
                      AVG(duration_s) AS avg_duration_s,
                      COALESCE(SUM(amount_at_issue),0) AS amount_at_issue FROM assessments"""
        )
        runs = self._one(
            """SELECT COUNT(*) AS runs,
                          SUM(CASE WHEN errors IS NOT NULL AND errors <> '{}' THEN 1 ELSE 0 END) AS with_errors FROM runs"""
        )
        return {
            **general,
            **runs,
            "by_recommendation": self._rows(
                "SELECT recommendation, COUNT(*) AS n FROM assessments GROUP BY recommendation ORDER BY n DESC"
            ),
            "cost_by_workstream": self._rows(
                """SELECT workstream, COUNT(*) AS n, SUM(cost_brl) AS cost_brl, AVG(cost_brl) AS avg_brl
                                                 FROM assessments WHERE mode='api' GROUP BY workstream"""
            ),
            "by_task": self._rows(
                """SELECT task, model, COUNT(*) AS calls, AVG(duration_s) AS avg_duration_s,
                                          SUM(input_tokens) AS input_tokens, SUM(output_tokens) AS output_tokens,
                                          SUM(cache_read_tokens) AS cache_read_tokens, SUM(cost_usd) AS cost_usd,
                                          SUM(via_batch) AS via_batch, SUM(from_cache) AS from_cache
                                          FROM llm_calls WHERE simulated=0 GROUP BY task, model ORDER BY cost_usd DESC"""
            ),
            "feedback": self._rows(
                "SELECT action, COUNT(*) AS n FROM feedbacks GROUP BY action"
            ),
            "feedback_agreement": self._one(
                """SELECT COUNT(*) AS total, SUM(CASE WHEN action='accept' THEN 1 ELSE 0 END) AS accepted,
                                          SUM(CASE WHEN final_decision IS NOT NULL AND final_decision <> atest_recommendation
                                              THEN 1 ELSE 0 END) AS different_decision FROM feedbacks"""
            ),
            "unfounded_findings": self._rows(
                """SELECT j.value AS kind, COUNT(*) AS n FROM feedbacks f,
                                                    json_each(f.unfounded_findings) j GROUP BY j.value ORDER BY n DESC"""
            ),
            "by_day": self._rows(
                """SELECT substr(generated_at,1,10) AS day, COUNT(*) AS n, SUM(cost_brl) AS cost_brl
                                       FROM assessments GROUP BY day ORDER BY day"""
            ),
        }
