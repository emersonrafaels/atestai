"""Formatos de saída do modelo (saída estruturada).

Cada classe vira o JSON Schema enviado em `output_config.format` via `client.messages.parse(output_format=...)`.
As descrições dos campos fazem parte das instruções: o modelo as lê junto com o schema.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .domain import AttachmentCategory, ItemClassification, Match, PhotoMoment


class LlmOutput(BaseModel):
    """Base das saídas estruturadas pedidas ao modelo (sem campos extras)."""

    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------- etapa 0: checklist
class IdentifiedAttachment(LlmOutput):
    """Identificação de um anexo pelo modelo rápido."""

    index: int = Field(description="Número do anexo, como no rótulo 'Anexo N'")
    category: AttachmentCategory = Field(
        description="Uma única categoria, a mais específica"
    )
    moment: PhotoMoment = Field(
        description="before = problema/estado anterior; after = resultado/peça nova; during = durante o serviço"
    )
    readable: bool = Field(
        description="false se escura, tremida, sem foco ou cortada a ponto de não identificar o conteúdo"
    )
    short_description: str = Field(
        description="Até 12 palavras, em português, dizendo o que aparece"
    )


class AttachmentIdentification(LlmOutput):
    """Saída da tarefa identify_attachments."""

    attachments: list[IdentifiedAttachment]


# --------------------------------------------------------------------------- validação 1: escopo
class Quantity(LlmOutput):
    """Quantidade citada no escopo."""

    description: str
    quantity: float
    unit: str


class ScopeReading(LlmOutput):
    """Saída da tarefa scope: o pedido traduzido em critérios de aceite."""

    local: str = Field(description="Local do serviço (agência, área)")
    environment: str = Field(
        description="Ambiente ou equipamento-alvo, como escrito no chamado"
    )
    equipment: str = Field(description="Equipamento citado, ou vazio")
    requested_services: list[str] = Field(
        description="Ações pedidas, ex.: 'repintar paredes', 'limpar e ajustar foco da câmera 04'"
    )
    mentioned_quantities: list[Quantity] = Field(
        description="Só quantidades explícitas no texto"
    )
    acceptance_criteria: list[str] = Field(
        description="Frases verificáveis para conferir orçamento e fotos"
    )
    expected_evidence: list[str] = Field(
        description=(
            "Evidências esperadas NA ETAPA do chamado: na aprovação do orçamento, fotos do problema (local, dano, extensão); "
            "no retorno após a execução, fotos/documentos que comprovem o RESULTADO pedido"
        )
    )
    before_evidence_applicable: bool = Field(
        description="true se o serviço altera o estado físico (reparo, troca, pintura, limpeza); false para testes/inspeções"
    )
    consistent_with_category_symptom: bool = Field(
        description="O texto do escopo é coerente com a categoria e o sintoma informados?"
    )
    coherence_note: str = Field(
        description="Se incoerente, explique em uma frase; senão vazio"
    )
    vague_scope: bool = Field(
        description="true se o texto não permite saber o que fazer, onde ou em quê, a ponto de impedir a conferência do orçamento"
    )
    vague_reason: str = Field(description="Se vago, por quê; senão vazio")


# --------------------------------------------------------------------------- validação 2: orçamento × escopo
class ItemReview(LlmOutput):
    """Conferência de um item do orçamento contra o escopo."""

    n: int
    classification: ItemClassification
    reason: str = Field(
        description="Uma frase objetiva que a pessoa analista possa usar como justificativa"
    )
    expected_quantity_max: float = Field(
        description="Maior quantidade plausível segundo o escopo; -1 se não dá para estimar"
    )
    plausible_quantity: bool
    duplicate_of: int = Field(
        description="n de um item ANTERIOR que cobra a mesma coisa; 0 se não há"
    )
    lpu_code: str = Field(description="Código equivalente na LPU, ou NO_REFERENCE")
    similar_lpu_code: str = Field(
        description=(
            "Só para item FORA DA LPU (Não LPU): código do item da LPU que cumpre a mesma função e poderia ter sido "
            "orçado no lugar (ex.: parede removível → parede de drywall); NO_REFERENCE se nenhum serve ou se o item é da LPU"
        )
    )


class ServiceCoverage(LlmOutput):
    """Um serviço pedido no chamado e os itens do orçamento que o executam (racional do engenheiro que aprova o orçamento)."""

    n: int = Field(description="Número do serviço na lista SERVIÇOS PEDIDOS")
    service: str = Field(description="O serviço pedido, como na lista")
    items: list[int] = Field(
        description="Itens do orçamento que executam este serviço; vazio se nenhum"
    )
    covered: Match = Field(
        description=(
            "yes = há item que executa o serviço por completo; partial = há item, mas ele não resolve todo o pedido (ex.: "
            "chapa de proteção sem organizar a fiação); no = nenhum item executa o serviço"
        )
    )
    note: str = Field(
        description="Uma frase de engenheiro: o que falta ou por que o item cobre o pedido"
    )


class QuoteReview(LlmOutput):
    """Saída da tarefa quote_review."""

    items: list[ItemReview]
    service_coverage: list[ServiceCoverage] = Field(
        description="Um registro para CADA serviço da lista SERVIÇOS PEDIDOS, na mesma ordem: que itens o executam e se cobrem o pedido"
    )
    notes: str


# --------------------------------------------------------------------------- validação 3: fotos
class AnalyzedPhoto(LlmOutput):
    """Leitura de uma foto pelo modelo de visão."""

    index: int
    environment: str = Field(
        description="Onde a foto foi tirada, ex.: 'backoffice', 'fachada externa', 'imagem de câmera de corredor'"
    )
    what_it_shows: str
    moment: PhotoMoment
    readable: bool = Field(
        description="Uma foto nítida de uma tela que mostra imagem desfocada É legível"
    )
    matches_scope: Match
    reason: str
    covered_items: list[int] = Field(
        description="Itens do orçamento que a foto evidencia"
    )
    contradicts_report: str = Field(
        "",
        description=(
            "Só para foto de relatório em PDF que traz no rótulo o texto ao lado (pergunta e resposta marcada): se a imagem "
            "CONTRADIZ a resposta, diga o que contradiz em uma frase (ex.: 'resposta diz câmera limpa, mas a lente aparece "
            "suja'); vazio se a imagem confirma a resposta, se não dá para saber ou se a foto não veio de relatório"
        ),
    )


class QuantityCheck(LlmOutput):
    """Contagem, somando as fotos, do que um item físico do orçamento cobra (peças, área, unidades)."""

    item: int = Field(description="Número do item do orçamento")
    what_was_counted: str = Field(
        description="O que foi contado, ex.: 'peças de piso quebradas', 'luminárias apagadas'"
    )
    per_photo: str = Field(
        description="Quanto aparece em cada foto, ex.: 'Anexo 2: 1; Anexo 3: 2'; mesmo ponto em duas fotos conta uma vez"
    )
    count_seen: float = Field(
        description="Total visto somando as fotos, na unidade contada (ex.: 7 peças)"
    )
    estimated_quantity: float = Field(
        description="Quantidade estimada NA UNIDADE DO ITEM (ex.: 7 peças de 45x45 cm = 1,42 m²); -1 se não dá para estimar"
    )
    reasoning: str = Field(
        description="Como chegou à estimativa (tamanho da peça assumido, margem de corte), em uma frase"
    )


class PhotoAnalysis(LlmOutput):
    """Saída da tarefa photos: foto a foto e a visão de conjunto."""

    photos: list[AnalyzedPhoto]
    has_before_photo: bool
    problem_assessment: str = Field(
        "",
        description=(
            "Leitura de engenheiro: o que as fotos mostram do problema (extensão, gravidade, risco à segurança ou ao uso da "
            "agência) e se isso justifica o serviço orçado, ou se o orçado parece insuficiente ou excessivo para o que se vê"
        ),
    )
    done_justification: str = Field(
        description=(
            "Só no retorno após a execução (vazio na aprovação do orçamento). Antes de decidir done_service: que foto mostra o "
            "resultado pedido e o que confirma (ou contradiz) o local"
        )
    )
    done_service: Match = Field(
        description=(
            "yes = foto legível mostra o RESULTADO pedido no local do escopo; partial = mostra o resultado, mas nada na imagem "
            "permite confirmar o local (e nada o contradiz); no = nenhuma foto mostra o resultado, ou a foto contradiz o local; "
            "undetermined = fotos ilegíveis ou chamado na aprovação do orçamento (o serviço ainda não foi feito)"
        )
    )
    items_without_photo: list[int] = Field(
        description="Só no retorno após a execução: itens físicos cobrados sem foto que os evidencie; vazio na aprovação do orçamento"
    )
    quantity_checks: list[QuantityCheck] = Field(
        description=(
            "Obrigatório para cada item da lista ITENS A CONTAR NAS FOTOS (e para outro item físico cobrado por quantidade ou "
            "área do que aparece nas fotos (piso, revestimento, peças, "
            "luminárias): some o que as fotos mostram e estime a quantidade na unidade do item. Itens que dependem da mesma área "
            "(ex.: demolição, piso novo e rejunte) recebem um check cada. Não inclua deslocamento, visita ou mão de obra genérica."
        )
    )
    notes: str


# --------------------------------------------------------------------------- documentos (OCR)
class ReadPrice(LlmOutput):
    """Preço que aparece num documento."""

    description: str = Field(description="Produto ou serviço como escrito no documento")
    value: float = Field(
        description="Preço unitário em reais, como número (ex.: 303.25)"
    )
    quote_item: int = Field(
        description="Número do item do orçamento a que este preço se refere; 0 se não corresponde a nenhum"
    )
    same_product: Match = Field(
        description=(
            "yes = mesmo produto do item (especificação e medidas batem); partial = parece o mesmo, mas o orçamento não traz "
            "especificação ou medidas para confirmar; no = outro produto ou outra especificação"
        )
    )


class ReportAnswer(LlmOutput):
    """Pergunta de relatório em formato checklist (comum na SISR) e a resposta marcada."""

    question: str = Field(description="A pergunta, como escrita (sem o número)")
    answer: Literal["yes", "no", "not_applicable", "blank", "other"] = Field(
        description=(
            "yes = Sim marcado; no = Não marcado; not_applicable = N/A; blank = nada marcado; other = resposta em texto "
            "ou valor (o texto vai em note)"
        )
    )
    note: str = Field(
        description="Observação escrita junto da resposta, ou a resposta em texto; vazio se não há"
    )
    has_photo: bool = Field(
        description="true se a pergunta tem foto ao lado no documento"
    )


class ReadDocument(LlmOutput):
    """Leitura (OCR) de um documento anexado e conferência com o chamado."""

    index: int
    kind: Literal[
        "service_report",
        "completion_certificate",
        "technical_report",
        "price_reference",
        "invoice",
        "other",
    ] = Field(
        description=(
            "service_report = relatório/ordem de atendimento do técnico; completion_certificate = termo de conclusão; "
            "technical_report = laudo ou relatório técnico; price_reference = anúncio, print de loja ou cotação de preço; "
            "invoice = nota fiscal ou recibo"
        )
    )
    handwritten: bool = Field(
        description="true se o conteúdo principal foi preenchido à mão"
    )
    legible: Match = Field(
        description="yes = dá para ler tudo; partial = partes ilegíveis; no = não dá para ler o conteúdo"
    )
    transcription: str = Field(
        description="Transcrição fiel do texto, na ordem de leitura; trechos que não dá para ler como [ilegível]"
    )
    issuer: str = Field(
        description="Empresa, loja ou pessoa que emitiu o documento; vazio se não aparece"
    )
    service_date: str = Field(
        description="Data do atendimento ou do documento em dd/mm/aaaa; vazio se não aparece"
    )
    start_time: str = Field(description="Hora de início (hh:mm); vazio se não aparece")
    end_time: str = Field(description="Hora de término (hh:mm); vazio se não aparece")
    branch: str = Field(
        description="Agência citada (código e/ou nome); vazio se não aparece"
    )
    problem: str = Field(description="Problema descrito no documento; vazio se não há")
    solution: str = Field(
        description="Solução ou serviço descrito no documento; vazio se não há"
    )
    has_signature: bool = Field(description="true se há assinatura ou carimbo")
    service_status: Match = Field(
        description=(
            "O documento PROVA que o serviço já foi feito? yes só com afirmação explícita: verbo no passado ('foi instalada', "
            "'trocamos', 'executado'), 'serviço concluído' marcado ou termo de conclusão/aceite assinado. no = descreve proposta, "
            "diagnóstico ou o que será feito. undetermined = só substantivo ('instalação de…', 'troca de…') ou não dá para saber"
        )
    )
    prices: list[ReadPrice] = Field(
        description="Preços que aparecem no documento (anúncio, cotação, nota)"
    )
    answers: list[ReportAnswer] = Field(
        default_factory=list,
        description=(
            "Relatório em formato checklist (pergunta + Sim/Não, às vezes com foto, comum na SISR): uma linha por pergunta, "
            "na ordem; vazio se o documento não tem esse formato"
        ),
    )
    matches_ticket: Match = Field(
        description=(
            "yes = o documento é deste chamado (agência, serviço) e confirma o que foi pedido/feito; no = algo ESCRITO contradiz o "
            "chamado (outra agência, outro serviço, outro equipamento); partial = é do contexto, mas não confirma o ponto pedido; "
            "undetermined = ilegível"
        )
    )
    divergences: list[str] = Field(
        description="Cada diferença concreta entre o documento e o chamado ou o orçamento; vazio se não há"
    )
    reason: str = Field(description="Uma frase justificando matches_ticket")


class DocumentAnalysis(LlmOutput):
    """Saída da tarefa documents."""

    documents: list[ReadDocument]
    notes: str


# --------------------------------------------------------------------------- chamados da mesma agência
class RelatedTicketJudgment(LlmOutput):
    """Comparação do chamado em análise com um chamado da mesma agência."""

    ticket_id: str = Field(description="Número do chamado comparado, como na lista")
    relation: Literal["same_problem", "related", "different"] = Field(
        description=(
            "same_problem = o mesmo problema, no mesmo local e equipamento (outro chamado aberto para a mesma falha, "
            "reaberto ou desdobrado); related = mesmo ambiente ou equipamento, ou um problema que pode ser causa ou "
            "consequência do outro, mas não o mesmo serviço; different = outro problema"
        )
    )
    probability: int = Field(
        ge=0,
        le=100,
        description="Chance, de 0 a 100, de os dois chamados tratarem do MESMO problema (pagaria duas vezes pelo mesmo serviço)",
    )
    matching_points: list[str] = Field(
        description="O que coincide, de forma concreta (local, equipamento, sintoma, serviço, itens); vazio se nada"
    )
    differences: list[str] = Field(
        description="O que diferencia os dois, de forma concreta; vazio se nada"
    )
    reason: str = Field(
        description="Uma ou duas frases para a pessoa analista justificando a chance"
    )


class RelatedTicketsReview(LlmOutput):
    """Saída da tarefa related_tickets: um julgamento por chamado da lista."""

    judgments: list[RelatedTicketJudgment]


# --------------------------------------------------------------------------- categoria e solução
Cause = Literal[
    "vandalism", "natural_disaster", "wear_or_failure", "other", "undetermined"
]


class CoherenceReview(LlmOutput):
    """Saída da tarefa coherence: a categoria e o sintoma batem com o problema? A solução resolve o problema?"""

    reported_problem: str = Field(
        description="O problema de verdade, em uma frase, segundo o texto e as evidências (fotos, documentos, respostas)"
    )
    cause: Cause = Field(
        description=(
            "Causa do problema segundo as evidências: vandalism = dano intencional de terceiros (quebra, arrombamento, "
            "pichação, furto, cabo cortado); natural_disaster = chuva forte, vendaval, enchente, raio, queda de árvore; "
            "wear_or_failure = desgaste, defeito, fim de vida útil, mau uso comum; other = outra causa (acidente, "
            "obra); undetermined = as evidências não permitem dizer"
        )
    )
    cause_evidence: str = Field(
        description="O que nas evidências indica a causa (cite foto, pergunta do relatório ou trecho do escopo); vazio se undetermined"
    )
    category_fits: bool = Field(
        description="A categoria do chamado é a especialidade certa para o problema?"
    )
    symptom_fits: bool = Field(
        description="O sintoma do chamado descreve o problema (e a causa, quando o sintoma é uma causa)?"
    )
    suggested_category: str = Field(
        description="Se a categoria não serve, o código da lista que serve; senão vazio"
    )
    suggested_symptom: str = Field(
        description="Se o sintoma não serve, o código da lista que serve; senão vazio"
    )
    classification_note: str = Field(
        description="Uma frase justificando a categoria e o sintoma (certos ou errados)"
    )
    solution: str = Field(
        description="A solução proposta ou executada, em uma frase (descrição da solução, itens do orçamento, documentos)"
    )
    solution_coherent: Match = Field(
        description=(
            "A solução resolve o problema relatado? yes = trata a causa e resolve; partial = trata só parte ou só o "
            "efeito (ex.: pinta sem tratar a infiltração); no = trata outra coisa ou não resolve; undetermined = não há "
            "informação da solução"
        )
    )
    solution_note: str = Field(
        description="Uma ou duas frases para a pessoa analista: por que a solução resolve (ou não) o problema"
    )


# --------------------------------------------------------------------------- parecer
class AssessmentText(LlmOutput):
    """Saída da tarefa assessment: resumo e mensagem ao fornecedor."""

    summary: str = Field(
        description="2 a 3 frases; comece pela recomendação e pelo motivo principal"
    )
    supplier_message: str = Field(
        description="Ações ao fornecedor, uma por apontamento; vazio se aprovar sem apontamentos ou análise detalhada"
    )


# --------------------------------------------------------------------------- contrato do fornecedor
CoverageKind = Literal["service", "part", "labor"]
CoverageStatus = Literal["included", "excluded", "limited"]


class ExtractedCoverage(LlmOutput):
    """Uma cobertura do contrato: o que a manutenção contratada inclui (ou exclui) sem cobrança à parte."""

    what: str = Field(description="O serviço, a peça ou a mão de obra, como o contrato descreve (curto)")
    kind: CoverageKind = Field(description="service = serviço/visita; part = peça ou material; labor = mão de obra")
    covered: CoverageStatus = Field(
        description=(
            "included = já incluído no contrato (não pode ser cobrado à parte); excluded = expressamente fora (pode ser "
            "cobrado); limited = incluído até um limite (quantidade, valor, frequência)"
        )
    )
    limit: str = Field(description="O limite, quando limited (ex.: 'até 2 visitas por mês'); senão vazio")
    clause: str = Field(description="Número da cláusula ou item do contrato (ex.: '4.2'); vazio se não houver")
    page: int = Field(description="Página do PDF onde está, pelo marcador [página N]")
    excerpt: str = Field(description="Trecho LITERAL do contrato que sustenta a cobertura (copie, não resuma; até 300 caracteres)")


class ExtractedPrice(LlmOutput):
    """Preço contratado de um serviço ou peça."""

    description: str = Field(description="O serviço ou a peça, como o contrato descreve")
    unit: str = Field(description="Unidade (un, m², h, visita, mês…); vazio se não houver")
    price: float = Field(description="Preço unitário em R$ (número, sem símbolo)")
    clause: str = Field(description="Cláusula, item ou anexo; vazio se não houver")
    page: int = Field(description="Página do PDF, pelo marcador [página N]")
    excerpt: str = Field(description="Trecho LITERAL com o preço (até 300 caracteres)")


class ContractExtraction(LlmOutput):
    """Saída da tarefa contract_extraction: o que o contrato do fornecedor cobre, com a fonte de cada ponto."""

    supplier_name: str = Field(description="Razão social ou nome da empresa contratada")
    supplier_cnpj: str = Field(description="CNPJ da contratada; vazio se não aparecer")
    categories: list[str] = Field(
        description="Códigos das CATEGORIAS da lista recebida que o contrato atende (o produto, ex.: tesouraria_segura)"
    )
    valid_from: str = Field(description="Início da vigência (dd/mm/aaaa); vazio se não aparecer")
    valid_to: str = Field(description="Fim da vigência (dd/mm/aaaa); vazio se indeterminado ou não aparecer")
    version: str = Field(description="Número do contrato, aditivo ou versão (ex.: 'Contrato 123/2026 – aditivo 2')")
    object: str = Field(description="O objeto do contrato em 1 a 3 frases: que serviços e equipamentos ele cobre")
    coverages: list[ExtractedCoverage] = Field(description="Tudo o que o contrato diz que está incluído, excluído ou limitado")
    prices: list[ExtractedPrice] = Field(description="Preços contratados (tabela de preços, anexo); vazio se não houver")


class ContractItemJudgment(LlmOutput):
    """Um item do orçamento conferido com o contrato."""

    item: int = Field(description="Número do item do orçamento")
    coverage: int = Field(
        description="Número da COBERTURA do contrato que trata exatamente o que o item cobra; 0 se nenhuma"
    )
    price: int = Field(description="Número do PREÇO CONTRATADO do mesmo serviço ou peça do item; 0 se nenhum")
    note: str = Field(description="Uma frase: por que a cobertura ou o preço se aplicam (ou por que nenhum se aplica)")


class ContractReview(LlmOutput):
    """Saída da tarefa contract_check: o pedido está no objeto do contrato e cada item cruza com que cobertura/preço."""

    object_fits: Match = Field(
        description=(
            "O serviço pedido no chamado faz parte do objeto do contrato? yes = faz; no = é de outra especialidade ou "
            "equipamento que o contrato não cobre; undetermined = o objeto não permite dizer. Nunca use partial."
        )
    )
    object_note: str = Field(description="Uma frase justificando object_fits, citando o objeto do contrato")
    items: list[ContractItemJudgment] = Field(description="Um julgamento por item do orçamento")
