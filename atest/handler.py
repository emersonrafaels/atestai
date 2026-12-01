"""Análise de um chamado por evento, no estilo AWS Lambda: recebe o chamado, analisa e devolve o parecer.

Formatos de evento aceitos (invocação direta ou corpo JSON de API Gateway / Function URL):

    {"ticket_id": "00534519"}
        chamado que já está na pasta de chamados ([paths.data]/tickets/<id>)

    {"ticket": {...conteúdo do ticket.json...},
     "attachments": [{"file_name": "foto.jpg", "content_base64": "..."},
                     {"file_name": "Orcamento.xlsx", "s3_uri": "s3://bucket/chave"}]}
        chamado enviado no próprio evento; se o ticket não listar os anexos, a lista é montada a partir dos arquivos

Resposta: {"ok": true, "run_id": ..., "ticket_id": ..., "assessment": {...parecer...}} ou
{"ok": false, "error": "..."}; via API Gateway, o mesmo JSON vai no corpo com o status HTTP (200, 400, 404 ou 500).
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import os
import re
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from .admin import apply_saved_config
from .batch import ComponentFactory, new_run_id
from .config import Mode, Settings, load_settings, missing_keys
from .formatting import error_message, pt_validation_error
from .observability import configure_logging
from .pipeline import Orchestrator
from .repository import load_ticket

log = logging.getLogger(__name__)

LAMBDA_TMP = Path("/tmp/atest")  # na Lambda, só /tmp aceita escrita
TICKET_ID = re.compile(r"^\d{8}$")
CONTENT_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".pdf": "application/pdf",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".xlsm": "application/vnd.ms-excel.sheet.macroEnabled.12",
}


class TicketRequestError(ValueError):
    """Evento mal formado (vira HTTP 400)."""


def running_on_lambda() -> bool:
    """True quando o processo roda dentro da AWS Lambda."""
    return bool(os.getenv("AWS_LAMBDA_FUNCTION_NAME"))


class TicketHandler:
    """Analisa um chamado por evento e devolve o parecer em JSON (sem gravar no banco nem em output/runs).

    Uma instância por processo: na Lambda, o orquestrador (cliente de LLM e índice de fotos) é montado na primeira
    invocação e reaproveitado enquanto o contêiner estiver quente.
    """

    def __init__(self, cfg: Settings):
        """
        Args:
            cfg: configuração efetiva. O envio é sempre síncrono: a Message Batches API pode levar horas para
                responder, o que não cabe numa invocação.
        """
        self.cfg = cfg.with_overrides(**{"batch.kind": "sync"})
        configure_logging(self.cfg)
        self._orchestrator: Orchestrator | None = None

    @classmethod
    def from_environment(cls) -> TicketHandler:
        """Configuração dos TOML (ambiente em ATEST_ENV) + ajustes salvos no portal; na Lambda, escrita em /tmp."""
        cfg = load_settings()
        if running_on_lambda():
            # Pacote da Lambda é só leitura: cache, logs, saídas e banco vão para /tmp (a não ser que já estejam lá).
            paths = {
                "output": LAMBDA_TMP / "output",
                "cache": LAMBDA_TMP / "cache",
                "logs": LAMBDA_TMP / "logs",
                "database": LAMBDA_TMP / "atest.db",
            }
            cfg = cfg.with_overrides(
                **{
                    f"paths.{name}": target
                    for name, target in paths.items()
                    if not str(getattr(cfg.paths, name)).startswith("/tmp")
                }
            )
        return cls(apply_saved_config(cfg))

    @property
    def orchestrator(self) -> Orchestrator:
        if self._orchestrator is None:
            self._orchestrator = ComponentFactory(self.cfg).orchestrator()
        return self._orchestrator

    # ------------------------------------------------------------------ entrada
    def handle(self, event: Any) -> dict[str, Any]:
        """Trata o evento e devolve a resposta (formato HTTP quando o evento veio de API Gateway / Function URL).

        Erros não sobem como exceção: viram `{"ok": false, "error": ...}` com o status correspondente.
        """
        http = isinstance(event, dict) and "requestContext" in event
        try:
            body, status = self.analyze(self._payload(event, http)), 200
        except TicketRequestError as e:
            body, status = {"ok": False, "error": str(e)}, 400
        except ValidationError as e:
            body = {
                "ok": False,
                "error": f"Chamado inválido: {pt_validation_error(e.errors())}",
            }
            status = 400
        except FileNotFoundError as e:
            body, status = {"ok": False, "error": str(e)}, 404
        except (
            Exception
        ) as e:  # erro na análise: registra e devolve a mensagem amigável
            log.exception("erro ao analisar o chamado do evento")
            body, status = {"ok": False, "error": error_message(e)}, 500
        if http:
            return {
                "statusCode": status,
                "headers": {"Content-Type": "application/json; charset=utf-8"},
                "body": json.dumps(body, ensure_ascii=False),
            }
        return body | {"status": status}

    def analyze(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Monta a pasta do chamado (existente ou temporária), roda o pipeline e devolve o parecer.

        Raises:
            TicketRequestError: evento sem `ticket_id` nem `ticket`, ou com anexos inválidos.
            FileNotFoundError: `ticket_id` sem pasta na pasta de chamados.
            RuntimeError: modo API sem credencial para algum provedor configurado.
        """
        if self.cfg.execution.mode == Mode.API and (missing := missing_keys(self.cfg)):
            raise RuntimeError(f"Modo API sem chave para: {', '.join(missing)}")
        run_id = new_run_id()
        with self._ticket_folder(payload) as folder:
            assessment = self.orchestrator.analyze(load_ticket(folder), run_id=run_id)
        return {
            "ok": True,
            "run_id": run_id,
            "ticket_id": assessment.ticket_id,
            "assessment": assessment.model_dump(mode="json"),
        }

    # ------------------------------------------------------------------ evento
    @staticmethod
    def _payload(event: Any, http: bool) -> dict[str, Any]:
        """O pedido em si: o próprio evento ou, via HTTP, o corpo JSON (decodificado de base64 quando for o caso)."""
        if http:
            raw = event.get("body") or "{}"
            if event.get("isBase64Encoded"):
                raw = base64.b64decode(raw).decode("utf-8")
            try:
                event = json.loads(raw)
            except json.JSONDecodeError as e:
                raise TicketRequestError(f"Corpo não é um JSON válido: {e}") from e
        if not isinstance(event, dict):
            raise TicketRequestError("O evento precisa ser um objeto JSON.")
        return event

    @contextmanager
    def _ticket_folder(self, payload: dict[str, Any]) -> Iterator[Path]:
        """Pasta com ticket.json e attachments/: a do chamado existente ou uma temporária, apagada ao fim."""
        if isinstance(payload.get("ticket"), dict):
            with tempfile.TemporaryDirectory(prefix="atest-") as tmp:
                yield self._write_inline(Path(tmp), payload)
            return
        ticket_id = str(payload.get("ticket_id") or "")
        if not ticket_id:
            raise TicketRequestError(
                "Informe 'ticket_id' (chamado na pasta de dados) ou 'ticket' (+ 'attachments')."
            )
        if not TICKET_ID.match(ticket_id):
            raise TicketRequestError("'ticket_id' precisa ter 8 dígitos.")
        folder = self.cfg.tickets_dir / ticket_id
        if not (folder / "ticket.json").exists():
            raise FileNotFoundError(f"Chamado {ticket_id} não encontrado.")
        yield folder

    def _write_inline(self, base: Path, payload: dict[str, Any]) -> Path:
        """Grava o chamado enviado no evento em `base`/<id>/ (ticket.json + attachments/)."""
        ticket = dict(payload["ticket"])
        folder = base / (
            str(ticket.get("ticket_id"))
            if TICKET_ID.match(str(ticket.get("ticket_id")))
            else "ticket"
        )
        attachments_dir = folder / "attachments"
        attachments_dir.mkdir(parents=True)

        files = payload.get("attachments") or []
        if not isinstance(files, list) or not all(isinstance(f, dict) for f in files):
            raise TicketRequestError(
                "'attachments' precisa ser uma lista de objetos com 'file_name'."
            )
        written = []
        for f in files:
            name = _safe_name(f.get("file_name"))
            (attachments_dir / name).write_bytes(_attachment_bytes(name, f))
            written.append(name)

        # Sem a lista de anexos no ticket, ela sai dos arquivos enviados (na ordem do evento).
        if not ticket.get("attachments"):
            ticket["attachments"] = [
                {
                    "file_name": name,
                    "content_type": CONTENT_TYPES.get(
                        Path(name).suffix.lower(), "application/octet-stream"
                    ),
                    "size_bytes": (attachments_dir / name).stat().st_size,
                    "data_upload": date.today().isoformat(),
                }
                for name in written
            ]
        listed = ticket["attachments"]
        if not isinstance(listed, list) or not all(isinstance(a, dict) for a in listed):
            raise TicketRequestError(
                "'ticket.attachments' precisa ser uma lista de objetos."
            )
        missing = [
            a.get("file_name")
            for a in listed
            if not (attachments_dir / _safe_name(a.get("file_name"))).is_file()
        ]
        if missing:
            raise TicketRequestError(
                f"Anexos listados no ticket e não enviados: {', '.join(map(str, missing))}"
            )
        (folder / "ticket.json").write_text(
            json.dumps(ticket, ensure_ascii=False), encoding="utf-8"
        )
        return folder


def _safe_name(name: Any) -> str:
    """Nome de arquivo simples (sem pasta), para o anexo não escapar da pasta do chamado."""
    if (
        not isinstance(name, str)
        or not name
        or Path(name).name != name
        or name in (".", "..")
    ):
        raise TicketRequestError(f"Nome de anexo inválido: {name!r}")
    return name


def _attachment_bytes(name: str, spec: dict[str, Any]) -> bytes:
    """Conteúdo do anexo: `content_base64` no próprio evento ou `s3_uri` (s3://bucket/chave)."""
    if (content := spec.get("content_base64")) is not None:
        try:
            return base64.b64decode(content, validate=True)
        except (binascii.Error, ValueError, TypeError) as e:
            raise TicketRequestError(f"Anexo '{name}': base64 inválido.") from e
    if isinstance(uri := spec.get("s3_uri"), str) and uri.startswith("s3://"):
        bucket, _, key = uri.removeprefix("s3://").partition("/")
        if not bucket or not key:
            raise TicketRequestError(f"Anexo '{name}': s3_uri inválido ({uri}).")
        import boto3  # só quem usa S3 precisa do boto3 (já vem no runtime Python da Lambda)

        return boto3.client("s3").get_object(Bucket=bucket, Key=key)["Body"].read()
    raise TicketRequestError(f"Anexo '{name}': informe 'content_base64' ou 's3_uri'.")
