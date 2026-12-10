# Conformidade do componente com a ontologia

Um workflow reutilizável que recusa o PR que constrói fora da ontologia (`barte-ai-services/.github#79`, plano `#80`, camada 4 do épico `#76`). Ele vale para quem não usa agente, porque roda no CI de todo componente. O `ontology-check` valida as camadas de projeto das instalações, e este valida o código do componente.

## O contrato `.ontology/`

Todo componente tem a pasta `.ontology/`, na raiz, com três arquivos.

### `version.yml`

Fixa a imagem do `platform-ontology` por digest e a janela de atraso aceita.

```yaml
image: ghcr.io/barte-ai-services/platform-ontology:0.4.0@sha256:<64 hexadecimais>
max_lag_hours: 24   # a janela: horas desde a release mais antiga que o componente ainda não adotou
```

A imagem sem digest é recusada antes do login. Sem `max_lag_hours`, a janela é de 24 horas (`barte-ai-services/.github#139`).

`max_lag`, o atraso em versões minor, está descontinuado: a ontologia publica várias versões por dia, e qualquer número de versões se esgota em horas numa rajada. Um `version.yml` só com `max_lag` continua funcionando como antes, contando versões. Com os dois, vence o de tempo: o `max_lag_hours` decide e o `max_lag` é ignorado. Troque o `max_lag` por `max_lag_hours` quando puder.

### `index.json`

O índice gerado da pasta `/ontology` da imagem fixada. O hook local do plugin `barte-ontology` lê só este arquivo, sem rede. O CI gera o índice de novo a partir da imagem e recusa um arquivo que não bate.

```json
{
  "version": "0.4.0",
  "digest": "sha256:<64 hexadecimais>",
  "objects": ["core.connection", "core.credential", "finance.invoice"],
  "connectors": ["finance.banking-btg"],
  "clades": ["accounting", "commerce", "finance"]
}
```

Os objetos são as chaves de `spec.objects` de cada `ontology/<camada>/*.yaml`, prefixadas pela camada. Os conectores são `ontology/<clade>/connectors/<nome>.yaml`, escritos `<clade>.<nome>`. As clades são as pastas de `ontology/` fora `core`. As listas saem ordenadas, com indent 2 e newline no fim, para o diff ser estável. Para gerar à mão, copie `/ontology` da imagem (`docker create` e `docker cp`) e rode:

```bash
python3 .github/scripts/ontology_conformance.py index --ontology <pasta copiada> --image <imagem do version.yml> --output .ontology/index.json
```

### `surfaces.yml`

Lista as superfícies do componente que derivam da ontologia.

```yaml
apiVersion: barte.ai/v1
kind: OntologySurfaces
surfaces:
  - name: auth-v0
    kind: frozen            # superfície v0, não ganha conceito novo
    paths: [packages/config/src/schema.ts]
    concept: 'type:\s*z\.literal\('   # a linha que introduz um conceito
    instead: schemas/gatekeeper/v1/auth.schema.json
    why: "ADR-0100: tipo de autenticação novo nasce no auth.schema.json v1"
  - name: auth-v1
    kind: derived           # superfície que deriva da ontologia
    paths: ['schemas/gatekeeper/v1/*.schema.json']
    concept: '"const":\s*"'
```

`paths` são globs `fnmatch` relativos à raiz, e `concept` é uma regex Python aplicada linha a linha. Os arquivos usam um subconjunto pequeno de YAML (mapas, listas de mapas, listas em linha, escalares com aspas simples ou duplas e comentários com `#`), lido pelo próprio script, sem dependência.

## As regras

1. **frozen.** Uma linha adicionada que casa com `concept` é recusada. A mensagem diz o `instead` e o `why`.
2. **derived.** Uma linha adicionada que casa com `concept` precisa de uma referência `x-ontology: <camada>.<objeto>` (ou `ontology: <camada>.<objeto>`) em até 5 linhas antes ou depois, no conteúdo novo do arquivo. O valor precisa estar em `objects` ou `connectors` do índice. Sem referência, ou com qualquer objeto que a versão fixada não tem, a linha é recusada e a mensagem diz o que faltou. Uma referência válida na janela não perdoa uma desconhecida ao lado dela, e a mensagem nomeia todas as desconhecidas.
3. **índice.** O `index.json` do componente precisa ser igual ao índice gerado da imagem fixada.
4. **atraso.** A janela de tempo substitui o "N versões atrás". A release mais antiga posterior à versão fixada, na mesma major, não pode ter sido publicada há mais de `max_lag_hours` (24 por padrão). Várias releases dentro da janela, como numa rajada, passam. A versão fixada numa major diferente da última é recusada sempre. A recusa diz a versão fixada, a release mais antiga que falta, há quanto tempo ela saiu e a janela. A data é o `created` da config da imagem da release no `ghcr.io`, lido com o mesmo `github.token` de leitura de pacotes que o job já usa, sem segredo novo. Só um `version.yml` com `max_lag` e sem `max_lag_hours` ainda conta versões minor (descontinuado). Quando o atraso passa sob `max_lag_hours`, o job imprime e grava no resumo a versão fixada, a release mais antiga que falta, o `created` dela lido no `ghcr.io` (ISO, UTC), a idade e a janela; com a versão fixada já na última release, diz isso e não lê data nenhuma (`barte-ai-services/.github#145`). Nunca sai token, cabeçalho nem corpo de resposta.
5. **instalação.** Um repositório sem `.ontology/surfaces.yml` falha com a mensagem de como instalar.

Num pull request, as regras 1 e 2 rodam sobre o `surfaces.yml` do commit base (`--surfaces-from-base`), e não sobre o do head. Assim o PR não afrouxa a superfície congelada na mesma mudança que a quebra. Só quando a base não tem `surfaces.yml` (o PR que instala o contrato) vale o do head. Nesse PR o resumo do job e a saída do comando avisam que é a instalação do contrato. Num push, vale o do head.

As regras 1 e 2 olham só as linhas que o PR adiciona (do merge base até o head, ou `before..after` num push). Linha antiga não é recusada.

## O que o workflow faz

1. Faz o checkout do chamador com o histórico inteiro e o do script deste repositório, no commit que o chamador fixou no `uses:`.
2. Se `.ontology/surfaces.yml` não existe, escreve a mensagem de instalação e falha.
3. Lê a imagem do `version.yml` e recusa a que não termina em `@sha256:<64 hexadecimais minúsculos>`, antes do login.
4. Entra no `ghcr.io` com o `github.token` do job, entregue ao `docker login` por stdin, copia `/ontology` da imagem (removendo o container mesmo se a cópia falhar) e gera o índice.
5. Roda `diff` (regras 1, 2 e 3) e `lag` (regra 4, que lê a data de uma única release, a mais antiga que falta). Um não esconde o outro, e o job falha no fim.
6. Escreve no resumo do job cada recusa, com o arquivo, a linha, a superfície, o `instead` e o `why`.

A imagem fica fixada em `ghcr.io/barte-ai-services/platform-ontology`, e o script recusa qualquer outro repositório, para o `version.yml` de um PR não apontar o token para outra imagem. Um erro do registro mostra o código HTTP (ou a classe da exceção) e nunca o corpo. O token do registro chega ao script pela variável `REGISTRY_TOKEN`, nunca por argumento, e só é enviado ao `ghcr.io`. Um erro do registro não leva o texto dele para o log.

## Ativação no repositório chamador

```yaml
on:
  pull_request:
  push:
    branches: [main]

jobs:
  ontology-conformance:
    permissions:
      contents: read
      packages: read
    uses: barte-ai-services/.github/.github/workflows/ontology-conformance.yml@<sha> # <data ou tag>
    with:
      path: .ontology   # opcional, a pasta do contrato (o padrão)
```

Fixe o `uses:` por SHA, como toda action. A versão da ontologia se troca num lugar só, o `version.yml`. Ao subir a versão, troque a tag e o digest e gere o `index.json` de novo, no mesmo PR.

## Entradas

| Entrada | Obrigatória | Padrão | O que é |
|---|---|---|---|
| `path` | não | `.ontology` | a pasta do contrato, relativa à raiz do chamador, sem `..` |

## Os casos de teste

Os casos moram em `.github/scripts/ontology-conformance-cases/<caso>/` e servem de fixture para este CI e para o hook do plugin `barte-ontology` do `barte-forge`. Cada um tem `surfaces.yml`, `index.json`, as árvores `before/` e `after/` (só os arquivos tocados) e o `expected.json`, com `{"verdict": "deny" | "allow", "contains": [...]}`. O CI monta o diff de `before/` para `after/`. O teste roda toda pasta que encontra.

| Caso | Veredito |
|---|---|
| `frozen-oauth-v0` | deny, a mensagem contém `auth.schema.json` |
| `frozen-unrelated-line` | allow |
| `derived-no-ref` | deny, falta a referência |
| `derived-unknown-object` | deny, o objeto não está no índice |
| `derived-good-ref` | allow |
| `outside-surfaces` | allow |

Para rodar um caso à mão:

```bash
python3 .github/scripts/ontology_conformance.py diff --case .github/scripts/ontology-conformance-cases/frozen-oauth-v0
```

O teste do script e do contrato do workflow é `.github/scripts/ontology_conformance_test.py`, offline, e roda no `scripts-test.yml`.

## Perguntas frequentes

**Por que a linha antiga não é recusada?** Porque o check cobra o que o PR constrói. Migrar o que já existe é trabalho de uma issue própria.

**E se o conceito novo ainda não existe na ontologia?** Ele nasce primeiro no `barte-ai-services/platform-ontology`. Depois suba a versão no `version.yml` e gere o `index.json` de novo.

**O que acontece se o `index.json` ficar velho?** O job falha com a diferença entre o arquivo e o índice da imagem. Gere o arquivo de novo e commite.
