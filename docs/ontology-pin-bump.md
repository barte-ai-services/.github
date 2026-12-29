# Bump do pin da ontologia

Um workflow reutilizável que abre sozinho o PR que sobe o pin do `platform-ontology` no componente (`barte-ai-services/.github#89`, plano `#91`; o script opcional do chamador veio na `#125`, plano `#126`; a wheel, o lock e a versão sem digest vieram na `#128`, plano `#129`; o merge pelo herald e o alerta de vermelho vieram na `#130`). Toda minor nova da ontologia deixa vermelha a `main` do componente que ficou duas versões atrás (`max_lag: 1`). Aqui o bump deixa de ser trabalho manual. O contrato `.ontology/` é o de [ontology-conformance](ontology-conformance.md).

## O que ele faz

1. Lê a maior tag semver da imagem `ghcr.io/barte-ai-services/platform-ontology` e o digest dela (o `Docker-Content-Digest` do manifesto da tag, o índice multi-arch quando houver).
2. Compara com a imagem do `.ontology/version.yml`. Se o pin já está na última versão publicada, o job termina verde, sem branch e sem PR.
3. Se o pin está atrás, troca a referência antiga inteira (`platform-ontology:<v>@sha256:<d>`) pela nova e depois o digest antigo que sobrar pelo novo, em todo arquivo rastreado pelo git, menos o `index.json` do contrato e os globs de `exclude`. Arquivo binário é ignorado. Na mesma passada, a **versão antiga sem digest** vira a nova, onde um nome da ontologia a carrega (veja a seção da wheel abaixo).
4. Copia `/ontology` e `/wheels` da imagem nova e gera o `index.json` de novo com `ontology_conformance.py index`, igual ao que o check de conformidade espera.
5. Troca a wheel que o chamador carrega e regenera o `uv.lock` que aponta para ela, quando houver (seção da wheel abaixo). Sem wheel e sem lock, este passo não muda nada.
6. Publica o commit na branch fixa `ci/ontology-pin-bump` pela API do GitHub, com o token do app, e abre o PR contra a branch padrão. Se já há um PR de bump aberto, atualiza título e corpo dele. Há um único PR de bump por repositório.

São **dois jobs**, para que o código do chamador e a chave do app nunca dividam um runner (`#126`):

| Job | O que faz | O que tem |
|---|---|---|
| `rewrite` | os passos 1 a 5, mais o script do chamador, se houver. Termina escrevendo as mudanças dos arquivos rastreados como um patch (`make-patch`) e enviando-o como artefato, que vive um dia | `contents: read` e `packages: read`. Nenhum secret, nenhum passo do app |
| `open-pr` | roda só quando o `rewrite` achou um bump. Faz um checkout novo do mesmo commit, baixa o artefato, valida o patch e o aplica (`apply-patch`), e só então gera o token do app e faz o passo 6 | `contents: read`. É o único job que referencia a chave do app, e nunca roda código do chamador |

O resultado para um chamador sem script é o de antes: a mesma branch, os mesmos arquivos no commit, o mesmo título e o mesmo corpo. O que muda é o nome dos jobs na tela do Actions (`rewrite` e `open-pr`, no lugar de `ontology-pin-bump`), e que, com o pin já na última versão, o `open-pr` aparece como pulado.

O título é `ci: bump platform-ontology to <versão>`. O corpo diz a versão e o digest antigos e novos, os arquivos alterados e `Refs barte-ai-services/.github#89`.

## A identidade

O commit e o PR saem do app `argos-by-ahrena`, que já está instalado em toda a org com `contents: write` e `pull-requests: write`. O id vem da variable de org `ARGOS_APP_ID`, e o caller passa a chave em `secrets.ARGOS_APP_PRIVATE_KEY`. O motivo é que o PR aberto com o `GITHUB_TOKEN` não dispara o CI nem o Argos do componente, e o aberto por um app dispara. Nenhum app, permissão, secret ou ruleset da org muda.

O `github.token` do job `rewrite` fica só com `contents: read` e `packages: read`: ele entra no `ghcr.io` por stdin e lê a imagem pelo ambiente. O do `open-pr` fica só com `contents: read`. O token do app é gerado só para o repositório do caller, no `open-pr`, e entra em um único passo, o da publicação do commit e da API do PR, pelo ambiente. Nenhum dos dois vai por argumento.

O commit nasce pela API (blobs, árvore, commit e ref), e não por `git commit` e `git push`, para que o GitHub o assine: ele sai `Verified`, com o autor `argos-by-ahrena[bot]`, e o check de consumidor que exige commit assinado (o do backstage) o aceita. O pedido não leva autor, committer nem assinatura, porque o GitHub só assina o commit do app quando ele mesmo preenche a identidade. Se a resposta não vier com `verification.verified: true`, o bump falha e a branch não se move: nunca publica commit sem assinatura.

## A restrição de `.github/workflows/`

O app não tem a permissão `workflows`, então a publicação dele não pode alterar arquivo de `.github/workflows/`. Se o digest antigo aparece em um arquivo dessa pasta, o bump falha antes de mexer em qualquer coisa e a mensagem diz o arquivo. A saída é fazer o workflow ler a imagem do `version.yml`, ou listar o arquivo em `exclude`.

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
- Alterar arquivo de `.github/workflows/` faz o job falhar, nomeando o arquivo (no `rewrite` e de novo no `open-pr`), pela mesma razão da seção acima: o app não tem a permissão `workflows` e a publicação dele seria rejeitada.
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

## O merge do PR de bump é o do herald (`#130`)

O workflow **não liga o auto-merge** do PR que abre, e isso é de propósito. O `argos-auto-merge.yml` desta org (o app herald-barte, a cada 5 minutos) já liga o auto-merge em todo PR aberto que não é draft, não é de fork, não leva `argos:hold`, tem a branch padrão como base e foi liberado pelo Argos de CI no head atual, num repositório com `allow_auto_merge` ligado; e **desliga** o auto-merge de todo PR que não foi liberado (#56, #116), menos o que uma pessoa ligou quando só falta o run do Argos terminar depois do approve, e os que só têm commits do Dependabot que nenhuma revisão recusou. Um auto-merge ligado pelo `open-pr` seria desligado em até 5 minutos e ainda pularia a regra do approve. O PR de bump entra por esse caminho, como qualquer PR:

1. O PR é aberto pelo `argos-by-ahrena[bot]`, na branch `ci/ontology-pin-bump` do próprio repositório (não é de fork), e dispara o CI e o Argos do componente.
2. O Argos de CI publica o comentário `<!-- ahrena-review -->`, do `argos-by-ahrena[bot]`, com o veredito, `**0** bloqueantes` e `<sub>commit <sha> · ...`. O `argos_merge_gate.py` libera o veredito `approve` com 0 bloqueantes sobre o head atual quando nenhuma sessão de revisão pediu mudança nesse head e o run do Argos terminou bem. Se o Decisor não respondeu `auto_merge`, ou a resposta não pode ser lida, a segunda revisão automática do Argos também tem de aprovar o mesmo head (`#173`). Só num componente que ainda fixa uma versão do `argos.yml` sem essa revisão o herald põe o label `argos:second-review` e segue pelo approve do Argos, desde que a decisão possa ser lida. A regra não olha o autor nem a branch, só o comentário do app sobre o head. Quando o CI do PR está vermelho o Argos não aprova (o PR do Tessera, `tessera#600`, ficou em `request_changes` com 7 bloqueantes), então o herald espera.
3. O herald liga o auto-merge com `--match-head-commit`, e o ruleset do repositório faz o resto: o PR entra quando os checks que ele exige passam.

A seleção está provada por casos reais, em `.github/scripts/argos-verdict-cases/bump-pr-*.json` (os comentários do `guild#393`, aprovado, e do `tessera#600`, `request_changes`), rodados por `argos_merge_gate_test.py` e por `ontology_bump_alert_test.py` (`#130/AC-1`). Um comentário do alerta (marcador `<!-- ontology-bump-alert ... -->`, do mesmo app) e a label `ontology-bump:red` não tiram o approve, e o comentário do alerta sozinho não é um approve. Um commit novo depois do approve o invalida, como em qualquer PR: o bump que o workflow atualiza ao mover a branch espera o Argos de novo.

Se um repositório optar pelo gate de landing da `#131`, o PR de bump segue o gate dele: o herald não decide por cima de um gate que o repositório escolheu.

### Quem não tem `allow_auto_merge`

O herald só passa por repositório com `allow_auto_merge` ligado. Num que não tem, o PR de bump verde e aprovado fica parado até alguém clicar (foi o que parou o `brain#278` e o `barte-ai-platform#893`). `ontology_auto_merge_report.py` lista esses repositórios e **só lista**: não muda nenhuma setting.

```sh
GH_TOKEN="$(gh auth token)" python3 .github/scripts/ontology_auto_merge_report.py --org barte-ai-services
# off	barte-ai-services/barte-ai-platform
# off	barte-ai-services/brain
# 2 of N callers do not allow auto-merge: the herald does not merge their bump pull request
```

Os chamadores vêm da busca de código pela linha `uses:` do reusable (`--repo owner/nome`, repetido, dispensa a busca). Um repositório que o token não lê sai como `unknown`, nunca como `on`. Hoje saem `brain` e `barte-ai-platform`. O `barte-ai-platform` (o template) tem a setting desligada de propósito pela tabela `platform-repos.json` do infra, e ligá-la é uma decisão à parte; no `brain` basta ligar *Allow auto-merge* nas settings do repositório.

## O alerta de vermelho (`#130`, ADR-0060)

O bump vermelho não fica aberto em silêncio, e nenhum agente o corrige: o alerta vai para uma pessoa, e cada vermelho é contado, para que a decisão de automatizar a correção seja tomada depois, sobre dados.

**Os dois reusables.** `ontology-bump-alert.yml` roda em cada componente e `ontology-bump-issue.yml` roda na `platform-ontology`:

| Quando | O que acontece | Onde |
|---|---|---|
| um check **obrigatório** do PR de bump falha (os `required_status_checks` dos rulesets da branch base; sem rulesets legíveis, todo check conta) | o PR ganha a label `ontology-bump:red` e **um** comentário com o link de cada check que falhou (o mesmo comentário é atualizado, nunca repetido), e a `platform-ontology` é avisada por `repository_dispatch` | `ontology-bump-alert.yml`, no componente |
| o dispatch chega | **uma** issue por componente diz o componente, a versão e o link; um segundo vermelho do componente atualiza a mesma issue e soma um ao contador; o vermelho depois de um verde reabre a mesma issue | `ontology-bump-issue.yml`, na `platform-ontology` |
| os checks obrigatórios passam depois de um vermelho, ou o bump é mergeado | a label sai, o comentário passa a "Resolvido" e a issue do componente fecha | os dois |

**O mecanismo: um job do reusable, rodado pela agenda do chamador.** Um reusable não declara gatilho, então `workflow_run` e `check_suite` seriam um segundo workflow em cada componente, e os checks de um repositório vêm de vários workflows (o `ci`, o Argos, o `ontology-conformance`, cada um com o seu nome) e do ruleset. Um job que lê os checks obrigatórios do ruleset é um lugar só que sabe qual vermelho importa; também não depende do nome de nenhum workflow do chamador. O preço é a agenda: o aviso chega, no máximo, um período depois do check vermelho. O chamador roda o alerta **a cada 10 minutos** (`*/10 * * * *`), e o bump continua de hora em hora: com o job levando menos de um minuto, o aviso chega em até cerca de 11 minutos, dentro dos 15 do `#130/AC-2`. O `schedule` do GitHub pode atrasar em hora de pico; é a margem de 4 minutos que cobre isso, e não uma garantia.

**A contagem.** Cada vermelho é contado de duas formas que se leem depois:

- a linha `Vermelhos contados: N` no corpo da issue do componente, e o marcador `<!-- ontology-bump-issue {"component":"brain","count":N,"last":"<sha>"} -->` que a sustenta; o contador **não zera** quando a issue fecha, então o total de vermelhos de um componente se lê a qualquer hora;
- **um comentário por vermelho** na issue, com a versão, o head e o link do check.

Um vermelho é um **head** vermelho: o mesmo head visto em várias rodadas conta uma vez (o comentário do PR guarda o head já avisado e o `last` do marcador guarda o último head contado); um push novo que fica vermelho conta de novo; um vermelho depois de um verde, também. O dispatch vai **antes** do comentário do PR: um dispatch que falha não deixa a confirmação, a próxima rodada o envia de novo, e a issue conta o head uma vez só.

**Por que o aviso passa por um `repository_dispatch`.** O app `argos-by-ahrena` tem `contents: write`, `pull-requests: write` e `metadata: read`, e **não tem `issues`**: ele comenta e põe label no PR do componente, mas não abre issue na `platform-ontology`. O `repository_dispatch` pede só `contents: write`, que o app já tem, então o job minta um segundo token do app, só para a `platform-ontology`, e só quando o plano pede um dispatch; a issue é aberta lá, com o `github.token` do workflow da própria `platform-ontology` (`issues: write`). Nenhum app, permissão ou ruleset da org muda. Se um dia o app ganhar `issues: write`, o `ontology-bump-issue.yml` pode ser apagado e o alerta abre a issue direto.

**Os tokens (`#130/AC-4`).** Cada um entra só no passo que o usa, pelo ambiente, nunca por argumento, URL ou comentário, e nenhum `run:` interpola `${{ }}`:

| Token | Passo | Permissão |
|---|---|---|
| `github.token` | ler o PR e os checks (`plan`) | `checks: read`, `statuses: read`, `contents: read` |
| app, só este repositório | `plan` (lê o PR e os comentários) e `mark` (label e comentário) | `pull-requests: write` |
| app, só a `platform-ontology` | `dispatch`, só quando há dispatch | `contents: write` (o que o `repository_dispatch` pede) |

O nome de um check e o link vêm de quem escreveu o workflow: o nome é limpo de código, link, HTML, tabela, menção e quebra de linha, e só um link do `github.com` é mantido. O payload do dispatch é dado: o `ontology-bump-issue.yml` confere cada campo (componente, versão, head, links) por padrão antes de escrever, e só abre issue na `platform-ontology`. Um erro da API mostra o método, o caminho e o status, e nada mais.

## O que o chamador precisa ligar

1. **`allow_auto_merge` ligado no repositório** (*Settings > General > Allow auto-merge*), senão o herald não toca no PR de bump. Confira com `ontology_auto_merge_report.py` (seção acima).
2. **Checks obrigatórios no ruleset da branch padrão**, os do CI do componente e o `ontology-conformance`: é o que o auto-merge espera e o que o alerta chama de "obrigatório". Sem ruleset legível (só proteção clássica), todo check do PR conta como obrigatório no alerta.
3. **O workflow do alerta**, num arquivo à parte, `.github/workflows/ontology-bump-alert.yml`, a cada 10 minutos:

```yaml
name: ontology-bump-alert
on:
  schedule:
    - cron: "*/10 * * * *"
  workflow_dispatch:
permissions: {}
concurrency:
  group: ontology-bump-alert
  cancel-in-progress: false
jobs:
  alert:
    permissions:
      contents: read
      checks: read
      statuses: read
    uses: barte-ai-services/.github/.github/workflows/ontology-bump-alert.yml@<sha> # <data ou tag>
    secrets:
      app-private-key: ${{ secrets.ARGOS_APP_PRIVATE_KEY }}
```

   O `checks: read` e o `statuses: read` são os dois únicos acréscimos de permissão do `github.token`, e só neste job. O `ontology-pin-bump.yml` do chamador **não muda**: continua de hora em hora, no `repository_dispatch` da release e no `workflow_dispatch`. Quem já chama o reusable do bump não precisa mexer nele para o alerta existir.
4. **Na `platform-ontology`**, um workflow que recebe o dispatch (uma vez, não por componente):

```yaml
name: ontology-bump-issue
on:
  repository_dispatch:
    types: [ontology-bump-red, ontology-bump-green]
permissions: {}
jobs:
  issue:
    permissions:
      contents: read
      issues: write
    uses: barte-ai-services/.github/.github/workflows/ontology-bump-issue.yml@<sha> # <data ou tag>
```

Sem o item 4 o PR recebe a label e o comentário, mas a issue não é aberta.

## Os testes

`.github/scripts/ontology_pin_bump_test.py`, offline, com um registry e um GitHub falsos e repositórios git temporários. Roda no `scripts-test.yml`. O merge e o alerta da `#130` têm os seus: `ontology_bump_alert_test.py` (a decisão, o plano, o label e o comentário, o dispatch, o contrato do `ontology-bump-alert.yml` e a seleção do herald sobre comentários reais), `ontology_bump_issue_test.py` (a issue por componente, o contador e o contrato do `ontology-bump-issue.yml`) e `ontology_auto_merge_report_test.py` e `ontology_bump_forge_test.py` (o cliente REST), com um GitHub falso e nenhuma chamada de rede. Cada teste nomeia o critério que cobre: `#91/AC-<n>` para o bump, `#126/AC-<n>` para o script do chamador e `#129/AC-<n>` para a wheel, o lock e a versão sem digest. Os testes do `make-patch`, do `apply-patch` e das recusas do patch usam repositórios git temporários e um clone novo, como o do segundo job. Os testes do passo do script e do passo de validação (a branch padrão) executam o `run:` deles de verdade, com scripts temporários, e por isso precisam de um diretório temporário que deixe executar arquivos (`TMPDIR`, quando o `/tmp` é `noexec`). Os testes do lock rodam o `uv` de verdade, offline (`UV_OFFLINE=1`), contra uma wheel mínima montada no teste; o `scripts-test.yml` instala o mesmo `uv` e liga `ONTOLOGY_PIN_BUMP_REQUIRE_UV=1`, para a falta do `uv` falhar o teste em vez de pulá-lo. Sem essa variável, e sem `uv` no `PATH`, eles são pulados.

## Perguntas frequentes

**E se a versão fixada for igual à última, mas o digest mudou?** O bump não age. A comparação é por versão, e uma tag publicada não deve mudar de digest.

**O que acontece se o PR de bump ficar parado e sair uma versão nova?** O workflow move a mesma branch para um commit novo, sobre a base, e atualiza o mesmo PR para a versão nova.

**Por que o `index.json` fica de fora da troca de texto?** Porque ele é gerado da imagem. O workflow o regenera, e o check de conformidade o compara byte a byte.

**O PR fechado de propósito volta?** Volta. Na próxima rodada o bump abre outro, enquanto o pin estiver atrás. Para parar, suba o pin ou desligue a agenda do caller.

**O que o bump faz quando nada mudou desde a última rodada?** Não publica nada: ele compara a árvore nova com a da branch `ci/ontology-pin-bump` e, se for igual, só atualiza o PR. Assim as aprovações e o CI do PR não se perdem a cada hora.

**E se uma pessoa empurrar um commit na branch do bump?** O bump recusa e não sobrescreve. A branch só é movida quando a ponta é um commit do app, e a ponta lida é a única que ele sobrescreve: ele a lê de novo logo antes de mover a ref e recusa se mudou. Resta uma janela de milissegundos entre essa leitura e a atualização, porque a API REST não tem compare-and-swap.

**E se eu rodar o workflow à mão em outra branch?** Ele recusa antes de publicar: o bump parte da ponta da branch padrão.
