# Bump do pin da ontologia

Um workflow reutilizável que abre sozinho o PR que sobe o pin do `platform-ontology` no componente (`barte-ai-services/.github#89`, plano `#91`; o script opcional do chamador veio na `#125`, plano `#126`). Toda minor nova da ontologia deixa vermelha a `main` do componente que ficou duas versões atrás (`max_lag: 1`). Aqui o bump deixa de ser trabalho manual. O contrato `.ontology/` é o de [ontology-conformance](ontology-conformance.md).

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

## O script do chamador (`post-rewrite-script`)

Há componente que guarda, além do pin, algo derivado da imagem nova, como o hash da wheel da ontologia que o build confere. A entrada opcional `post-rewrite-script` é o ponto de encaixe: o caminho de um script do próprio chamador, que roda depois da troca do pin e da geração do `index.json`, e antes de o token do app existir. O que o script muda em arquivo rastreado entra no mesmo commit e no mesmo PR de bump. Sem a entrada, nenhum passo novo roda e o commit tem os mesmos arquivos de antes.

**A regra de invocação.** O script é executado direto, então quem escolhe o interpretador é o `shebang` dele, e o arquivo precisa ser executável no git. O workflow recusa, antes de rodar qualquer coisa do chamador, o caminho que:

- é absoluto ou tem um segmento `..`;
- não é um arquivo rastreado pelo git (não existe, ainda não foi adicionado, ou é uma pasta);
- é um symlink ou um submódulo;
- é um arquivo comum sem o bit de execução (modo `100755` no índice do git). Para corrigir: `chmod +x <script> && git add --chmod=+x <script>`.

A conferência acontece duas vezes: logo no começo do job, para falhar rápido antes de falar com o registro, e de novo na hora de rodar o script, depois da troca do pin. O caminho vai ao passo pelo ambiente, nunca interpolado no `run:`.

**O que o script recebe.** Roda na raiz do checkout do chamador, com estas variáveis de ambiente:

| Variável | Valor |
|---|---|
| `ONTOLOGY_VERSION` | a versão nova, por exemplo `0.64.0` |
| `ONTOLOGY_IMAGE` | a referência inteira da imagem nova, `ghcr.io/barte-ai-services/platform-ontology:<versão>@sha256:<digest>` |
| `ONTOLOGY_WHEELS_DIR` | a pasta com o `/wheels` da imagem nova, copiado para o runner (a wheel da ontologia e o `requirements.txt` com os hashes) |

O `/wheels` só é copiado quando a entrada está preenchida. O script não recebe token nenhum: nem o `github.token`, nem o do registro, nem o do app (que só é gerado no passo seguinte), e o `docker logout ghcr.io` já rodou. O workflow não ganha permissão nem secret por causa dele.

**O que entra no PR.**

- Só o que o script **muda em arquivo rastreado** entra no commit: o `open-pr` faz `git add -u`, então alteração e remoção de arquivo rastreado entram, e o PR lista cada um em "Arquivos alterados".
- Arquivo **novo** que o script cria e **não** adiciona ao índice (`git add`) **não** entra (continua sem rastreio). Para um arquivo novo entrar, o script o adiciona com `git add`, ou ele já existe no repositório, mesmo que vazio.
- O script **não deve commitar nem trocar de branch**: o `open-pr` exige o `HEAD` na ponta da branch padrão, e recusa o bump quando ele não está lá.
- Alterar arquivo de `.github/workflows/` faz o job falhar, nomeando o arquivo, pela mesma razão da seção acima: o app não tem a permissão `workflows` e o push dele seria rejeitado.
- Saída diferente de zero falha o job e nenhum PR é aberto.

**O modelo de confiança.** O script é código do chamador, na branch padrão, já confiável para o repositório. Ainda assim ele roda no mesmo job que mais tarde guarda o token do app, então o workflow fecha os caminhos baratos de um script (ou uma dependência que ele instale) mudar o que os passos seguintes executam:

- o passo falha se o script escrever em `GITHUB_ENV` ou `GITHUB_PATH` (os arquivos são esvaziados), pois eles alterariam os passos seguintes, o do token do app entre eles;
- o passo falha se, depois do script, mudou algo dos scripts deste workflow (`.ontology-pin-bump/`), do `.git/config`, dos `.git/hooks` ou do `.git/info` do checkout, ou da configuração do git do usuário do runner. A conferência fica no próprio YAML do workflow, fora do alcance do script;
- o `open-pr` roda o git sem hooks (`core.hooksPath=/dev/null`) e o python sem o site do usuário nem as variáveis `PYTHON*` (`-E -s`).

O que isso **não** contém: um script que deixa um processo em segundo plano, ou que altera o runner de um jeito que a lista acima não nomeia, não fica contido. A segurança disso é a do código do chamador: trate o script com o mesmo rigor de revisão dos workflows do repositório. Separar o script em outro job seria a contenção forte, e não foi pedido aqui.

## Entradas

| Entrada | Obrigatória | Padrão | O que é |
|---|---|---|---|
| `path` | não | `.ontology` | a pasta do contrato, relativa à raiz do chamador, sem `..` |
| `exclude` | não | vazio | globs `fnmatch`, separados por espaço ou quebra de linha, dos arquivos rastreados que não devem ser reescritos |
| `post-rewrite-script` | não | vazio | o caminho, relativo à raiz do chamador, de um script rastreado e executável do chamador, que roda depois do bump e antes do token do app (veja a seção acima) |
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
      post-rewrite-script: tools/ontology-pin-post-rewrite.sh   # opcional, rastreado e com `chmod +x`
    secrets:
      app-private-key: ${{ secrets.ARGOS_APP_PRIVATE_KEY }}
```

O script do exemplo é código do chamador, por exemplo:

```sh
#!/usr/bin/env bash
set -euo pipefail
# ONTOLOGY_VERSION, ONTOLOGY_IMAGE e ONTOLOGY_WHEELS_DIR vêm do workflow; o cwd é a raiz do checkout.
# O arquivo gravado já é rastreado no repositório: só a mudança em arquivo rastreado entra no PR.
sha256sum "$ONTOLOGY_WHEELS_DIR"/platform_ontology-"$ONTOLOGY_VERSION"-*.whl | cut -d' ' -f1 > build/ontology-wheel.sha256
```

Fixe o `uses:` por SHA, como toda action. A agenda cobre o caso em que o disparo do release se perde, e o `repository_dispatch` traz o bump logo depois do release. Rode na branch padrão.

## Os testes

`.github/scripts/ontology_pin_bump_test.py`, offline, com um registry e um GitHub falsos e repositórios git temporários. Roda no `scripts-test.yml`. Cada teste nomeia o critério que cobre: `#91/AC-<n>` para o bump e `#126/AC-<n>` para o script do chamador. Os testes do passo do script executam o `run:` dele de verdade, com scripts temporários, e por isso precisam de um diretório temporário que deixe executar arquivos (`TMPDIR`, quando o `/tmp` é `noexec`).

## Perguntas frequentes

**E se a versão fixada for igual à última, mas o digest mudou?** O bump não age. A comparação é por versão, e uma tag publicada não deve mudar de digest.

**O que acontece se o PR de bump ficar parado e sair uma versão nova?** O workflow força o push na mesma branch e atualiza o mesmo PR para a versão nova.

**Por que o `index.json` fica de fora da troca de texto?** Porque ele é gerado da imagem. O workflow o regenera, e o check de conformidade o compara byte a byte.

**O PR fechado de propósito volta?** Volta. Na próxima rodada o bump abre outro, enquanto o pin estiver atrás. Para parar, suba o pin ou desligue a agenda do caller.

**O que o bump faz quando nada mudou desde a última rodada?** Não faz push: ele compara a árvore nova com a da branch `ci/ontology-pin-bump` e, se for igual, só atualiza o PR. Assim as aprovações e o CI do PR não se perdem a cada hora.

**E se uma pessoa empurrar um commit na branch do bump?** O bump recusa e não sobrescreve. O push usa `--force-with-lease`, e só vale quando a ponta da branch é um commit do app.

**E se eu rodar o workflow à mão em outra branch?** Ele recusa antes do push: o bump parte da ponta da branch padrão.
