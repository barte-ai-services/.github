# Bump do pin da ontologia

Um workflow reutilizável que abre sozinho o PR que sobe o pin do `platform-ontology` no componente (`barte-ai-services/.github#89`, plano `#91`). Toda minor nova da ontologia deixa vermelha a `main` do componente que ficou duas versões atrás (`max_lag: 1`). Aqui o bump deixa de ser trabalho manual. O contrato `.ontology/` é o de [ontology-conformance](ontology-conformance.md).

## O que ele faz

1. Lê a maior tag semver da imagem `ghcr.io/barte-ai-services/platform-ontology` e o digest dela (o `Docker-Content-Digest` do manifesto da tag, o índice multi-arch quando houver).
2. Compara com a imagem do `.ontology/version.yml`. Se o pin já está na última versão publicada, o job termina verde, sem branch e sem PR.
3. Se o pin está atrás, troca a referência antiga inteira (`platform-ontology:<v>@sha256:<d>`) pela nova e depois o digest antigo que sobrar pelo novo, em todo arquivo rastreado pelo git, menos o `index.json` do contrato e os globs de `exclude`. Arquivo binário é ignorado.
4. Copia `/ontology` da imagem nova e gera o `index.json` de novo com `ontology_conformance.py index`, igual ao que o check de conformidade espera.
5. Faz o commit na branch fixa `ci/ontology-pin-bump`, com push forçado, e abre o PR contra a branch padrão. Se já há um PR de bump aberto, atualiza título e corpo dele. Há um único PR de bump por repositório.

O título é `ci: bump platform-ontology to <versão>`. O corpo diz a versão e o digest antigos e novos, os arquivos alterados e `Refs barte-ai-services/.github#89`.

## A identidade

O commit e o PR saem do app `argos-by-ahrena`, que já está instalado em toda a org com `contents: write` e `pull-requests: write`. O id vem da variable de org `ARGOS_APP_ID`, e o caller passa a chave em `secrets.ARGOS_APP_PRIVATE_KEY`. O motivo é que o PR aberto com o `GITHUB_TOKEN` não dispara o CI nem o Argos do componente, e o aberto por um app dispara. Nenhum app, permissão, secret ou ruleset da org muda.

O `github.token` do job fica só com `contents: read` e `packages: read`: ele entra no `ghcr.io` por stdin e lê a imagem pelo ambiente. O token do app é gerado só para o repositório do caller e entra em um único passo, o do push e da API do PR, pelo ambiente. Nenhum dos dois vai por argumento.

## A restrição de `.github/workflows/`

O app não tem a permissão `workflows`, então o push dele não pode alterar arquivo de `.github/workflows/`. Se o digest antigo aparece em um arquivo dessa pasta, o bump falha antes de mexer em qualquer coisa e a mensagem diz o arquivo. A saída é fazer o workflow ler a imagem do `version.yml`, ou listar o arquivo em `exclude`.

## Entradas

| Entrada | Obrigatória | Padrão | O que é |
|---|---|---|---|
| `path` | não | `.ontology` | a pasta do contrato, relativa à raiz do chamador, sem `..` |
| `exclude` | não | vazio | globs `fnmatch`, separados por espaço ou quebra de linha, dos arquivos rastreados que não devem ser reescritos |
| `app-private-key` (secret) | sim | | a chave do app `argos-by-ahrena` |

## Ativação no repositório chamador

```yaml
on:
  schedule:
    - cron: "17 * * * *"
  repository_dispatch:
    types: [platform-ontology-released]
  workflow_dispatch:

permissions: {}

jobs:
  bump:
    permissions:
      contents: read
      packages: read
    uses: barte-ai-services/.github/.github/workflows/ontology-pin-bump.yml@<sha> # <data ou tag>
    with:
      path: .ontology   # opcional
      exclude: ""       # opcional
    secrets:
      app-private-key: ${{ secrets.ARGOS_APP_PRIVATE_KEY }}
```

Fixe o `uses:` por SHA, como toda action. A agenda cobre o caso em que o disparo do release se perde, e o `repository_dispatch` traz o bump logo depois do release. Rode na branch padrão.

## Os testes

`.github/scripts/ontology_pin_bump_test.py`, offline, com um registry e um GitHub falsos e repositórios git temporários. Roda no `scripts-test.yml`. Cada teste nomeia o critério `#91/AC-<n>` que cobre.

## Perguntas frequentes

**E se a versão fixada for igual à última, mas o digest mudou?** O bump não age. A comparação é por versão, e uma tag publicada não deve mudar de digest.

**O que acontece se o PR de bump ficar parado e sair uma versão nova?** O workflow força o push na mesma branch e atualiza o mesmo PR para a versão nova.

**Por que o `index.json` fica de fora da troca de texto?** Porque ele é gerado da imagem. O workflow o regenera, e o check de conformidade o compara byte a byte.

**O PR fechado de propósito volta?** Volta. Na próxima rodada o bump abre outro, enquanto o pin estiver atrás. Para parar, suba o pin ou desligue a agenda do caller.

**O que o bump faz quando nada mudou desde a última rodada?** Não faz push: ele compara a árvore nova com a da branch `ci/ontology-pin-bump` e, se for igual, só atualiza o PR. Assim as aprovações e o CI do PR não se perdem a cada hora.

**E se uma pessoa empurrar um commit na branch do bump?** O bump recusa e não sobrescreve. O push usa `--force-with-lease`, e só vale quando a ponta da branch é um commit do app.

**E se eu rodar o workflow à mão em outra branch?** Ele recusa antes do push: o bump parte da ponta da branch padrão.
