# Contratos de exemplo

PDFs para testar o upload em **Configuração → Cadastros → Contratos dos fornecedores** (leitura pelo modelo, modo API).
Gerados por `python generator/build_contract_samples.py`. Vigência de todos cobre os chamados da base (2026).

Depois do upload: revise as coberturas e os preços, publique e rode os chamados indicados.

## 01_beta_cftv.pdf

Fornecedor Beta Sistemas de Segurança Ltda. · CFTV (circuito fechado de TV) · CT-2026/014

Chamados 00538890 (câmera sem imagem) e 00517706 (câmera desfocada). Visita técnica e mão de obra já estão incluídas (cl. 4.1 e 4.2) → **Item já coberto pelo contrato**; fonte a R$ 160 contra R$ 120 contratado, câmera a R$ 2.450 contra R$ 1.900 e cabo a R$ 45/m contra R$ 32/m → **Preço acima do contratado** (no lugar do de LPU).

## 02_kappa_alarme.pdf

Fornecedor Kappa Alarmes Ltda. · Alarme (sistema de intrusão) · CT-2026/022

Chamados 00537215 e 01000009 (sensor IVP da tesouraria). Visita técnica tem limite de 2 por mês (cl. 5.1) → **Coberto pelo contrato até um limite**; mão de obra incluída (cl. 4.1) → **Item já coberto**; sensor a R$ 175 contra R$ 140 contratado (00537215) → **Preço acima do contratado**.

## 03_epsilon_climatizacao.pdf

Fornecedor Épsilon Climatização Ltda. · Ar-condicionado (climatização) · CT-2026/031

Chamados 00531877 e 01000004 (preventiva PMOC dos splits). Limpeza, higienização e verificação de pressões já são da preventiva mensal (cl. 4.1) → **Item já coberto pelo contrato** em todos os itens: o orçamento inteiro fica em questão e a recomendação é devolver ao fornecedor.

## 04_atm_engenharia_sem_cnpj.pdf

ATM Engenharia LTDA · Elétrica – no-breaks e grupos geradores · CT-2026/045

Contrato **sem CNPJ**: a análise acha pelo nome do fornecedor. Chamados 04174630 (quadro de distribuição) e 04159084 (chapa de acrílico): o objeto do contrato é só no-break e gerador → **Serviço fora do contrato** (análise detalhada).

## 05_iota_tesouraria_segura.pdf

Fornecedor Iota Segurança Eletrônica Ltda. · Tesouraria segura · CT-2026/052

O produto do exemplo do pedido (**Tesouraria segura**), vigente de 01/03/2026 a 28/02/2027, com aditivo e um limite. Não há chamados dessa categoria na base: serve para conferir a extração (categoria, vigência, coberturas incluídas, excluídas e com limite, preços e páginas).
