# Conjunto mínimo do Claude Code e do Codex

Todo repositório da org traz a agência do Ahrena e o Forge da Barte para o Claude Code e para o Codex
(`barte-ai-services/.github#86`, plano `#87`). As fontes únicas são `agents/claude-settings.json` e
`agents/codex-config.toml`, neste repositório, e o workflow reutilizável `claude-settings-check.yml` recusa o PR de
quem não as traz. O catálogo do marketplace `ahrena` e o instalador da agência ficam fixados num commit
(`barte-ai-services/.github#117`, plano `#118`). O código dos plugins ainda não: ele segue a `main` do `ahrena-framework`.
O que o pin fixa e o que deixa solto está em [O pin do `ahrena`](#o-pin-do-ahrena).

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
`<!-- ahrena:agency:end -->`. Ele não conhece o marketplace `barte`, o commit fixado do `ahrena`, o `barte-ontology` nem o Codex. É isso
que o script cobre, sem reescrever o que o instalador faz.

## O conjunto mínimo

| Marketplace | Repositório | Ref |
|---|---|---|
| `ahrena` | `ahrenatechnology/ahrena-framework` | `b68b90f292a491f504ab79354c8d2924ff753ad4` (um commit, veja o pin abaixo) |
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

## O pin do `ahrena`

O marketplace `ahrena` vem de outra organização (`ahrenatechnology`), e os plugins dele trazem hooks, agentes e skills que
rodam no Claude Code e no Codex de quem trabalha no repositório. Com `ref: main`, o catálogo mudaria sem que ninguém o
visse num PR. Por isso o `ahrena` fica num commit, e subir esse commit é uma decisão revista num PR, como já é com o
`argos.yml` e os jobs `ontology-*`. O `barte` é nosso (`barte-ai-services/barte-forge`) e continua em `main`.

**A ref atual do `ahrena`:** `b68b90f292a491f504ab79354c8d2924ff753ad4`, a ponta da `main` do `ahrena-framework` em 2026-12-08
(`docs(engineering): describe build layers as up to four (#402)`). O repositório não tem tag nem release, por isso o pin é
um SHA.

### O que o pin fixa e o que ele não fixa

O pin fixa **o catálogo**, o `.claude-plugin/marketplace.json` do `ahrena-framework`, e **o instalador** (`install.py`),
os dois em `b68b90f`. Ele **não fixa o código dos plugins** (hooks, agentes e skills). Nesse commit, o catálogo declara
os 25 plugins como `{"source": "git-subdir", "url": "https://github.com/ahrenatechnology/ahrena-framework.git", "path": "...", "ref": "main"}`,
sem `sha`. Uma entrada de plugin com origem remota própria pode atualizar por conta própria, mesmo num marketplace
fixado. Então o código dos plugins segue a `main` do `ahrena-framework`: um commit novo dela chega ao Claude Code de quem
trabalha na org sem passar por um PR daqui.

Isso vale até o catálogo fixar as próprias entradas, com caminhos relativos como origem ou com um `sha` por entrada.
Depois disso, subir este pin também fixa o código. A fixação das entradas é do `ahrena-framework`, e a issue `#117` continua
aberta por causa dela.

No Codex, se ele resolve as entradas de um marketplace git a partir do checkout fixado, ou segue a `ref` de cada entrada,
não foi verificado. Não tome o `ref` do `.codex/config.toml` como garantia de que o código dos plugins ficou fixo.

Um só commit vale para quatro lugares, e eles andam juntos:

| Onde | O que leva |
|---|---|
| `agents/claude-settings.json` | `ahrena` com `source.ref` no SHA. O JSON do Claude Code é estrito e não aceita comentário, então a versão fica nesta doc. |
| `agents/codex-config.toml` | `ahrena` com `ref` no SHA e um comentário com o commit e a data. |
| `claude-settings-check.yml` e o job `claude-settings` do `scripts-test.yml` | o instalador (`install.py`) é baixado de `ahrenatechnology/ahrena-framework` nesse mesmo SHA, com a versão num comentário ao lado. |
| `.claude/settings.json` e `.codex/config.toml` deste repositório | `ahrena` no SHA, para o `ci` dele passar. |

O teste `.github/scripts/claude_settings_check_test.py` falha se o SHA do instalador nos dois workflows for diferente do
da fonte do Claude ou do Codex, se a fonte não for um SHA completo, ou se esta doc não nomear o SHA da fonte.

**Versão mínima do Claude Code.** Uma ref que é SHA vale a partir da v2.1.324. Na referência de marketplace, `ref` é
«Branch, tag, or the full lowercase SHA of a commit»: tem de ser o SHA completo, em minúsculas, com 40 caracteres. O Codex
aceita o mesmo SHA em `ref`.

**O check só compara.** O script não conhece nenhuma ref: ele exige que o repositório declare a mesma ref da fonte. Com a
fonte no SHA, `main`, `v1` ou outro SHA reprovam, e a mensagem diz a ref encontrada e a esperada.

**O `--apply` traz o pin.** O `--apply` troca a ref pela da fonte (no Claude Code, também a escreve quando o
marketplace não tem nenhuma), desde que o marketplace seja o mesmo repositório da fonte (no Codex, o mesmo `source_type` e
a mesma `source`). Isso vale para o `ahrena` e para o `barte`. Um marketplace de outro repositório o `--apply` não toca, e o check continua
reprovando. No `.codex/config.toml` o arquivo é editado como texto e só muda o valor da `ref`: comentários e linhas
vizinhas ficam. Se o texto não deixa achar a linha `ref` (uma tabela em linha, por exemplo), o `--apply` avisa que deixou
como está.

### Como subir o pin

1. Escolha o commit novo da `main` do `ahrena-framework` e leia o que mudou desde o atual (`gh api
   repos/ahrenatechnology/ahrena-framework/compare/<atual>...<novo> -q '.commits[].commit.message'`). O pin existe para que
   alguém leia isso antes. Enquanto as entradas do catálogo seguem a `main`, esse diff mostra o catálogo e o instalador
   que passam a valer, e não o código dos plugins que vai rodar.
2. Troque o SHA em todos os lugares de uma vez, a partir da raiz deste repositório:

   ```bash
   OLD=b68b90f292a491f504ab79354c8d2924ff753ad4; NEW=<o SHA completo do commit novo>
   grep -rlF "$OLD" agents .claude .codex .github docs | xargs sed -i "s/$OLD/$NEW/g"
   ```

   A linha `OLD=` desta doc também troca, e fica pronta para a próxima subida. Isso cobre as duas fontes, os dois workflows, as duas configurações deste repositório, os casos de
   `.github/scripts/claude-settings-cases/` e o teste. Depois ajuste à mão a versão que acompanha o SHA: o comentário do
   `agents/codex-config.toml`, os comentários `# main <data>, #<PR>` dos dois workflows, a ref atual e a data nesta seção, e
   o `2026-12-08` que o teste procura nesses comentários.
3. Rode `python3 -m unittest discover -s .github/scripts -p 'claude_settings_check_test.py' -v` (com `AHRENA_INSTALLER`
   apontando para o `install.py` do commit novo, para os casos de diretiva rodarem). Ele verifica que as fontes, os
   workflows e esta doc dizem o mesmo SHA.
4. Abra o PR. O `ci` roda o check contra as fontes novas.
5. Depois do merge, **cada repositório consumidor** roda o `--apply` (veja o passo a passo abaixo) e abre um PR com o
   resultado: ele traz o `ahrena` para o SHA novo nos dois arquivos (`.claude/settings.json` e `.codex/config.toml`).
   Subir o pin é, para o consumidor, um único `--apply` por repositório. Até lá o check dele falha, e é o aviso de que o
   pin subiu.

O workflow `traceability.yml` tem o seu próprio pin do `ahrena-framework` (`FRAMEWORK_REF`), que sobe separado.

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
- Um marketplace aponta para outro repositório, outra URL ou uma ref diferente da fonte. No `ahrena` isso inclui `main`, uma tag e outro SHA; no `barte`, qualquer uma que não seja `main`.
- Falta um plugin do mínimo, ou ele está desligado (`false`, `enabled = false`).
- Falta o `CLAUDE.md` ou o `AGENTS.md`.

A diretiva da Athena é decidida pelo `install.py --check` do ahrena-framework, que o workflow roda depois do script. Ele
recusa a diretiva ausente ou desatualizada e também exige no `.claude/settings.json` os plugins do núcleo da agência e os
de linguagem. Plugin a mais e chave a mais passam.

O teste é `.github/scripts/claude_settings_check_test.py`, com um repositório de exemplo por caso em
`.github/scripts/claude-settings-cases/`, e roda no `scripts-test.yml`. Os casos de diretiva rodam o instalador de
verdade, que o job busca no commit fixado do ahrena-framework.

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

2. Rode o instalador do Ahrena, que escreve a diretiva em `CLAUDE.md` e `AGENTS.md` e liga o resto dos plugins.

   ```bash
   git init -q /tmp/ahrena-framework
   git -C /tmp/ahrena-framework fetch -q --depth 1 https://github.com/ahrenatechnology/ahrena-framework.git b68b90f292a491f504ab79354c8d2924ff753ad4
   git -C /tmp/ahrena-framework checkout -q FETCH_HEAD
   python3 -I /tmp/ahrena-framework/engineering/development/skills/installing-the-agency/scripts/install.py .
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
plugins no Codex não foi verificado (veja [O que o pin fixa e o que ele não fixa](#o-que-o-pin-fixa-e-o-que-ele-não-fixa)).

## Entradas do workflow

| Entrada | Padrão | O que é |
|---|---|---|
| `settings` | `.claude/settings.json` | O arquivo de settings do Claude Code do repositório chamador. O do Codex é sempre `.codex/config.toml`. |
| `ref` | `main` | A ref de `barte-ai-services/.github` de onde vêm o script e as fontes. Só este repositório a troca, para testar uma mudança no próprio PR. |

O instalador vem do commit fixado do `ahrena-framework` (o do `ahrena` nas fontes), por um terceiro checkout parcial.

## Perguntas frequentes

**O check lê as fontes de qual versão?** Da `main` deste repositório, por um segundo checkout. Subir o mínimo vale para todos os repositórios no PR seguinte, sem mover pin do workflow. A exceção é o pin do `ahrena`: subir o commit reprova o check de quem ainda declara o antigo, até cada repositório rodar o `--apply`.

**Posso ligar um plugin que o mínimo não lista?** Pode. O mínimo é o piso, e plugin a mais passa.

**Posso desligar um plugin do mínimo?** Não. Um plugin do mínimo em `false` ou ausente reprova o PR, e o `--apply` não religa o que alguém desligou, então a pessoa o liga à mão.

**O instalador declara o `ahrena` sem `ref`. Isso reprova?** Reprova no check. O `--apply` acrescenta a ref da fonte (o SHA fixado) ao `ahrena` que tem o mesmo repositório e nenhum `ref` (e troca a que estiver diferente), e o instalador depois aceita a entrada como está.

**Por que o check baixa o instalador de um commit e não da `main`?** Porque o instalador é código de outra organização que roda no CI de todo repositório, e um commit fixo o torna revisável num PR. O custo é que uma diretiva nova da Athena só chega quando o pin sobe. O instalador e o catálogo do `ahrena` andam no mesmo commit, para que a diretiva que o check cobra seja a do catálogo que o repositório carrega. Isso não fixa o código dos plugins que o instalador liga: esse segue a `main` do `ahrena-framework` até o catálogo fixar as próprias entradas.

**Posso fixar o `ahrena` num SHA diferente do da fonte?** Não. O check compara por igualdade com a fonte, então outro SHA reprova, e o pin único é o ponto: a org inteira carrega o mesmo catálogo e o mesmo instalador, revistos num PR. O `--apply` traz de volta o repositório que se desviou. O código dos plugins ainda não tem essa garantia: ele segue a `main` do `ahrena-framework` até o catálogo fixar as próprias entradas.
