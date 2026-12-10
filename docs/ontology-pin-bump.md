# Bump do pin da ontologia

Um workflow reutilizável que abre sozinho o PR que sobe o pin do `platform-ontology` no componente (`barte-ai-services/.github#89`, plano `#91`; o script opcional do chamador veio na `#125`, plano `#126`; a wheel, o lock e a versão sem digest vieram na `#128`, plano `#129`). Toda minor nova da ontologia deixa vermelha a `main` do componente que ficou duas versões atrás (`max_lag: 1`). Aqui o bump deixa de ser trabalho manual. O contrato `.ontology/` é o de [ontology-conformance](ontology-conformance.md).

## O que ele faz

1. Lê a maior tag semver da imagem `ghcr.io/barte-ai-services/platform-ontology` e o digest dela (o `Docker-Content-Digest` do manifesto da tag, o índice multi-arch quando houver).
2. Compara com a imagem do `.ontology/version.yml`. Se o pin já está na última versão publicada, o job termina verde, sem branch e sem PR.
3. Se o pin está atrás, troca a referência antiga inteira (`platform-ontology:<v>@sha256:<d>`) pela nova e depois o digest antigo que sobrar pelo novo, em todo arquivo rastreado pelo git, menos o `index.json` do contrato e os globs de `exclude`. Arquivo binário é ignorado. Na mesma passada, a **versão antiga sem digest** vira a nova, onde um nome da ontologia a carrega (veja a seção da wheel abaixo).
4. Copia `/ontology` e `/wheels` da imagem nova e gera o `index.json` de novo com `ontology_conformance.py index`, igual ao que o check de conformidade espera.
5. Troca a wheel que o chamador carrega e regenera o `uv.lock` que aponta para ela, quando houver (seção da wheel abaixo). Sem wheel e sem lock, este passo não muda nada.
6. Faz o commit na branch fixa `ci/ontology-pin-bump`, com push forçado, e abre o PR contra a branch padrão. Se já há um PR de bump aberto, atualiza título e corpo dele. Há um único PR de bump por repositório.

São **dois jobs**, para que o código do chamador e a chave do app nunca dividam um runner (`#126`):

| Job | O que faz | O que tem |
|---|---|---|
| `rewrite` | os passos 1 a 5, mais o script do chamador, se houver. Termina escrevendo as mudanças dos arquivos rastreados como um patch (`make-patch`) e enviando-o como artefato, que vive um dia | `contents: read` e `packages: read`. Nenhum secret, nenhum passo do app |
| `open-pr` | roda só quando o `rewrite` achou um bump. Faz um checkout novo do mesmo commit, baixa o artefato, valida o patch e o aplica (`apply-patch`), e só então gera o token do app e faz o passo 6 | `contents: read`. É o único job que referencia a chave do app, e nunca roda código do chamador |

O resultado para um chamador sem script é o de antes: a mesma branch, os mesmos arquivos no commit, o mesmo título e o mesmo corpo. O que muda é o nome dos jobs na tela do Actions (`rewrite` e `open-pr`, no lugar de `ontology-pin-bump`), e que, com o pin já na última versão, o `open-pr` aparece como pulado.

O título é `ci: bump platform-ontology to <versão>`. O corpo diz a versão e o digest antigos e novos, os arquivos alterados e `Refs barte-ai-services/.github#89`.

## A identidade

O commit e o PR saem do app `argos-by-ahrena`, que já está instalado em toda a org com `contents: write` e `pull-requests: write`. O id vem da variable de org `ARGOS_APP_ID`, e o caller passa a chave em `secrets.ARGOS_APP_PRIVATE_KEY`. O motivo é que o PR aberto com o `GITHUB_TOKEN` não dispara o CI nem o Argos do componente, e o aberto por um app dispara. Nenhum app, permissão, secret ou ruleset da org muda.

O `github.token` do job `rewrite` fica só com `contents: read` e `packages: read`: ele entra no `ghcr.io` por stdin e lê a imagem pelo ambiente. O do `open-pr` fica só com `contents: read`. O token do app é gerado só para o repositório do caller, no `open-pr`, e entra em um único passo, o do push e da API do PR, pelo ambiente. Nenhum dos dois vai por argumento.

## A restrição de `.github/workflows/`

O app não tem a permissão `workflows`, então o push dele não pode alterar arquivo de `.github/workflows/`. Se o digest antigo aparece em um arquivo dessa pasta, o bump falha antes de mexer em qualquer coisa e a mensagem diz o arquivo. A saída é fazer o workflow ler a imagem do `version.yml`, ou listar o arquivo em `exclude`.

## A wheel, o lock e a versão sem digest (`#129`)

O pin com digest não é o único lugar onde a versão da ontologia aparece. Quem instala a wheel a carrega no nome do arquivo, no lock, num `.pin` com o hash e em Dockerfiles e docs. Sem trocar isso, todo bump chegava vermelho (`guild#393`, `loom#615`, `tessera#600`). O `rewrite` cuida dos três casos, antes do script do chamador, a partir do `/wheels` da imagem nova (copiado para o runner em todo bump).

**A versão em texto (como o Tessera).** Em todo arquivo rastreado fora de `exclude`, a versão antiga vira a nova quando um nome da ontologia a segura: `platform_ontology-<v>` (o nome da wheel e do sdist), `platform-ontology==<v>`, `platform-ontology:<v>`, o `version = "<v>"` logo abaixo do `name = "platform-ontology"` de um `uv.lock`, e o `v<v>` de um clone ou link do repositório `platform-ontology` (`--branch`, `-b`, `@`, `/tree/`, `/releases/tag/`). A busca é ancorada nesses nomes e nunca no número sozinho: `outra-lib==<v>`, `postgres:<v>` e um `git clone --branch v<v>` de **outra versão** de outro repositório não mudam, e `<v>.1`, `<v>rc1` e `<v>1` também não. Arquivo de `.github/workflows/` não recebe essa troca (o app não tem a permissão `workflows`): ele fica como está, sem recusa, e a recusa do digest antigo continua a de sempre.

**A wheel versionada no git (como o Loom).** O passo `swap-wheels` procura no git uma wheel da ontologia da versão antiga (`.wheels/platform_ontology-<v>-py3-none-any.whl`), apaga e põe no lugar, na mesma pasta, a wheel da imagem nova: uma sai, uma entra. O sha256 da wheel antiga, onde um arquivo de texto rastreado o guarda (o `scripts/ontology-wheel.pin`, uma lista de checksums, um `hash = "sha256:..."` de lock), vira o sha256 da nova. O `.pin` é achado pelo que tem dentro, não pelo nome. Se a imagem nova não tem exatamente uma wheel da versão (com as mesmas tags da antiga, quando houver mais de uma), o passo falha antes de mexer em qualquer arquivo.

O `make-patch` inclui a wheel nova pelo nome (`git add -f`, para um `.gitignore` de wheels não a esconder) e só onde uma wheel da ontologia foi apagada, e o patch a carrega como binário (`git diff --binary`). O `open-pr` aceita esse arquivo como o **único** arquivo novo possível, e só se: é um arquivo regular (modo `100644`) com nome de wheel da ontologia, o patch apaga uma wheel da ontologia **rastreada** na mesma pasta, e a pasta não ganha mais wheels do que perde. Qualquer outro arquivo novo (uma wheel sem outra saindo, em outra pasta, a segunda para uma só que saiu, um `.sh`, um executável) continua recusado, com o nome do arquivo no erro.

**O lock do `uv` (como o Guild).** Quando um `uv.lock` rastreado diz `source = { path = ".ontology/wheels/platform_ontology-<v>-py3-none-any.whl" }` para o `platform-ontology`, e a wheel não está no git (o `make ontology` do chamador a copia da imagem), o passo `swap-wheels` coloca a wheel nova onde o lock aponta. Ela fica fora do commit: é arquivo novo e o `open-pr` não o aceitaria. Em seguida o passo `lock-wheels` roda `uv lock --upgrade-package platform-ontology` ao lado de cada lock, com o `uv` na versão fixada que o `ontology-check.yml` usa (`setup-uv` por SHA, instalado só nesse caso). O `uv` reescreve a entrada da ontologia (versão, nome e hash da wheel, dependências da wheel nova) e mantém os outros pins.

A escolha de regenerar com o `uv`, e não de editar a entrada do lock no script, tem um motivo: um lock com o nome da wheel trocado e o hash antigo ainda passa no `uv lock --check`, e só falha depois, no `uv sync --locked`. Uma wheel nova também pode mudar as dependências, e o `uv` é quem sabe resolvê-las. O texto do `uv.lock` já recebeu a versão nova (a troca de texto acima) para o `uv` ler um lock consistente. O `uv lock` lê o `pyproject.toml` do chamador, no job que não tem secret, e o resultado passa pela mesma validação do patch do `open-pr`. Um caminho de wheel no lock que sai do checkout (`..`, absoluto, `.git`) faz o passo falhar.

**Sem wheel e sem lock (como o Gatekeeper)**, nenhum desses passos muda arquivo: o commit é o de antes, o `uv` não é instalado e a imagem pode nem ter wheel dessa versão.

## O script do chamador (`post-rewrite-script`)

Há componente que guarda, além do pin, algo derivado da imagem nova, como o hash da wheel da ontologia que o build confere. A entrada opcional `post-rewrite-script` é o ponto de encaixe: o caminho de um script do próprio chamador, que roda depois da troca do pin e da geração do `index.json`, no job `rewrite`, que não tem secret. O que o script muda em arquivo rastreado entra no mesmo commit e no mesmo PR de bump. Sem a entrada, os passos do script não rodam e o commit tem os mesmos arquivos de antes.

**A regra de invocação.** O script é executado direto, então quem escolhe o interpretador é o `shebang` dele, e o arquivo precisa ser executável no git. O workflow recusa, antes de rodar qualquer coisa do chamador, o caminho que:

- é absoluto ou tem um segmento `..`;
- não é um arquivo rastreado pelo git (não existe, ainda não foi adicionado, ou é uma pasta);
- é um symlink ou um submódulo;
- é um arquivo comum sem o bit de execução (modo `100755` no índice do git). Para corrigir: `chmod +x <script> && git add --chmod=+x <script>`.

Com a entrada preenchida, o workflow também só roda quando a execução está na branch padrão do chamador (`github.ref` igual a `refs/heads/<branch padrão>`): em outra branch, tag ou ref de pull request, e quando a branch padrão não pode ser lida, o job falha antes de olhar o script. É isso que faz do script código da branch padrão. A branch padrão vem da API REST (`gh api repos/<repositório> --jq .default_branch`), com o `github.token` somente leitura do job, e não do payload do evento: o payload de uma execução do `schedule` não traz o repositório. Se a consulta falha ou volta vazia, o passo falha, sem repetir o `github.ref` nem o erro da API no log. O `github.ref` e o token vão ao passo pelo ambiente, nunca interpolados no `run:`, e o token só existe nesse passo de validação, não no que roda o script.

A conferência do caminho acontece duas vezes: logo no começo do job, para falhar rápido antes de falar com o registro, e de novo na hora de rodar o script, depois da troca do pin. O caminho vai ao passo pelo ambiente, nunca interpolado no `run:`.

**O que o script recebe.** Roda na raiz do checkout do chamador, com estas variáveis de ambiente:

| Variável | Valor |
|---|---|
| `ONTOLOGY_VERSION` | a versão nova, por exemplo `0.64.0` |
| `ONTOLOGY_IMAGE` | a referência inteira da imagem nova, `ghcr.io/barte-ai-services/platform-ontology:<versão>@sha256:<digest>` |
| `ONTOLOGY_WHEELS_DIR` | a pasta com o `/wheels` da imagem nova, copiado para o runner (a wheel da ontologia e o `requirements.txt` com os hashes) |

O `/wheels` é copiado em todo bump (a troca da wheel também o usa), e o script o lê depois dela. O ambiente do script não traz token nenhum, e o `docker logout ghcr.io` já rodou. O que o job `rewrite` ainda tem, e o script pode alcançar por estar no mesmo runner, é o `github.token` do chamador, **somente leitura** (`contents: read` e `packages: read`). A chave do app e o token do app não estão nesse job: o secret só é referenciado no `open-pr`. O workflow não ganha permissão nem secret por causa do script.

**O que entra no PR.**

- Só o que o script **muda em arquivo rastreado** entra no commit: o `rewrite` faz `git add -u` e escreve o patch, então alteração e remoção de arquivo rastreado entram, e o PR lista cada um em "Arquivos alterados". Mudança de modo (`chmod`) também entra.
- Arquivo **novo** que o script cria e **não** adiciona ao índice (`git add`) **não** entra (continua sem rastreio). Arquivo novo que ele adiciona com `git add` **é recusado**: o `open-pr` só aceita mudança em arquivo rastreado no commit que ele mesmo baixou, o `index.json` do contrato, ou a wheel que troca a antiga (seção acima), e o erro nomeia o arquivo. Para um arquivo entrar, ele já existe no repositório, mesmo que vazio.
- Symlink e submódulo são recusados, no patch, pela mesma razão.
- O script **não deve commitar nem trocar de branch**: o patch é feito contra o commit do run, o `rewrite` falha quando o `HEAD` saiu dele, e o `open-pr` exige o `HEAD` na ponta da branch padrão e recusa o bump quando ele não está lá.
- Alterar arquivo de `.github/workflows/` faz o job falhar, nomeando o arquivo (no `rewrite` e de novo no `open-pr`), pela mesma razão da seção acima: o app não tem a permissão `workflows` e o push dele seria rejeitado.
- Saída diferente de zero falha o job e nenhum PR é aberto.

**O modelo de confiança.** O script é código do chamador, na branch padrão, já confiável para o repositório. Mesmo assim ele não roda onde está a chave do app: o job `rewrite` não referencia secret nenhum, e a chave só existe no `open-pr`, que nunca roda código do chamador. Num runner hospedado o usuário do passo tem `sudo` sem senha, então qualquer coisa que o script faça (um processo em segundo plano, uma escrita em `GITHUB_ENV`, um `git` trocado no `PATH`) vale só dentro do `rewrite`, com o `github.token` somente leitura que ele tem.

O que sai do `rewrite` é um artefato e uma saída, e o `open-pr` trata os dois como dado:

- a saída `bump` só decide se o `open-pr` roda, e nada dela vai para um `run:`;
- o patch é validado pelo `apply-patch`, com a cópia dos scripts que o próprio `open-pr` baixou (`python3 -E -s`), contra o checkout novo do mesmo commit: todo caminho precisa ser arquivo rastreado nesse commit ou o `index.json` do contrato, nenhum pode estar em `.github/workflows/` e nenhum pode virar symlink ou submódulo. Um patch fora disso, vazio ou que não se aplica falha o job com o token do app ainda não gerado, e o aplicar é tudo ou nada;
- o `open-pr` roda o git sem hooks (`core.hooksPath=/dev/null`) e o python sem o site do usuário nem as variáveis `PYTHON*` (`-E -s`);
- o artefato vive um dia (`retention-days: 1`).

Um script que mexe no `rewrite` (nos scripts do workflow, no runner, no patch) só consegue mudar o patch, e o patch passa pela validação acima. A segurança do que o script escreve dentro dos arquivos rastreados continua sendo a da revisão do PR de bump: trate o script com o mesmo rigor de revisão dos workflows do repositório.

## Entradas

| Entrada | Obrigatória | Padrão | O que é |
|---|---|---|---|
| `path` | não | `.ontology` | a pasta do contrato, relativa à raiz do chamador, sem `..` |
| `exclude` | não | vazio | globs `fnmatch`, separados por espaço ou quebra de linha, dos arquivos rastreados que não devem ser reescritos |
| `post-rewrite-script` | não | vazio | o caminho, relativo à raiz do chamador, de um script rastreado e executável do chamador, que roda depois do bump, no job que não tem secret (veja a seção acima) |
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

`.github/scripts/ontology_pin_bump_test.py`, offline, com um registry e um GitHub falsos e repositórios git temporários. Roda no `scripts-test.yml`. Cada teste nomeia o critério que cobre: `#91/AC-<n>` para o bump, `#126/AC-<n>` para o script do chamador e `#129/AC-<n>` para a wheel, o lock e a versão sem digest. Os testes do `make-patch`, do `apply-patch` e das recusas do patch usam repositórios git temporários e um clone novo, como o do segundo job. Os testes do passo do script e do passo de validação (a branch padrão) executam o `run:` deles de verdade, com scripts temporários, e por isso precisam de um diretório temporário que deixe executar arquivos (`TMPDIR`, quando o `/tmp` é `noexec`). Os testes do lock rodam o `uv` de verdade, offline (`UV_OFFLINE=1`), contra uma wheel mínima montada no teste; o `scripts-test.yml` instala o mesmo `uv` e liga `ONTOLOGY_PIN_BUMP_REQUIRE_UV=1`, para a falta do `uv` falhar o teste em vez de pulá-lo. Sem essa variável, e sem `uv` no `PATH`, eles são pulados.

## Perguntas frequentes

**E se a versão fixada for igual à última, mas o digest mudou?** O bump não age. A comparação é por versão, e uma tag publicada não deve mudar de digest.

**O que acontece se o PR de bump ficar parado e sair uma versão nova?** O workflow força o push na mesma branch e atualiza o mesmo PR para a versão nova.

**Por que o `index.json` fica de fora da troca de texto?** Porque ele é gerado da imagem. O workflow o regenera, e o check de conformidade o compara byte a byte.

**O PR fechado de propósito volta?** Volta. Na próxima rodada o bump abre outro, enquanto o pin estiver atrás. Para parar, suba o pin ou desligue a agenda do caller.

**O que o bump faz quando nada mudou desde a última rodada?** Não faz push: ele compara a árvore nova com a da branch `ci/ontology-pin-bump` e, se for igual, só atualiza o PR. Assim as aprovações e o CI do PR não se perdem a cada hora.

**E se uma pessoa empurrar um commit na branch do bump?** O bump recusa e não sobrescreve. O push usa `--force-with-lease`, e só vale quando a ponta da branch é um commit do app.

**E se eu rodar o workflow à mão em outra branch?** Ele recusa antes do push: o bump parte da ponta da branch padrão.
