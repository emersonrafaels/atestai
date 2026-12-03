"""Marcação de chamada de ferramenta que vaza do modelo para os textos não chega ao parecer nem ao painel."""

from atest.formatting import plain_language, strip_tool_markup
from atest.llm_schemas import AssessmentText

LEAK = (
    "Recomendo devolver ao fornecedor: o preço está 38% acima do anúncio.</parameter>\n"
    '<parameter name="supplier_message">Enviar a especificação da chapa; justificar o preço.'
)


def test_leaked_field_goes_back_to_its_own_field():
    text = AssessmentText.model_construct(summary=LEAK, supplier_message="")
    out = plain_language(text)
    assert (
        out.summary
        == "Recomendo devolver ao fornecedor: o preço está 38% acima do anúncio."
    )
    assert (
        out.supplier_message == "Enviar a especificação da chapa; justificar o preço."
    )


def test_leak_never_overwrites_a_filled_field():
    text = AssessmentText.model_construct(
        summary=LEAK, supplier_message="Mensagem já escrita."
    )
    out = plain_language(text)
    assert (
        out.supplier_message == "Mensagem já escrita."
        and "parameter" not in out.summary
        and "Enviar" not in out.summary
    )


def test_stray_tags_are_removed_and_plain_text_is_untouched():
    assert (
        strip_tool_markup("Item 1 acima da tabela.</parameter>")
        == "Item 1 acima da tabela."
    )
    assert strip_tool_markup('<invoke name="x">texto</invoke>') == "texto"
    assert (
        strip_tool_markup("Cobrado 4,6 m² < 8 peças; preço > referência")
        == "Cobrado 4,6 m² < 8 peças; preço > referência"
    )
    assert plain_language({"a": ["ok </parameter>"]}) == {"a": ["ok"]}


def test_english_jargon_becomes_portuguese():
    from atest.formatting import plain_text

    assert (
        plain_text("Sintoma Falha elétrica é mais adequado que o item catch all usado.")
        == "Sintoma Falha elétrica é mais adequado que o item genérico usado."
    )
    assert plain_text("O sintoma Catch-all não serve.") == "O sintoma genérico não serve."


def test_bare_field_name_tags_are_removed():
    assert (
        strip_tool_markup(
            "Nenhum item consta na LPU e não há preço de mercado anexado; não pode ser validado por ora.</summary>"
        )
        == "Nenhum item consta na LPU e não há preço de mercado anexado; não pode ser validado por ora."
    )
    assert strip_tool_markup("<supplier_message>Enviar a nota.") == "Enviar a nota."
    assert strip_tool_markup("de 3 <b>itens</b>") == "de 3 itens"
    assert strip_tool_markup("medida < 8 e > 2") == "medida < 8 e > 2"
