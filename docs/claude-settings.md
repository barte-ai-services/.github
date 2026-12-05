# Conjunto mínimo do Claude Code

Todo repositório da org traz a agência do Ahrena e o Forge da Barte para o Claude Code (`barte-ai-services/.github#86`,
plano `#87`). A fonte única do conjunto mínimo é `agents/claude-settings.json`, neste repositório, e o workflow
reutilizável `claude-settings-check.yml` recusa o PR de quem não o traz.

## O conjunto mínimo

O arquivo tem o formato de um trecho de `settings.json` do Claude Code, para copiar como está: `extraKnownMarketplaces`
e `enabledPlugins`.

| Marketplace | Repositório | Ref |
|---|---|---|
| `ahrena` | `ahrenatechnology/ahrena-framework` | `main` |
| `barte` | `barte-ai-services/barte-forge` | `main` |

Plugins ligados em todo repositório:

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

O mínimo é o piso. Cada repositório liga, além dele, o que o seu trabalho pede, no mesmo `enabledPlugins`:

- **A linguagem:** `ahrena-engineering-typescript@ahrena`, `ahrena-engineering-python@ahrena`, `ahrena-engineering-go@ahrena` ou `ahrena-engineering-rust@ahrena`.
- **A frente:** `ahrena-engineering-frontend@ahrena`, `ahrena-engineering-backend@ahrena` ou `ahrena-engineering-data@ahrena`.
- **A área:** os plugins `barte-*@barte` da área do repositório.

Outras chaves do arquivo (`permissions`, `$schema`, `hooks`) são do repositório e o check não olha para elas.

## Como o check decide

O script `.github/scripts/claude_settings_check.py`, só da biblioteca padrão, lê o `.claude/settings.json` do repositório
e a fonte, e escreve uma linha `::error` por problema:

- o arquivo não existe, ou não é JSON;
- falta o marketplace `ahrena` ou o `barte`;
- um marketplace aponta para outro repositório ou outra ref;
- falta um plugin do mínimo, ou ele está `false`.

Plugin a mais e chave a mais passam. O teste é `.github/scripts/claude_settings_check_test.py`, com os casos em
`.github/scripts/claude-settings-cases/`, e roda no `scripts-test.yml`.

## Ativação no repositório chamador

1. Copie `agents/claude-settings.json` para `.claude/settings.json` e acrescente o que o repositório pede.
2. Chame o check no `ci.yml`:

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

## Entradas

| Entrada | Padrão | O que é |
|---|---|---|
| `settings` | `.claude/settings.json` | O arquivo de settings do repositório chamador. |
| `ref` | `main` | A ref de `barte-ai-services/.github` de onde vêm o script e a fonte. Só este repositório a troca, para testar uma mudança no próprio PR. |

## Perguntas frequentes

**O check lê a fonte de qual versão?** Da `main` deste repositório, por um segundo checkout. Subir o mínimo vale para todos os repositórios no PR seguinte, sem mover pin.

**Posso ligar um plugin que o mínimo não lista?** Pode. O mínimo é o piso, e plugin a mais passa.

**Posso desligar um plugin do mínimo?** Não. Um plugin do mínimo em `false` ou ausente reprova o PR.
