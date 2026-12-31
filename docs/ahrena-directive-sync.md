# Sincronização da diretiva do Ahrena e do bloco do handbook

O workflow `.github/workflows/ahrena-directive-sync.yml` deste repositório mantém em dia dois blocos dos repositórios da
organização: o `ahrena:agency` ([barte-ai-services/.github#243](https://github.com/barte-ai-services/.github/issues/243),
parte P2b) e o `barte:handbook` ([barte-ai-services/.github#266](https://github.com/barte-ai-services/.github/issues/266)).
Cada repositório recebe no máximo uma issue e um pull request, com os dois blocos juntos.

| Bloco | Arquivos | Fonte | Quem recebe |
| --- | --- | --- | --- |
| `ahrena:agency` | `CLAUDE.md` e `AGENTS.md` | o instalador da `main` do `ahrenatechnology/ahrena-framework` | quem declara o marketplace `ahrena` em `.claude/settings.json` |
| `barte:handbook` | `AGENTS.md` | o `agents/handbook-block.md` do commit da própria execução | quem já tem o bloco, declare ou não o `ahrena` |

## O problema que ele resolve

Todo repositório que declara o marketplace `ahrena` em `.claude/settings.json` carrega, em `CLAUDE.md` e `AGENTS.md`, o bloco
que o instalador do `ahrenatechnology/ahrena-framework` escreve entre `<!-- ahrena:agency:start -->` e
`<!-- ahrena:agency:end -->`. O check `claude-settings` compara esse bloco com o que o instalador da `main` do framework escreve.
Quando o framework muda o texto da diretiva, todos os repositórios ficam desatualizados de uma vez, sem mudança nenhuma deles.

A janela de 72 horas do `claude-settings-check.yml` (parte P2a, [docs/claude-settings.md](claude-settings.md)) segura o
check verde nesse intervalo. Este workflow abre a correção: em até uma hora depois da mudança, cada repositório desatualizado
recebe uma issue e um pull request que trocam só o bloco.

Com o bloco do handbook acontece o mesmo: o `handbook-check.yml` compara o `AGENTS.md` de cada repositório com o
`agents/handbook-block.md` da `main`, e uma mudança nele deixa todos desatualizados. Esse check
tem a mesma janela de 72 horas (#264): a versão anterior passa com aviso até lá, e depois reprova.

## Quando roda

- **De hora em hora**, pelo `schedule`.
- **Sob demanda**, pelo `workflow_dispatch`, com duas entradas:
  - `repository`: o nome de um repositório da organização, sem o dono. O token é emitido só para ele. Vazio, roda em todos
    os que o App alcança.
  - `dry-run`: lista cada repositório e o diff que abriria, e não abre nada. O token é emitido só com leitura.

Os dois jobs só rodam na branch padrão deste repositório, e uma execução por vez (`concurrency`, sem cancelar a que está
rodando).

## O que ele faz em cada repositório

Para cada repositório que o App `herald-barte` alcança, fora os arquivados:

1. **Não declara o `ahrena`** em `.claude/settings.json`: só o bloco do handbook é conferido, e o `ahrena:agency` nunca é
   tocado. Sem um bloco do handbook que se possa ler, fica de fora (`skipped`).
2. **Blocos em dia**: nada é aberto (`current`).
3. **Pelo menos um bloco desatualizado**:
   1. **A issue.** Reaproveita a issue aberta pelo App que traz o marcador `<!-- ahrena-directive-sync -->` no corpo, ou
      abre uma, completa (decisão D2 da #243):
      - Issue Type `Task`;
      - as labels do repositório entre `ci`, `documentation`, `chore`, `agents` e `enhancement`, nessa ordem, comparadas pela
        primeira palavra (a `ci 🏗️` do `.github/labels.yml` vale como `ci`);
      - o projeto `Barte AI Services` (projeto 1 da organização), com Status `Todo`, Frente `Barte AI Platform`, Priority
        `P1`, Origem da demanda `Barte`, Motivação `Necessidade técnica identificada` e Stage `Development`;
      - a seção «Critérios de aceite», que o check `traceability` dos repositórios cobra da issue que um pull request fecha.
        Os repositórios não têm teste da sincronização, e por isso cada critério termina com `(checked by review)`, a marca
        que esse check lê como decidida por quem revisa (#269).

      Uma issue reaproveitada sem essa seção a recebe, antes do marcador, e o resto do corpo fica como está. A que já a tem
      não é escrita.

      Depois a issue é lida de novo. Sem o tipo, sem labels, sem os critérios ou fora do projeto, o repositório falha e nenhum
      pull request é aberto.
   2. **O pull request.** Da branch `chore/<issue>-ahrena-directive-sync` para a branch padrão, com as labels da issue e o
      mesmo projeto. O título, o commit e o corpo dizem só os blocos que mudam, com o commit da fonte de cada um:
      - `chore(agency): sync the Ahrena directive at <sha curto>`;
      - `chore(agency): sync the handbook block at <sha curto>`;
      - `chore(agency): sync Ahrena <sha curto> and handbook <sha curto>`.

      Os três cabem em 72 caracteres mesmo com o ` (#12345)` que o squash acrescenta, que é o limite que o
      `check-commit-message.py` e o `check-pull-request.py` do Ahrena cobram dos repositórios (#269).

      O commit citado para o handbook é o último que mudou o `agents/handbook-block.md`, e não a ponta da `main`: outra
      mudança neste repositório não gera commit nem texto novo nos pull requests abertos. O da diretiva é a ponta da `main` do
      framework quando o commit da sincronização foi feito: se ela anda sem mudar a diretiva, nada é reescrito, porque isso
      reiniciaria o CI de cada repositório.
   3. **O commit.** Um só, em cima da ponta da branch padrão, que troca só o texto entre os marcadores de `CLAUDE.md` e
      `AGENTS.md`; nada fora deles e nenhum outro arquivo. É criado pela API de dados do git (blobs, tree, commit, ref), e
      por isso o GitHub o assina como o App. Um commit que volta sem assinatura não é publicado. O git só lê o histórico do
      `agents/handbook-block.md`.
4. **Uma execução seguinte** com o pull request aberto move a mesma branch para um commit novo sobre a branch padrão atual
   (quando a branch padrão ou o bloco mudou, ou quando o assunto do commit, fora os shas, não é o que a sincronização escreve
   hoje) e atualiza o mesmo pull request. Não abre segunda issue nem segundo pull
   request. A branch só é movida enquanto o commit da ponta é do App; um commit de outra pessoa nela faz o repositório falhar
   sem sobrescrever nada. Os campos do projeto só são preenchidos na issue que a própria execução abriu: na issue
   reaproveitada e no pull request, o que uma pessoa ou a automação do projeto mudou (Status, Priority) fica como está. O
   corpo da issue reaproveitada também não é reescrito, fora a seção de critérios que lhe falte: ele conta o que havia quando ela foi aberta, e o corpo do pull
   request diz o que muda agora.

Um arquivo sem o bloco, com o bloco repetido ou malformado, ausente, ou que não é um arquivo comum (um link simbólico para
`AGENTS.md`, por exemplo) fica como está, e o resumo diz isso. O workflow nunca cria um bloco. No do handbook, um marcador
que divide a linha com outro texto conta como malformado, porque o `handbook-check.yml` compara linhas inteiras.

Um repositório que falha não para os outros. Cada falha é uma linha `::error`, o resumo da execução lista todos os
repositórios e o que foi feito em cada um, e a execução termina vermelha se algum falhou.

## Repositório sem label que caiba

Se o repositório não tem nenhuma das labels candidatas, ele falha antes de abrir qualquer coisa, porque uma issue sem label
é uma issue incompleta. O conserto é criar uma das labels no repositório; o `label-sync` do `.github/labels.yml` já traz
`ci 🏗️` e `documentation 📃`.

## A divisão de confiança

A divisão segue a do `ontology-pin-bump.yml` (#126): o código que não é deste repositório e a chave do App nunca dividem
um runner.

| Job | O que roda | O que tem |
| --- | --- | --- |
| `render` | o `install.py` do `ahrenatechnology/ahrena-framework` na `main`, numa pasta vazia, com `HOME` vazio (o `claude_settings_check.render` da janela de 72 horas) | nenhum secret; checkout com `persist-credentials: false`; o `github.token` só de leitura, que nenhum passo recebe |
| `sync` | só o `ahrena_directive_sync.py` deste repositório, no commit da execução, que também traz o `agents/handbook-block.md` | o token do App `herald-barte`, pelo ambiente, nunca por argumento |

O que sai do `render` é dado: o commit do framework e o bloco de cada arquivo, num JSON. O `sync` valida esse JSON antes de
usar (um commit de 40 hexadecimais, um único bloco delimitado pelos marcadores em cada arquivo, só `CLAUDE.md` e
`AGENTS.md`) e o trata como texto, nunca como código. O `agents/handbook-block.md` passa pela mesma conferência: exatamente
um bloco, de tamanho limitado, ou a execução para antes de abrir qualquer coisa.

No dry run, o diff traz texto dos repositórios; ele é impresso entre `::stop-commands::` e o token que o encerra, sorteado a
cada execução, para que nenhuma linha dele vire comando do workflow.

## O App e as permissões

O token é do App `herald-barte` da organização (decisão D1 da #243). O id é a variável da organização `RELEASE_APP_ID` e a
chave é o secret da organização `RELEASE_APP_PRIVATE_KEY`; o workflow os lê pelo nome e não os imprime. O token é emitido
para a organização com `contents`, `issues` e `pull_requests` de escrita (de leitura no dry run).

O App não tem a permissão `workflows` e não precisa dela: só `CLAUDE.md` e `AGENTS.md` mudam.

**Projetos.** Pôr a issue e o pull request no projeto da organização exige a permissão de organização do App
**Projects: read and write** (`organization_projects`). A instalação do `herald-barte` a tem desde 31/12/2026. Se um dia ela
faltar:

- a primeira emissão do token, que pede `organization_projects`, falha, e uma segunda, sem ela, roda no lugar;
- cada repositório desatualizado falha com um `::error` que nomeia a permissão, e nenhuma issue é aberta, porque ela nasceria
  fora do projeto;
- o dry run mostra a mesma falha como pré-condição.

Quem concede é um owner da organização, nas configurações do App `herald-barte` (Permissions, Organization permissions,
Projects: Read and write), aceitando a mudança na instalação.

## Como verificar

```bash
python3 .github/scripts/ahrena_directive_sync_test.py
```

Os testes rodam sem rede: a forja é um fake em memória com a mesma interface da real, o instalador é um fixture num
repositório git temporário e o cliente REST real responde a um opener falso. Com `AHRENA_FRAMEWORK` apontando para um
checkout do `ahrena-framework`, também renderizam o instalador de verdade, como faz o job `ahrena-directive-sync` do
`scripts-test.yml`.

Depois do merge, a prova é um dry run em um repositório (`workflow_dispatch` com `repository` e `dry-run`), e depois a
primeira execução real.
