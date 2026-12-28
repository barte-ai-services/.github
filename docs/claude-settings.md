# Conjunto mínimo do Claude Code e do Codex

Todo repositório da org traz a agência do Ahrena e o Forge da Barte para o Claude Code e para o Codex
(`barte-ai-services/.github#86`, plano `#87`). As fontes únicas são `agents/claude-settings.json` e
`agents/codex-config.toml`, neste repositório, e o workflow reutilizável `claude-settings-check.yml` recusa o PR de
quem não as traz. O marketplace `ahrena`, o instalador da agência e o código dos plugins seguem a `main` do
`ahrena-framework`: o Ahrena nunca é fixado ([O Ahrena nunca é fixado](#o-ahrena-nunca-é-fixado)).

## As quatro coisas de cada repositório

| # | Arquivo | O que leva | Quem escreve |
|---|---|---|---|
| 1 | `.claude/settings.json` | os dois marketplaces e o conjunto mínimo | o script (`--apply`) e o instalador |
| 2 | `.codex/config.toml` | os dois marketplaces e o conjunto mínimo | o script (`--apply`) |
| 3 | `CLAUDE.md` | a diretiva de entrada da Athena | o instalador |
| 4 | `AGENTS.md` | a diretiva de entrada da Athena | o instalador |

O instalador é o do Ahrena (`installing-the-agency/scripts/install.py`, em `ahrenatechnology/ahrena-framework`). Ele
declara o marketplace `ahrena` sem `ref`, liga os 12 plugins do núcleo da agência e os plugins de linguagem que ele
detecta pelos arquivos do repositório, e escreve a diretiva entre `<!-- ahrena:agency:start -->` e
`<!-- ahrena:agency:end -->`. Ele não conhece o marketplace `barte`, a `ref` do `ahrena`, o `barte-ontology` nem o Codex. É isso
que o script cobre, sem reescrever o que o instalador faz.

## O conjunto mínimo

| Marketplace | Repositório | Ref |
|---|---|---|
| `ahrena` | `ahrenatechnology/ahrena-framework` | `main` (nunca fixado, veja abaixo) |
| `barte` | `barte-ai-services/barte-forge` | `main` |

No Claude Code o marketplace é `source: github` com `repo`; no Codex é `source_type = "git"` com a URL
`https://github.com/<repo>.git`.

Plugins ligados em todo repositório, nos dois:

- `ahrena-foundation@ahrena`
- `ahrena-contributing@ahrena`
- `ahrena-engineering-fundamentals@ahrena`
- `ahrena-engineering-development@ahrena` (a Athena)
- `ahrena-engineering-delivery@ahrena`
- `ahrena-engineering-code-review@ahrena` (o Argos)
- `ahrena-engineering-quality@ahrena`
- `ahrena-engineering-security@ahrena`
- `barte-ontology@barte`

## O Ahrena nunca é fixado

O Ahrena nunca é fixado num commit, numa tag ou numa versão. O marketplace `ahrena`, o instalador (`install.py`) e o
código dos plugins seguem a `main` do `ahrena-framework`, como o `barte` segue a `main` do `barte-ai-services/barte-forge`.

**Por quê.** O Ahrena é nosso, e as melhorias dele só chegam a quem usa a versão recente. Um pin segura essas melhorias
fora dos repositórios: o pin anterior (`#118`) deixou 26 repositórios 21 commits atrás da `main`. Decisão de Fernando em
27/12/2026, registrada na issue `#181`. Quem precisa entender o que mudou lê o histórico da `main` do `ahrena-framework`;
o job do check imprime no log o commit do instalador que usou.

O que isso cobre:

- **O catálogo**, o `.claude-plugin/marketplace.json`, vem da `main`. As entradas dele são `git-subdir` com `ref: main`,
  então o código dos plugins (hooks, agentes e skills) também segue a `main`, no Claude Code. No Codex, se as entradas
  são resolvidas a partir do checkout do marketplace ou da `ref` de cada entrada não foi verificado, e o resultado é o
  mesmo: as duas são `main`.
- **O instalador** que o check roda (`claude-settings-check.yml`) e o que o teste roda (o job `claude-settings` do
  `scripts-test.yml`) vêm da `main`. A diretiva da Athena que o check cobra é a que o instalador da `main` escreve.

### A troca do pin para a `main`

Até a `#184`, o `ahrena` e o instalador estavam no commit `b68b90f292a491f504ab79354c8d2924ff753ad4` (a ponta da `main` em
2026-12-08). A troca anda em duas etapas, para que nenhum repositório fique vermelho no meio:

1. **Etapa 1 (`#184`, este repositório).** As fontes, os dois workflows, os casos e esta doc vão para a `main`. Durante a
   troca, o check também aceita:
   - o `ahrena` declarado em `b68b90f2` no `.claude/settings.json` ou no `.codex/config.toml`, com um `::warning` que
     manda rodar o `--apply`;
   - a diretiva que o instalador de `b68b90f2` escreveu. O instalador da `main` escreve outra (a descrição da Athena
     mudou e entraram duas linhas novas, `person-facing-text` e `automating-recurring-failures`) e liga um plugin a mais
     (`ahrena-engineering-llm-systems`), então o `install.py --check` da `main` reprova todo repositório que ainda não
     rodou o instalador novo. O script roda o `--check` da `main` primeiro; só quando ele acha a diretiva desatualizada
     ou ausente, roda o de `b68b90f2`, e se esse aprova o check passa com um `::warning`. Um erro do instalador
     (saída 2, por exemplo um `settings.json` malformado) não é diretiva desatualizada e reprova na hora.
2. **Etapa 2 (`#185`).** Cada repositório roda o `--apply` e o instalador da `main` (veja o passo a passo) num PR próprio.
   Depois do último, o check deixa de aceitar `b68b90f2` e o instalador antigo, e um commit fixado reprova.

O `--apply` troca a ref pela da fonte (no Claude Code, também a escreve quando o marketplace não tem nenhuma), desde que
o marketplace seja o mesmo repositório da fonte (no Codex, o mesmo `source_type` e a mesma `source`). Isso vale para o
`ahrena` e para o `barte`. Para o consumidor, sair do pin é um único `--apply` por repositório, seguido do instalador. Um
marketplace de outro repositório o `--apply` não toca, e o check continua reprovando. No `.codex/config.toml` o arquivo é
editado como texto e só muda o valor da `ref`: comentários e linhas vizinhas ficam. Se o texto não deixa achar a linha
`ref` (uma tabela em linha, por exemplo), o `--apply` avisa que deixou como está.

O teste `.github/scripts/claude_settings_check_test.py` falha se uma fonte ou um dos dois workflows voltar a fixar o
`ahrena`, se o check deixar de aceitar `b68b90f2` durante a troca, ou se esta doc deixar de dizer que o Ahrena não é fixado.

O workflow `traceability.yml` tem o seu próprio pin do `ahrena-framework` (`FRAMEWORK_REF`), fora desta troca.

## O que cada repositório acrescenta

O mínimo é o piso. Cada repositório liga, além dele, o que o seu trabalho pede.

- **A linguagem e a frente** vêm do instalador, que as detecta. No `.claude/settings.json` ficam em `enabledPlugins`.
- **A área** são os plugins `barte-*@barte` da área do repositório.
- **Atenção no Codex.** Nem todo plugin `barte-*` tem manifesto do Codex (`.codex-plugin/plugin.json`). Um plugin de área
  só entra no `.codex/config.toml` quando o manifesto existe no `barte-forge` (e no `brain`, para o `barte-docs`). Sem
  manifesto, o plugin fica só no Claude Code. Os nove do mínimo têm manifesto.

Outras chaves e tabelas (`permissions`, `$schema`, `hooks`, `[features]`, `[mcp_servers.*]`) são do repositório e o check não
olha para elas.

## Como o check decide

O script `.github/scripts/claude_settings_check.py` (Python 3.11 ou mais novo, só biblioteca padrão) escreve uma linha
`::error` por problema.

- `.claude/settings.json` ou `.codex/config.toml` não existe, ou não é JSON ou TOML válido.
- Falta o marketplace `ahrena` ou o `barte`.
- Um marketplace aponta para outro repositório, outra URL ou uma ref diferente da fonte (`main`). Uma tag ou um SHA reprovam; durante a troca, `b68b90f2` no `ahrena` passa com um `::warning`.
- Falta um plugin do mínimo, ou ele está desligado (`false`, `enabled = false`).
- Falta o `CLAUDE.md` ou o `AGENTS.md`.

A diretiva da Athena é decidida pelo `install.py --check` do ahrena-framework da `main`, que o workflow roda pelo script
(`--directive`), depois do check dos arquivos; durante a troca, o de `b68b90f2` é a segunda opinião. Ele
recusa a diretiva ausente ou desatualizada e também exige no `.claude/settings.json` os plugins do núcleo da agência e os
de linguagem. Plugin a mais e chave a mais passam.

### A janela de 72 horas da diretiva

Quando o `ahrena-framework` muda o texto da diretiva, todo repositório fica com a diretiva antiga ao mesmo tempo, sem
mudança própria. Para dar tempo ao PR que atualiza cada repositório, o check aceita, por 72 horas, a diretiva que o
instalador escrevia logo antes dessa mudança (`#243`, decisão de Fernando em 28/12/2026).

- **Como acha a diretiva anterior.** O workflow busca a `main` do `ahrena-framework` com o histórico inteiro
  (`fetch-depth: 0`) e passa o checkout ao script com `--directive-history`. O script procura, do mais novo para o mais
  antigo, o commit que mudou o bloco que o instalador escreve: roda o instalador de cada commit, e do commit anterior a
  ele, numa pasta vazia, e compara os blocos. Mudança no `agency.json` ou em outro arquivo que não mexe no bloco não conta.
- **Dentro da janela** (a mudança tem menos de 72 horas), um `CLAUDE.md` ou `AGENTS.md` com exatamente o bloco anterior
  passa, com um `::warning` que diz o commit da mudança e quantas horas faltam.
- **Depois da janela** (72 horas ou mais), o mesmo repositório reprova com um `::error` que diz o commit e que a janela
  acabou.
- **O que a janela não muda.** A diretiva ausente, ou uma que não é nem a atual nem a anterior, reprova como antes. A
  janela só aceita o que o instalador aprovaria com o bloco atual: o script roda o `--check` numa cópia do repositório
  com o bloco trocado, então um plugin que falta continua reprovando. Erro do instalador (saída 2) reprova na hora.
  Se o histórico não dá para ler, não abre janela nenhuma.
- **Hoje e depois.** Hoje a `main` do `ahrena-framework` traz a `ahrena-framework#506`: o `install.py --check` só avisa de
  uma diretiva desatualizada e sai com 0. Enquanto for assim, quem decide é o instalador, e a janela só acrescenta o
  `::warning` (com as horas que faltam, ou dizendo que a janela acabou), sem deixar ninguém vermelho. Quando a
  `ahrena-framework#514` voltar a reprovar a diretiva desatualizada, a janela passa a valer como descrito acima.
- **Sem permissão nova.** O `ahrena-framework` é público: o checkout não leva credencial (`persist-credentials: false`), o
  job continua só com `contents: read`, e nenhum chamador muda nada. O script lê o histórico do checkout local e roda cada instalador antigo com um `HOME` vazio, sem credencial.

A janela é testada sem rede, com um instalador de exemplo (`.github/scripts/claude-settings-grace/install.py`) que o teste
põe num repositório git temporário, um commit por versão, e também contra o histórico real da `main`, no `scripts-test.yml`.
O chamador fixado num commit deste repositório anterior à janela (por exemplo `@3440adf`) não a recebe.

O teste é `.github/scripts/claude_settings_check_test.py`, com um repositório de exemplo por caso em
`.github/scripts/claude-settings-cases/`, e roda no `scripts-test.yml`. Os casos de diretiva rodam o instalador de
verdade, que o job busca na `main` do ahrena-framework (e em `b68b90f2`, durante a troca). A escolha entre os dois
instaladores é testada sem rede, com instaladores falsos.

## Passo a passo em cada repositório

1. Aplique o mínimo, na raiz do repositório. O `--apply` acrescenta o que falta e traz a ref dos marketplaces para a da
   fonte, é idempotente, nunca liga um plugin que alguém desligou e mantém as outras chaves e a ordem. O
   `.codex/config.toml` recebe as tabelas que faltam no fim do arquivo e, nas que existem, só o valor da `ref` muda.

   ```bash
   gh api repos/barte-ai-services/.github/contents/.github/scripts/claude_settings_check.py -H 'Accept: application/vnd.github.raw' > /tmp/claude_settings_check.py
   mkdir -p /tmp/agents && for f in claude-settings.json codex-config.toml; do
     gh api repos/barte-ai-services/.github/contents/agents/$f -H 'Accept: application/vnd.github.raw' > /tmp/agents/$f
   done
   python3 /tmp/claude_settings_check.py --apply --source-dir /tmp/agents
   ```

2. Rode o instalador do Ahrena com `--scope project`, que escreve a diretiva em `CLAUDE.md` e `AGENTS.md` e liga o
   resto dos plugins no `.claude/settings.json` do repositório. Sem `--scope project`, o instalador da `main` grava
   nas configurações do usuário (ahrena-framework#504), e o `--check` do passo 3 reprova os plugins que faltam no
   repositório.

   ```bash
   git init -q /tmp/ahrena-framework
   git -C /tmp/ahrena-framework fetch -q --depth 1 https://github.com/ahrenatechnology/ahrena-framework.git main
   git -C /tmp/ahrena-framework checkout -q FETCH_HEAD
   python3 -I /tmp/ahrena-framework/engineering/development/skills/installing-the-agency/scripts/install.py --scope project .
   ```

   O instalador imprime a nota do Codex. A agência funciona com `agents.max_depth = 1` e a Athena chama os builders
   direto. Para uma árvore mais funda, ponha `agents.max_depth = 2` na configuração do Codex.
3. Chame o check no `ci.yml`:

   ```yaml
   on:
     pull_request:
     push:
       branches: [main]

   jobs:
     claude-settings:
       uses: barte-ai-services/.github/.github/workflows/claude-settings-check.yml@main
       permissions:
         contents: read
   ```

No PR o check aparece como `claude-settings / claude-settings`. Torná-lo obrigatório no ruleset é do dono da org.

Quando o repositório já tem `AGENTS.md` com blocos gerenciados da Barte (`<!-- barte:NAME:start -->`), a diretiva do
Ahrena entra depois deles, com marcadores próprios, e o `agents-block-check` e o `agents-sync` não a tocam.

## O Codex na primeira vez

O Codex só lê o `.codex/config.toml` de um projeto em que a pessoa confiou (`trusted`). Ao abrir o repositório pela primeira
vez, confie nele e busque os marketplaces:

```bash
codex plugin marketplace upgrade
codex plugin list
```

O `list` mostra cada plugin do mínimo como instalado e habilitado. O Codex lê o `.claude-plugin/marketplace.json` de cada
marketplace, e cada plugin traz o seu `.codex-plugin/plugin.json`. Que o `ref` do marketplace fixe também o código dos
plugins no Codex não foi verificado (veja [O Ahrena nunca é fixado](#o-ahrena-nunca-é-fixado)).

## Entradas do workflow

| Entrada | Padrão | O que é |
|---|---|---|
| `settings` | `.claude/settings.json` | O arquivo de settings do Claude Code do repositório chamador. O do Codex é sempre `.codex/config.toml`. |
| `ref` | `main` | A ref de `barte-ai-services/.github` de onde vêm o script e as fontes. Só este repositório a troca, para testar uma mudança no próprio PR. |

O instalador vem da `main` do `ahrena-framework`, por um terceiro checkout, com o histórico inteiro para a janela de 72
horas; durante a troca, um quarto traz o de `b68b90f2`.

## Perguntas frequentes

**O check lê as fontes de qual versão?** Da `main` deste repositório, por um segundo checkout. Subir o mínimo vale para todos os repositórios no PR seguinte, sem mover pin do workflow.

**Posso ligar um plugin que o mínimo não lista?** Pode. O mínimo é o piso, e plugin a mais passa.

**Posso desligar um plugin do mínimo?** Não. Um plugin do mínimo em `false` ou ausente reprova o PR, e o `--apply` não religa o que alguém desligou, então a pessoa o liga à mão.

**O instalador declara o `ahrena` sem `ref`. Isso reprova?** Reprova no check. O `--apply` acrescenta a ref da fonte (`main`) ao `ahrena` que tem o mesmo repositório e nenhum `ref` (e troca a que estiver diferente), e o instalador depois aceita a entrada como está.

**Por que o check baixa o instalador da `main`?** Porque o Ahrena nunca é fixado: a diretiva nova da Athena e as
regras novas chegam a todo repositório assim que entram na `main` do `ahrena-framework`, sem um pin para subir. O custo é
que uma diretiva nova reprova o check de quem ainda tem a antiga, até rodar o instalador; o check diz isso e o conserto é
rodar o instalador. A diretiva imediatamente anterior ainda passa por 72 horas depois da mudança (veja
[A janela de 72 horas da diretiva](#a-janela-de-72-horas-da-diretiva)).

**Posso fixar o `ahrena` num SHA ou numa tag?** Não. O Ahrena nunca é fixado, e o check reprova qualquer ref que não seja
`main` (durante a troca, `b68b90f2` ainda passa com aviso). O `--apply` traz de volta o repositório que se desviou.
