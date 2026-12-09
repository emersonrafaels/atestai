# Referências do Atest.AI

Dados de referência usados na análise, uma pasta por tipo de dado.

As bases em planilha (LPU e categorias/sintomas/locais) podem ser `.xlsx` (vale a primeira aba) ou `.csv` (UTF-8,
separador `;` ou `,`), sempre com o cabeçalho na 1ª linha. Se existirem as duas com o mesmo nome, vale a `.xlsx`. Tudo aqui é versionado no git:
cada mudança vira um commit, e os pareceres gravam a versão que usaram.

| Pasta | O que é | Quem mantém |
|---|---|---|
| `lpu/` | LPU (Lista de Preços Unitários) por esteira: `seta.xlsx`, `sisr.xlsx` (colunas `code`, `description`, `unit`, `reference_price`). O nome do arquivo é a esteira. | Arquivo editado e commitado |
| `catalog/` | Base de categorias, sintomas e locais visíveis no Atest.AI: `catalogo.xlsx` (colunas `esteira`, `categoria`, `sintoma`, `local`). Cada linha é uma combinação válida, com os nomes como aparecem na tela. | Arquivo editado e commitado |
| `contracts/` | Contratos dos fornecedores, cadastrados no admin (Cadastros → Contratos dos fornecedores). | Portal do admin; depois, commit |

## contracts/

```
contracts/
  <empresa>/                   uma pasta por empresa (nome do fornecedor; sem nome, o CNPJ)
    <data>/                    um contrato da empresa (todas as versões dele)
      v001.json                versão 1 (rascunho ou publicada)
      v002.json                versão 2 (ex.: aditivo, ou correção da revisão)
      <sha256[:16]>.pdf        o PDF de onde as versões foram extraídas
```

- Só a versão **publicada mais nova** de cada contrato vale na análise. As anteriores ficam para os pareceres que as usaram
  (o parecer grava o id `"<empresa>/<data>.vNNN"`).
- Editar uma versão publicada cria o próximo `vNNN` como rascunho. Rascunhos não valem na análise.
- O contrato é achado pelo CNPJ (ou, sem CNPJ, pelo nome) do fornecedor + a categoria do chamado, vigente na abertura.

## catalog/

`catalogo.xlsx` é de onde vêm as listas de escolha do chamado: as categorias de cada esteira (`SETA` ou `SISR`), os sintomas
de cada categoria e os locais de cada esteira. Basta uma linha para a combinação valer; um sintoma que aparece em todas as
categorias vale para todas.

- O código gravado no chamado é o do item de mesmo nome em `config/catalog.toml` (que vira só o dicionário de códigos).
  Um nome novo ganha um código gerado a partir do nome (`Porta de vidro` → `porta_de_vidro`): renomear um item na base
  cria outro código, então corrija o nome no TOML junto se quiser manter o código.
- Item do TOML que sai da base fica desativado: some das listas, mas chamados antigos continuam mostrando o nome.
- O portal de configuração (Categorias, sintomas e locais) continua gravando alterações por cima da base.
- Sem o arquivo, vale o cadastro de `config/catalog.toml`.
