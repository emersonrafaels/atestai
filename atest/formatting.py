"""Formatação e normalização de texto usadas em mais de uma etapa."""

from __future__ import annotations

import re
import unicodedata
from typing import Any


def brl(value: float) -> str:
    """Valor em reais no formato brasileiro: R$ 1.234,56."""
    return "R$ " + f"{value:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def normalize_text(text: str) -> str:
    """Minúsculas, sem acentos nem pontuação, espaços simples (para comparar descrições)."""
    text = (
        unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode()
    )
    text = re.sub(r"\bc/\s*", "com ", text)
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", text).split())


# Manchete do resumo: "Recomendo aprovar com ressalvas: ..." (até ":" ou ".", como o painel separa em splitLead).
_LEAD = re.compile(r"^(\s*Recomend[oa]\s+)([^:.]{1,140})(?=[:.])", re.I)


def align_summary(summary: str, label: str, labels: list[str]) -> str:
    """Faz a manchete do resumo dizer a recomendação da régua.

    O modelo só redige o parecer, mas às vezes troca a recomendação na primeira frase (ex.: régua "Aprovar" e
    resumo "Recomendo aprovar com ressalvas"). Se a manchete cita outra recomendação, ela é trocada pela da régua e o
    resto do texto fica igual. Manchete sem recomendação reconhecível, ou sem manchete, fica como está.

    Args:
        summary: resumo escrito pelo modelo.
        label: rótulo da recomendação da régua (ex.: "Aprovar").
        labels: rótulos de todas as recomendações, para reconhecer qual a manchete cita.

    Returns:
        O resumo com a manchete coerente com a régua.
    """
    m = _LEAD.match(summary or "")
    if not m:
        return summary
    said = normalize_text(m.group(2))
    cited = [
        x
        for x in labels
        if normalize_text(x) and re.search(rf"\b{re.escape(normalize_text(x))}\b", said)
    ]
    if not cited:
        return summary
    if normalize_text(max(cited, key=len)) == normalize_text(label):
        return summary
    return f"{m.group(1)}{label[:1].lower()}{label[1:]}{summary[m.end():]}"


# Frase que cobra prova do serviço feito (falta/pedido + foto/evidência + depois). Na aprovação do orçamento o serviço
# ainda não foi feito: essas frases saem das observações e da mensagem ao fornecedor.
_ASK = re.compile(
    r"\b(falta|faltam|faltando|nao ha|nao tem|nenhum|nenhuma|sem fotos?|sem imagens?|ausencia|enviar|envie|reenviar|anexar|anexe|"
    r"apresentar|apresente|incluir fotos?)\b"
)
_EVIDENCE = re.compile(
    r"\b(fotos?|imagens?|registros?|evidencia\w*|comprova\w*|prova|termo|mostra\w*|aparece\w*)\b"
)
_AFTER = re.compile(
    r"\b(depois|conclu\w*|finaliza\w*|instalad\w*|organizad\w*|executad\w*|servico pronto|resultado|"
    r"apos (o|a) (servico|execucao|reparo|troca|instalacao|conserto|obra))\b"
)


def asks_for_after_service(sentence: str) -> bool:
    """A frase cobra foto, documento ou prova do serviço já feito (o "depois")?"""
    n = normalize_text(sentence)
    return bool(_ASK.search(n) and _EVIDENCE.search(n) and _AFTER.search(n))


def drop_after_service_requests(text: str) -> str:
    """Tira as frases (ou ações separadas por ';') que cobram prova do serviço feito; o resto do texto fica igual."""
    pieces = re.split(r"(?<=[.;!?])\s+", (text or "").strip())
    kept = [p for p in pieces if p and not asks_for_after_service(p)]
    if len(kept) == len([p for p in pieces if p]):
        return text
    out = " ".join(kept).strip().rstrip(";,").strip()
    if out and out[-1] not in ".!?":
        out += "."
    return out[:1].upper() + out[1:] if out else ""


def normalize_unit(unit: str) -> str:
    """Unidade comparável: "M²" e "m2" ficam iguais."""
    return unit.lower().replace("²", "2").replace(".", "").strip()


# Unidades de valor global: com quantidade 1, "un", "vb" (verba), "cj" (conjunto) e "sv" (serviço) cobram a mesma coisa.
LUMP_SUM_UNITS = {
    "un",
    "und",
    "unid",
    "unidade",
    "vb",
    "verba",
    "cj",
    "conj",
    "conjunto",
    "sv",
    "serv",
    "servico",
    "serviço",
    "gl",
    "global",
}


def same_unit(unit: str, reference: str, quantity: float) -> bool:
    """A unidade cobrada é comparável à da referência? Iguais, ou ambas de valor global com quantidade 1."""
    a, b = normalize_unit(unit), normalize_unit(reference)
    return a == b or (quantity <= 1 and a in LUMP_SUM_UNITS and b in LUMP_SUM_UNITS)


# Termos internos (nomes de campos e valores em inglês) que o modelo às vezes escreve nos textos livres → português.
_INTERNAL_TERMS = {
    "expected_quantity_max": "quantidade máxima esperada",
    "plausible_quantity": "quantidade plausível",
    "similar_lpu_code": "item similar da LPU",
    "lpu_code": "código da LPU",
    "NO_REFERENCE": "sem referência",
    "SEM_REFERENCIA": "sem referência",
    "duplicate_of": "item repetido",
    "out_of_scope": "fora do escopo",
    "to_justify": "a justificar",
    "compliant": "aderente",
    "matches_scope": "correspondência com o escopo",
    "matches_ticket": "correspondência com o chamado",
    "done_service": "serviço concluído",
    "done_justification": "justificativa",
    "has_before_photo": "foto do antes",
    "items_without_photo": "itens sem foto",
    "quantity_checks": "contagem nas fotos",
    "estimated_quantity": "quantidade estimada",
    "count_seen": "total visto",
    "covered_items": "itens evidenciados",
    "before_evidence_applicable": "foto do antes aplicável",
    "vague_scope": "escopo vago",
    "consistent_with_category_symptom": "coerência com categoria e sintoma",
    "undetermined": "indeterminado",
    "wear_or_failure": "desgaste ou falha",
    "natural_disaster": "desastre natural",
    "solution_coherent": "coerência da solução",
    "category_fits": "categoria adequada",
    "symptom_fits": "sintoma adequado",
}
# Jargão em inglês que o modelo às vezes usa no lugar do português (ex.: "o item catch all usado").
_JARGON = {
    "catch-all": "genérico",
    "catch all": "genérico",
    "catchall": "genérico",
    "fallback": "alternativa",
    "mismatch": "divergência",
}
_JARGON_RE = re.compile(
    r"\b(" + "|".join(sorted(map(re.escape, _JARGON), key=len, reverse=True)) + r")\b",
    re.I,
)
_ASSIGNMENT = re.compile(
    r"\s*\(\s*[a-z]+(?:_[a-z]+)+\s*=\s*[^)]*\)"
)  # "(expected_quantity_max = -1)"
_TERM = re.compile(
    r"\b("
    + "|".join(sorted(map(re.escape, _INTERNAL_TERMS), key=len, reverse=True))
    + r")\b"
)
KEEP_VERBATIM = {"transcription"}  # transcrição (OCR) fica como está no documento

# A tabela de preços da esteira se chama LPU (Lista de Preços Unitários) em todo o Atest.AI: "tabela de referência"
# (e variações, com ou sem "(LPU)" depois) vira "LPU" nos textos do modelo e nos pareceres já gravados.
_REFERENCE_TABLE = re.compile(
    r"\btabelas?\s+de\s+(?:preços\s+de\s+)?refer[êe]ncia(?:\s+de\s+preços)?(?:\s*\(LPU\))?",
    re.I,
)


def lpu_terms(text: str) -> str:
    """ "tabela de referência" → "LPU" (ex.: "não consta na tabela de referência" → "não consta na LPU")."""
    return _REFERENCE_TABLE.sub("LPU", text)


def plain_text(text: str) -> str:
    """Tira de um texto livre os nomes internos de campos e valores em inglês (ex.: '(expected_quantity_max = -1)')."""
    if " " not in text:  # valor de campo (código, enum), não texto livre
        return text
    text = _ASSIGNMENT.sub("", text)
    text = _JARGON_RE.sub(lambda m: _JARGON[m.group(1).lower()], text)
    return lpu_terms(_TERM.sub(lambda m: _INTERNAL_TERMS[m.group(1)], text))


# Marcação de chamada de ferramenta que o modelo às vezes deixa vazar para dentro de um campo de texto
# (ex.: '... ajustar o valor.</parameter><parameter name="supplier_message">Enviar ...'), e tag "nua" com o nome do
# próprio campo do esquema (ex.: '... por ora.</summary>'). Nunca é conteúdo.
_TOOL_TAG = re.compile(
    r"</?(?:antml:)?(?:parameter|invoke|function_calls|function_results|tool_use|tool_result)\b[^>]*>"
    r"|</?[a-z][a-z0-9_]*>",
    re.I,
)
_NAMED_PARAM = re.compile(
    r"</?(?:antml:)?parameter\b[^>]*?\bname=\"([A-Za-z_][\w]*)\"[^>]*>", re.I
)


def strip_tool_markup(text: str) -> str:
    """Tira a marcação de chamada de ferramenta de um texto e arruma os espaços que sobram."""
    if "<" not in text:
        return text
    return re.sub(r"[ \t]{2,}", " ", _TOOL_TAG.sub(" ", text)).strip()


def rehome_leaked_fields(data: dict[str, Any]) -> dict[str, Any]:
    """Campo que trouxe grudado o texto de outro campo (`<parameter name="outro">texto`): o texto volta para o campo dele.

    Só preenche o outro campo se ele veio vazio; o trecho vazado nunca fica no campo errado.
    """
    out = dict(data)
    for key, value in data.items():
        if not isinstance(value, str) or not _NAMED_PARAM.search(value):
            continue
        parts = _NAMED_PARAM.split(value)  # [antes, nome1, texto1, nome2, texto2, ...]
        out[key] = parts[0]
        for name, text in zip(parts[1::2], parts[2::2], strict=True):
            target = out.get(name)
            if (
                name != key
                and isinstance(target, str)
                and not strip_tool_markup(target)
            ):
                out[name] = text
    return out


def plain_language(obj: Any) -> Any:
    """Aplica plain_text em todos os textos livres de uma saída do modelo (modelos Pydantic, listas e dicionários).

    Antes, tira a marcação de chamada de ferramenta que o modelo às vezes deixa vazar para os textos.
    """
    from enum import Enum

    from pydantic import BaseModel

    if isinstance(obj, BaseModel):
        fields = rehome_leaked_fields(obj.__dict__)
        updates = {
            k: plain_language(v) if k not in KEEP_VERBATIM else v
            for k, v in fields.items()
        }
        return obj.model_copy(update=updates)
    if isinstance(obj, list):
        return [plain_language(v) for v in obj]
    if isinstance(obj, dict):
        return {k: plain_language(v) for k, v in rehome_leaked_fields(obj).items()}
    if isinstance(obj, str) and not isinstance(obj, Enum):
        return plain_text(strip_tool_markup(obj))
    return obj


# Tipos de erro do Pydantic → texto em português (as mensagens originais vêm em inglês).
VALIDATION_ERROR_PT = {
    "missing": "campo obrigatório",
    "extra_forbidden": "campo não reconhecido",
    "float_parsing": "número inválido",
    "float_type": "número esperado",
    "int_parsing": "número inteiro inválido",
    "int_type": "número inteiro esperado",
    "int_from_float": "número inteiro esperado",
    "bool_parsing": "valor sim/não inválido",
    "bool_type": "valor sim/não esperado",
    "string_type": "texto esperado",
    "string_too_short": "texto curto demais",
    "string_too_long": "texto longo demais",
    "date_parsing": "data inválida",
    "date_from_datetime_parsing": "data inválida",
    "date_type": "data esperada",
    "datetime_parsing": "data e hora inválidas",
    "enum": "valor não permitido",
    "literal_error": "valor não permitido",
    "greater_than": "valor abaixo do mínimo",
    "greater_than_equal": "valor abaixo do mínimo",
    "less_than": "valor acima do máximo",
    "less_than_equal": "valor acima do máximo",
    "list_type": "lista esperada",
    "dict_type": "objeto esperado",
    "value_error": "valor inválido",
}


def pt_validation_error(errors: list[dict], limit: int = 3) -> str:
    """Erros de validação do Pydantic (`e.errors()`) em português: "campo › subcampo: motivo"."""
    parts = []
    for err in errors[:limit]:
        loc = " › ".join(
            str(x) for x in err.get("loc", ()) if x not in ("body", "query", "path")
        )
        reason = VALIDATION_ERROR_PT.get(err.get("type", ""), "valor inválido")
        if err.get("type") == "value_error" and err.get("msg"):
            # mensagem escrita em português pelo próprio validador (ex.: código da agência fora de 0 a 9999)
            reason = str(err["msg"]).removeprefix("Value error, ")
        if err.get("type") in ("enum", "literal_error") and (
            expected := (err.get("ctx") or {}).get("expected")
        ):
            reason += f" (use {expected})"
        parts.append(f"{loc}: {reason}" if loc else reason)
    more = len(errors) - limit
    return "; ".join(parts) + (f"; e mais {more} erro(s)" if more > 0 else "")


# Tarefas do modelo (chaves internas) → nome em português (o painel usa os mesmos rótulos).
TASK_PT = {
    "identify_attachments": "Identificação dos anexos",
    "scope": "Leitura do escopo",
    "quote_review": "Orçamento",
    "documents": "Leitura dos documentos",
    "related_tickets": "Chamados da agência",
    "photos": "Análise das fotos",
    "coherence": "Categoria e solução",
    "assessment": "Redação do parecer",
}


def error_message(e: BaseException) -> str:
    """Erro de execução para a tela, em português: "[quote_review] …" vira "Falha em Orçamento: …"."""
    text = str(e).strip()
    if m := re.match(r"^\[(\w+)\]\s*(.*)$", text, re.S):
        task, rest = m.groups()
        return (
            f"Falha em {TASK_PT.get(task, task.replace('_', ' '))}: {_friendly(rest)}"
        )
    return f"Falha na análise: {_friendly(text) or type(e).__name__}"


def _friendly(text: str) -> str:
    """Erros de rede do SDK em português: conexão recusada, sem internet ou tempo esgotado."""
    if re.search(
        r"APIConnectionError|ConnectError|Connection error|ConnectionError|getaddrinfo|Name or service not known",
        text,
    ):
        return "não foi possível conectar à API do modelo (sem internet, API fora do ar ou bloqueio de rede). Tente de novo em instantes"
    if re.search(r"APITimeoutError|ReadTimeout|timed out", text, re.I):
        return "a API do modelo não respondeu no tempo limite (fora do ar ou sobrecarregada). Tente de novo em instantes"
    return text
