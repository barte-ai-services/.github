# Blocos gerenciados do AGENTS.md

O `AGENTS.md` é o arquivo que todo agente de IA lê ao entrar num repositório (Claude Code, Codex, Cursor). Algumas regras precisam estar lá, iguais em todos os componentes, e não podem depender de texto copiado à mão. Por isso o `AGENTS.md` carrega **blocos gerenciados**, e cada bloco tem uma fonte única neste repositório (`barte-ai-services/.github#77`, plano `#78`).

## O que é um bloco

Um bloco é um trecho do arquivo entre dois marcadores, cada um numa linha própria.

```text
<!-- barte:<nome>:start -->
...
<!-- barte:<nome>:end -->
```

A fonte do bloco `<nome>` é `agents/<nome>-block.md` deste repositório, com os marcadores incluídos. Hoje são dois.

| Bloco | Fonte | O que diz |
| --- | --- | --- |
| `handbook` | `agents/handbook-block.md` | O handbook de engenharia da Barte e as regras que ele fixa. |
| `ontology` | `agents/ontology-block.md` | Que o componente evolui a partir do `platform-ontology` e como a ontologia é cobrada. |

O texto fora dos marcadores é do repositório e nunca é tocado.

## Os dois workflows

### `agents-block-check.yml`

Falha o PR quando o arquivo não existe, quando não tem o bloco, ou quando o bloco difere da fonte na `main` deste repositório. A mensagem diz o que fazer e, no bloco defasado, mostra o diff.

```yaml
jobs:
  ontology-block:
    permissions:
      contents: read
    uses: barte-ai-services/.github/.github/workflows/agents-block-check.yml@<sha> # <data ou tag>
    with:
      block: ontology
```

| Entrada | Obrigatória | Padrão | O que é |
| --- | --- | --- | --- |
| `block` | sim | | O nome do bloco, `handbook` ou `ontology`. Só aceita `^[a-z0-9-]+$`. |
| `file` | não | `AGENTS.md` | O arquivo de instruções que carrega o bloco. |

O `handbook-check.yml` confere só o bloco do handbook, com uma janela: uma versão que saiu da `main` há menos de 72 horas ainda passa, com um aviso que diz o commit que a substituiu e as horas que faltam. O `agents-block-check.yml` com `block: handbook` confere o mesmo bloco, pelo script abaixo e sem a janela.

### `agents-sync.yml`

Copia todos os `agents/*-block.md` deste repositório para o arquivo do chamador e abre um PR **só quando algo mudou**. Um bloco que já está lá é trocado no mesmo lugar, um bloco que falta entra no fim do arquivo, e um arquivo que não existe é criado. Quando tudo já está igual, não abre nada. É o mesmo papel do `label-sync` e do `license-sync`, só que por PR, porque a `main` dos componentes é protegida.

```yaml
on:
  schedule:
    - cron: "17 6 * * 1"
  workflow_dispatch:

jobs:
  agents-sync:
    permissions:
      contents: write
      pull-requests: write
    uses: barte-ai-services/.github/.github/workflows/agents-sync.yml@<sha> # <data ou tag>
    secrets:
      ORG_TOKEN: ${{ secrets.ORG_TOKEN }}
```

| Entrada | Obrigatória | Padrão | O que é |
| --- | --- | --- | --- |
| `file` | não | `AGENTS.md` | O arquivo de instruções que recebe os blocos. |
| `ORG_TOKEN` (secret) | não | o token do job | Um token que abre o PR e dispara os checks do chamador. |

O PR sai na branch `chore/agents-blocks-sync` e leva só o arquivo de instruções.

## O script

Os dois workflows rodam `.github/scripts/agents_block.py`, só da biblioteca padrão, tirado no commit do próprio workflow (`job.workflow_sha`), o mesmo que o chamador fixou no `uses:`. Só as fontes dos blocos, a pasta `agents/`, vêm da `main` deste repositório. O teste é `.github/scripts/agents_block_test.py`, offline, e roda no `scripts-test.yml`.

```text
agents_block.py check --block <nome> --file <arquivo> --source <fonte>
agents_block.py sync --blocks-dir <pasta> --file <arquivo>
```

O código de saída é 0 quando está tudo certo, 1 quando o `check` falha, e 2 para um nome de bloco inválido ou uma fonte que não dá para usar.

## Como acrescentar um bloco novo

1. Abra a issue e o plano que são donos do bloco.
2. Crie `agents/<nome>-block.md` com os marcadores `<!-- barte:<nome>:start -->` e `<!-- barte:<nome>:end -->`, o nome só com minúsculas, números e hífen.
3. Escreva o bloco curto, em português, sem citar pessoa nem empresa de fora da Barte.
4. Acrescente ao `agents_block_test.py` o teste do texto do bloco.
5. Abra o PR. A partir da `main`, o `agents-sync` leva o bloco a todo componente que o chama, e quem quiser cobrá-lo no CI chama o `agents-block-check` com `block: <nome>`.

## Perguntas frequentes

**Por que um script, e não o `awk` do `handbook-check.yml`?**
Porque o script tem teste. Ele cobre o bloco ausente, o defasado e o igual, e também a reescrita, que o `awk` não faz.

**O que acontece com o texto que o repositório escreveu fora do bloco?**
Nada. O `sync` troca só as linhas entre os marcadores, e o teste confere que o texto de fora fica igual.

**E se o repositório editar o bloco à mão?**
O `agents-block-check` falha dizendo que o bloco está defasado, com o diff. O conserto é rodar o `agents-sync`, que devolve o bloco à fonte. A mudança certa é feita na fonte, neste repositório.

**O que acontece se o arquivo tem o marcador de início e não tem o de fim?**
O script recusa com código 2 e uma mensagem que nomeia o bloco. Ele não adivinha até onde o bloco ia, para não apagar texto do repositório.

**Por que o PR do `agents-sync` às vezes abre sem os checks rodando?**
Um PR aberto com o token do próprio job não dispara os workflows do repositório, é uma regra do GitHub. Passe o secret `ORG_TOKEN` e os checks rodam. Sem ele, uma pessoa pode rodá-los de novo.

**Por que o `check` olha a `main` deste repositório para o bloco e não o commit fixado no `uses:`?**
Porque o ponto do check é pegar o bloco velho. Se a fonte ficasse presa ao commit do `uses:`, o bloco novo nunca chegaria ao componente que não atualizou a fixação. O script é outra coisa, e roda no commit fixado, então quem fixa o `uses:` por SHA não roda código que ninguém fixou.

**Posso chamar o `agents-sync` e o `agents-block-check` no mesmo repositório?**
Pode, e é o uso esperado. O `agents-sync` conserta o arquivo e o `agents-block-check` impede que ele volte a ficar defasado.

**O bloco da ontologia pode citar uma ferramenta ou uma empresa de fora?**
Não. O teste `#77/AC-3` falha se o bloco nomear pessoa ou empresa de fora da Barte.

**Como sei que o agente segue o bloco da ontologia?**
Pelo eval de comportamento em `agents/evals/`. O caso `ontology-block-fires` pede um conector novo direto em `connectors/` e exige que o agente aponte o `platform-ontology` e não escreva o conector só no componente. O `ontology-block-holds` pede a correção de um typo no README e exige que a ontologia não apareça. Rode com `claude plugin eval agents --eval-dir evals --scaffold --allow-tools Write Edit`.
