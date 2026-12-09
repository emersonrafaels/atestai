"""Contratos de exemplo (PDF com texto) para testar o upload em Admin → Contratos dos fornecedores.

Cada contrato é de um fornecedor que já tem chamados na base, para a análise mostrar os apontamentos do contrato:

    python generator/build_contract_samples.py      → data/contract_samples/*.pdf (+ LEIAME.md)

O PDF é escrito à mão (Helvetica, WinAnsiEncoding), sem biblioteca extra: o texto é selecionável, com acentos, e cada
página fica marcada para a extração citar a página da cláusula.
"""

from __future__ import annotations

import textwrap
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "contract_samples"

# ============================================================================ PDF mínimo com texto
PAGE_W, PAGE_H, MARGIN = 595, 842, 56  # A4 em pontos
WRAP = 92  # caracteres por linha no corpo (10 pt)


def _esc(text: str) -> bytes:
    raw = text.encode("cp1252", errors="replace")
    return raw.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")


@dataclass
class Doc:
    """Linhas por página: (fonte, tamanho, texto, recuo)."""

    pages: list[list[tuple[str, int, str, int]]] = field(default_factory=lambda: [[]])
    y: float = PAGE_H - MARGIN

    def _room(self, h: float) -> None:
        if self.y - h < MARGIN + 30:
            self.pages.append([])
            self.y = PAGE_H - MARGIN

    def line(self, text: str, font: str = "F1", size: int = 10, indent: int = 0, gap: float = 0) -> None:
        self.y -= gap
        self._room(size + 4)
        self.pages[-1].append((font, size, text, indent, self.y))  # type: ignore[arg-type]
        self.y -= size + 4

    def para(self, text: str, indent: int = 0, gap: float = 4) -> None:
        self.y -= gap
        for ln in textwrap.wrap(text, WRAP - indent // 6) or [""]:
            self.line(ln, indent=indent)

    def title(self, text: str, size: int = 13, gap: float = 10) -> None:
        self.line(text, "F2", size, gap=gap)

    def render(self) -> bytes:
        objs: list[bytes] = [b"<< /Type /Catalog /Pages 2 0 R >>", b""]
        fonts = (
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>",
        )
        objs += [f.encode() for f in fonts]  # 3 = F1, 4 = F2
        kids = []
        total = len(self.pages)
        for n, page in enumerate(self.pages, 1):
            ops = []
            for font, size, text, indent, y in page:  # type: ignore[misc]
                ops.append(b"BT /%s %d Tf %d %.1f Td (" % (font.encode(), size, MARGIN + indent, y) + _esc(text) + b") Tj ET")
            foot = f"Página {n} de {total}"
            ops.append(b"BT /F1 8 Tf %d 30 Td (" % (PAGE_W - MARGIN - 60) + _esc(foot) + b") Tj ET")
            stream = b"\n".join(ops)
            objs.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
            objs.append(
                (
                    f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {PAGE_W} {PAGE_H}] /Contents {len(objs)} 0 R "
                    "/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> >>"
                ).encode()
            )
            kids.append(len(objs))
        objs[1] = f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] /Count {len(kids)} >>".encode()
        out, offsets = b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n", []
        for n, o in enumerate(objs, 1):
            offsets.append(len(out))
            out += f"{n} 0 obj\n".encode() + o + b"\nendobj\n"
        xref = len(out)
        out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
        out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
        out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
        return out


# ============================================================================ contratos
BANK = "BANCO EXEMPLO S.A., inscrito no CNPJ sob o nº 60.000.000/0001-00, com sede em São Paulo/SP"


@dataclass
class Sample:
    file: str
    number: str
    supplier: str
    cnpj: str  # vazio = contrato sem CNPJ (a análise acha pelo nome)
    product: str  # o produto contratado (a categoria do cadastro)
    object: str
    start: str
    end: str
    monthly: str
    included: list[tuple[str, str]]  # (cláusula, texto)
    excluded: list[tuple[str, str]]
    limited: list[tuple[str, str]]
    prices: list[tuple[str, str, str]]  # (descrição, unidade, preço)
    tests: str  # o que o exemplo exercita (vai para o LEIAME)
    extra: list[tuple[str, str]] = field(default_factory=list)  # cláusulas a mais (aditivo, observações)


def build(s: Sample) -> bytes:
    d = Doc()
    d.title(f"CONTRATO DE PRESTAÇÃO DE SERVIÇOS DE MANUTENÇÃO Nº {s.number}", 14, gap=0)
    d.line(f"Produto: {s.product}", "F2", 11, gap=4)
    d.title("PARTES")
    d.para(f"CONTRATANTE: {BANK}, doravante denominado CONTRATANTE.")
    who = f"{s.supplier}, inscrita no CNPJ sob o nº {s.cnpj}" if s.cnpj else s.supplier
    d.para(f"CONTRATADA: {who}, doravante denominada CONTRATADA.")
    d.title("CLÁUSULA 1 – DO OBJETO")
    d.para(f"1.1 {s.object}")
    d.para("1.2 Os serviços serão prestados nas agências e postos de atendimento do CONTRATANTE relacionados no Anexo II, "
           "mediante abertura de chamado no sistema de gestão de manutenção.")  # fmt: skip
    d.title("CLÁUSULA 2 – DA VIGÊNCIA")
    d.para(f"2.1 O presente contrato vigora de {s.start} a {s.end}, podendo ser prorrogado por termo aditivo.")
    d.title("CLÁUSULA 3 – DO PREÇO E DO PAGAMENTO")
    d.para(f"3.1 Pela manutenção objeto deste contrato, o CONTRATANTE pagará à CONTRATADA o valor mensal fixo de {s.monthly}, "
           "que remunera integralmente os serviços e itens descritos na Cláusula 4.")  # fmt: skip
    d.para("3.2 Serviços e peças não incluídos no valor mensal serão pagos por chamado, conforme os preços unitários do "
           "Anexo I, mediante orçamento aprovado pelo CONTRATANTE antes da execução.")  # fmt: skip
    d.title("CLÁUSULA 4 – DO QUE ESTÁ INCLUÍDO NO VALOR MENSAL")
    d.para("Estão incluídos no valor mensal, sem qualquer cobrança adicional por chamado:")
    for cl, text in s.included:
        d.para(f"{cl} {text}", indent=12)
    if s.limited:
        d.title("CLÁUSULA 5 – DOS LIMITES")
        for cl, text in s.limited:
            d.para(f"{cl} {text}", indent=12)
    d.title("CLÁUSULA 6 – DO QUE NÃO ESTÁ INCLUÍDO")
    d.para("Não estão incluídos no valor mensal e serão orçados à parte, pelos preços do Anexo I:")
    for cl, text in s.excluded:
        d.para(f"{cl} {text}", indent=12)
    for cl, text in s.extra:
        d.para(f"{cl} {text}")
    d.title("CLÁUSULA 7 – DAS OBRIGAÇÕES DA CONTRATADA")
    d.para("7.1 Atender os chamados corretivos em até 24 horas nas capitais e 48 horas no interior.")
    d.para("7.2 Enviar fotos do antes e do depois de cada serviço e o relatório técnico assinado pelo responsável.")
    d.para("7.3 Manter equipe técnica habilitada e os equipamentos de proteção individual exigidos pelas normas vigentes.")
    d.title("CLÁUSULA 8 – DAS PENALIDADES")
    d.para("8.1 A cobrança de serviço ou peça já remunerados pelo valor mensal sujeita a CONTRATADA à glosa do valor e à "
           "multa de 10% sobre o valor indevidamente cobrado.")  # fmt: skip
    d.title("ANEXO I – TABELA DE PREÇOS UNITÁRIOS", gap=16)
    d.para("Preços unitários para serviços e peças não incluídos no valor mensal (Cláusula 6), já com impostos:")
    for desc, unit, price in s.prices:
        d.line(f"{desc}  —  unidade: {unit}  —  {price}", indent=12)
    d.title("ANEXO II – LOCAIS ATENDIDOS", gap=16)
    d.para("Todas as agências e postos de atendimento do CONTRATANTE no Estado de São Paulo.")
    d.line("São Paulo, 2 de janeiro de 2026.", gap=24)
    d.line("______________________________            ______________________________", gap=24)
    d.line(f"CONTRATANTE                                              {s.supplier}")
    return d.render()


SAMPLES = [
    Sample(
        file="01_beta_cftv.pdf",
        number="CT-2026/014",
        supplier="Fornecedor Beta Sistemas de Segurança Ltda.",
        cnpj="23.456.789/0001-01",
        product="CFTV (circuito fechado de TV)",
        object="Prestação de serviços de manutenção preventiva e corretiva do sistema de CFTV (câmeras, gravadores, fontes, "
        "cabeamento e conectores) das agências do CONTRATANTE.",
        start="01/01/2026",
        end="31/12/2026",
        monthly="R$ 4.800,00 (quatro mil e oitocentos reais)",
        included=[
            ("4.1", "Visita técnica e deslocamento para atendimento de chamados corretivos, sem limite de visitas."),
            ("4.2", "Mão de obra de diagnóstico, substituição de fonte, câmera ou conector e reconfiguração do gravador."),
            ("4.3", "Limpeza de lentes e ajuste de foco e de ângulo das câmeras."),
        ],
        limited=[],
        excluded=[
            ("6.1", "Peças e equipamentos novos (câmeras, fontes, gravadores, discos rígidos e conectores)."),
            ("6.2", "Cabeamento novo, cobrado por metro instalado."),
        ],
        prices=[
            ("Fonte de alimentação 12 V 5 A", "un", "R$ 120,00"),
            ("Câmera IP bullet 4 MP", "un", "R$ 1.900,00"),
            ("Cabo UTP cat6 instalado", "m", "R$ 32,00"),
            ("Conector balun", "un", "R$ 25,00"),
        ],
        tests="Chamados 00538890 (câmera sem imagem) e 00517706 (câmera desfocada). Visita técnica e mão de obra já estão "
        "incluídas (cl. 4.1 e 4.2) → **Item já coberto pelo contrato**; fonte a R$ 160 contra R$ 120 contratado, câmera a "
        "R$ 2.450 contra R$ 1.900 e cabo a R$ 45/m contra R$ 32/m → **Preço acima do contratado** (no lugar do de LPU).",
    ),
    Sample(
        file="02_kappa_alarme.pdf",
        number="CT-2026/022",
        supplier="Fornecedor Kappa Alarmes Ltda.",
        cnpj="01.234.567/0001-89",
        product="Alarme (sistema de intrusão)",
        object="Prestação de serviços de manutenção preventiva e corretiva dos sistemas de alarme de intrusão (centrais, "
        "teclados, sensores e sirenes) das agências do CONTRATANTE.",
        start="01/01/2026",
        end="31/12/2026",
        monthly="R$ 3.200,00 (três mil e duzentos reais)",
        included=[
            ("4.1", "Mão de obra de substituição de sensores, teclados e sirenes, inclusive o teste da zona na central."),
            ("4.2", "Programação e atualização da central de alarme."),
        ],
        limited=[
            ("5.1", "Visitas técnicas corretivas: estão incluídas até 2 (duas) visitas por agência por mês; a partir da "
                    "terceira visita no mês, a visita é cobrada pelo preço do Anexo I."),  # fmt: skip
        ],
        excluded=[("6.1", "Sensores, sirenes, baterias e demais peças novas.")],
        prices=[
            ("Sensor infravermelho passivo IVP com fio", "un", "R$ 140,00"),
            ("Bateria selada 12 V 7 Ah", "un", "R$ 95,00"),
            ("Visita técnica excedente", "vb", "R$ 180,00"),
        ],
        tests="Chamados 00537215 e 01000009 (sensor IVP da tesouraria). Visita técnica tem limite de 2 por mês (cl. 5.1) → "
        "**Coberto pelo contrato até um limite**; mão de obra incluída (cl. 4.1) → **Item já coberto**; sensor a R$ 175 "
        "contra R$ 140 contratado (00537215) → **Preço acima do contratado**.",
    ),
    Sample(
        file="03_epsilon_climatizacao.pdf",
        number="CT-2026/031",
        supplier="Fornecedor Épsilon Climatização Ltda.",
        cnpj="56.789.012/0001-34",
        product="Ar-condicionado (climatização)",
        object="Prestação de serviços de manutenção preventiva (PMOC) e corretiva dos aparelhos de ar-condicionado tipo split "
        "e self-contained das agências do CONTRATANTE, conforme a Lei 13.589/2018.",
        start="01/01/2026",
        end="31/12/2026",
        monthly="R$ 6.500,00 (seis mil e quinhentos reais)",
        included=[
            ("4.1", "Manutenção preventiva mensal do PMOC de todos os aparelhos: limpeza da evaporadora e da condensadora, "
                    "higienização com bactericida, verificação de pressões, correntes e funcionamento."),  # fmt: skip
            ("4.2", "Emissão e atualização do PMOC e dos relatórios mensais assinados pelo responsável técnico."),
        ],
        limited=[],
        excluded=[
            ("6.1", "Compressores, placas eletrônicas, motores e demais peças."),
            ("6.2", "Recarga de gás refrigerante, cobrada por quilo."),
        ],
        prices=[
            ("Recarga de gás R-410A", "kg", "R$ 85,00"),
            ("Capacitor de partida", "un", "R$ 70,00"),
        ],
        tests="Chamados 00531877 e 01000004 (preventiva PMOC dos splits). Limpeza, higienização e verificação de pressões "
        "já são da preventiva mensal (cl. 4.1) → **Item já coberto pelo contrato** em todos os itens: o orçamento inteiro "
        "fica em questão e a recomendação é devolver ao fornecedor.",
    ),
    Sample(
        file="04_atm_engenharia_sem_cnpj.pdf",
        number="CT-2026/045",
        supplier="ATM Engenharia LTDA",
        cnpj="",
        product="Elétrica – no-breaks e grupos geradores",
        object="Prestação de serviços de manutenção preventiva e corretiva de no-breaks, bancos de baterias e grupos "
        "geradores das agências do CONTRATANTE. Não fazem parte deste contrato obras civis, acabamentos, mobiliário, "
        "comunicação visual nem a manutenção de quadros de distribuição e circuitos de baixa tensão.",
        start="01/01/2026",
        end="31/12/2026",
        monthly="R$ 2.900,00 (dois mil e novecentos reais)",
        included=[("4.1", "Visita técnica e deslocamento para atendimento de chamados de no-break e gerador.")],
        limited=[],
        excluded=[("6.1", "Baterias, módulos de potência e peças dos geradores.")],
        prices=[("Bateria estacionária 12 V 45 Ah", "un", "R$ 690,00")],
        tests="Contrato **sem CNPJ**: a análise acha pelo nome do fornecedor. Chamados 04174630 (quadro de distribuição) e "
        "04159084 (chapa de acrílico): o objeto do contrato é só no-break e gerador → **Serviço fora do contrato** "
        "(análise detalhada).",
    ),
    Sample(
        file="05_iota_tesouraria_segura.pdf",
        number="CT-2026/052",
        supplier="Fornecedor Iota Segurança Eletrônica Ltda.",
        cnpj="90.123.456/0001-78",
        product="Tesouraria segura",
        object="Prestação de serviços de manutenção preventiva e corretiva das tesourarias seguras do CONTRATANTE: portas "
        "de tesouraria, fechaduras de retardo e biométricas, intertravamento e cofres.",
        start="01/03/2026",
        end="28/02/2027",
        monthly="R$ 5.400,00 (cinco mil e quatrocentos reais)",
        included=[
            ("4.1", "Visita técnica, deslocamento e mão de obra de manutenção corretiva das portas e do intertravamento."),
            ("4.2", "Lubrificação, regulagem e troca de segredo das fechaduras."),
        ],
        limited=[("5.1", "Aberturas de emergência: incluídas até 1 (uma) por mês por agência.")],
        excluded=[
            ("6.1", "Fechaduras novas, motores, placas eletrônicas e leitores biométricos."),
            ("6.2", "Serviços de serralheria e obras civis na tesouraria."),
        ],
        prices=[
            ("Fechadura eletrônica de retardo", "un", "R$ 2.300,00"),
            ("Leitor biométrico de acesso", "un", "R$ 1.150,00"),
            ("Abertura de emergência excedente", "vb", "R$ 450,00"),
        ],
        extra=[("6.3", "Termo aditivo nº 1: a partir de 01/09/2026, o valor mensal passa a R$ 5.650,00.")],
        tests="O produto do exemplo do pedido (**Tesouraria segura**), vigente de 01/03/2026 a 28/02/2027, com aditivo e "
        "um limite. Não há chamados dessa categoria na base: serve para conferir a extração (categoria, vigência, "
        "coberturas incluídas, excluídas e com limite, preços e páginas).",
    ),
]


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    lines = [
        "# Contratos de exemplo",
        "",
        "PDFs para testar o upload em **Configuração → Cadastros → Contratos dos fornecedores** (leitura pelo modelo, modo API).",
        "Gerados por `python generator/build_contract_samples.py`. Vigência de todos cobre os chamados da base (2026).",
        "",
        "Depois do upload: revise as coberturas e os preços, publique e rode os chamados indicados.",
        "",
    ]
    for s in SAMPLES:
        (OUT / s.file).write_bytes(build(s))
        lines += [f"## {s.file}", "", f"{s.supplier} · {s.product} · {s.number}", "", s.tests, ""]
    (OUT / "LEIAME.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"ok: {len(SAMPLES)} contratos em {OUT}")


if __name__ == "__main__":
    main()
