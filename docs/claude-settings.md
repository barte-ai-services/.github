# Conjunto mínimo do Claude Code e do Codex

Todo repositório da org traz a agência do Ahrena e o Forge da Barte para o Claude Code e para o Codex
(`barte-ai-services/.github#86`, plano `#87`). As fontes únicas são `agents/claude-settings.json` e
`agents/codex-config.toml`, neste repositório, e o workflow reutilizável `claude-settings-check.yml` recusa o PR de
quem não as traz.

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
`<!-- ahrena:agency:end -->`. Ele não conhece o marketplace `barte`, o `ref: main`, o `barte-ontology` nem o Codex. É isso
que o script cobre, sem reescrever o que o instalador faz.

## O conjunto mínimo

| Marketplace | Repositório | Ref |
|---|---|---|
| `ahrena` | `ahrenatechnology/ahrena-framework` | `main` |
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
- Um marketplace aponta para outro repositório, outra URL ou outra ref.
- Falta um plugin do mínimo, ou ele está desligado (`false`, `enabled = false`).
- Falta o `CLAUDE.md` ou o `AGENTS.md`.

A diretiva da Athena é decidida pelo `install.py --check` do ahrena-framework, que o workflow roda depois do script. Ele
recusa a diretiva ausente ou desatualizada e também exige no `.claude/settings.json` os plugins do núcleo da agência e os
de linguagem. Plugin a mais e chave a mais passam.

O teste é `.github/scripts/claude_settings_check_test.py`, com um repositório de exemplo por caso em
`.github/scripts/claude-settings-cases/`, e roda no `scripts-test.yml`. Os casos de diretiva rodam o instalador de
verdade, que o job busca na `main` do ahrena-framework.

## Passo a passo em cada repositório

1. Aplique o mínimo, na raiz do repositório. O `--apply` só acrescenta, é idempotente, nunca liga um plugin que alguém
   desligou e mantém as outras chaves e a ordem. O `.codex/config.toml` recebe as tabelas que faltam no fim do arquivo,
   sem reescrever as que existem.

   ```bash
   gh api repos/barte-ai-services/.github/contents/.github/scripts/claude_settings_check.py -H 'Accept: application/vnd.github.raw' > /tmp/claude_settings_check.py
   mkdir -p /tmp/agents && for f in claude-settings.json codex-config.toml; do
     gh api repos/barte-ai-services/.github/contents/agents/$f -H 'Accept: application/vnd.github.raw' > /tmp/agents/$f
   done
   python3 /tmp/claude_settings_check.py --apply --source-dir /tmp/agents
   ```

2. Rode o instalador do Ahrena, que escreve a diretiva em `CLAUDE.md` e `AGENTS.md` e liga o resto dos plugins.

   ```bash
   git clone --depth 1 https://github.com/ahrenatechnology/ahrena-framework.git /tmp/ahrena-framework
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
marketplace, e cada plugin traz o seu `.codex-plugin/plugin.json`.

## Entradas do workflow

| Entrada | Padrão | O que é |
|---|---|---|
| `settings` | `.claude/settings.json` | O arquivo de settings do Claude Code do repositório chamador. O do Codex é sempre `.codex/config.toml`. |
| `ref` | `main` | A ref de `barte-ai-services/.github` de onde vêm o script e as fontes. Só este repositório a troca, para testar uma mudança no próprio PR. |

O instalador vem sempre da `main` do `ahrena-framework`, por um terceiro checkout parcial.

## Perguntas frequentes

**O check lê as fontes de qual versão?** Da `main` deste repositório, por um segundo checkout. Subir o mínimo vale para todos os repositórios no PR seguinte, sem mover pin.

**Posso ligar um plugin que o mínimo não lista?** Pode. O mínimo é o piso, e plugin a mais passa.

**Posso desligar um plugin do mínimo?** Não. Um plugin do mínimo em `false` ou ausente reprova o PR, e o `--apply` não religa o que alguém desligou, então a pessoa o liga à mão.

**O instalador declara o `ahrena` sem `ref`. Isso reprova?** Reprova no check. O `--apply` acrescenta `ref: main` ao `ahrena` que tem o mesmo repositório e nenhum `ref`, e o instalador depois aceita a entrada como está.

**Por que o check baixa o instalador da `main` e não de um commit?** Para que uma diretiva nova da Athena chegue a todos os repositórios sem mover pin. O custo é que uma mudança do instalador pode deixar um repositório desatualizado, e a correção é rodar o instalador de novo.
