# Auditoria de dependências

Uma auditoria só, igual em todos os componentes (`barte-ai-services/.github#66`). Ela lê os lockfiles do repositório
contra o OSV e falha em vulnerabilidade **alta ou crítica** sem exceção registrada. O workflow reutilizável e o
`make check` rodam o mesmo script, então o que fica vermelho no CI fica vermelho na sua máquina.

## O que ela audita

| Lockfile | Como é lido |
|---|---|
| `uv.lock`, `pnpm-lock.yaml`, `package-lock.json`, `Cargo.lock` | direto |
| `go.sum` | o `osv-scanner` não lê `go.sum`: o script audita o `go.mod` ao lado dele. Um `go.sum` sem `go.mod` é erro |

Ficam de fora `node_modules`, `.venv` e `.git`, o checkout do próprio workflow em `<raiz>/.dependency-audit` (só esse, na raiz: um `.dependency-audit` aninhado, como `sub/.dependency-audit/`, é do componente e é auditado), e também um `vendor` com um `go.mod` ao lado e um `target` com um `Cargo.toml` ao lado; um `vendor` ou `target` sem esse arquivo ao lado é auditado. Sem nenhum lockfile, a auditoria passa com um aviso.

A ferramenta é o [osv-scanner](https://github.com/google/osv-scanner) na versão fixada em `dependency-audit.sh`
(`OSV_SCANNER_VERSION`), com o SHA256 do binário de cada plataforma no próprio script. O binário é baixado da release,
conferido a cada uso (inclusive o binário indicado por `--osv-scanner` ou `OSV_SCANNER_BIN`) e guardado em `${XDG_CACHE_HOME:-$HOME/.cache}/barte-dependency-audit/<versão>/`. A varredura envia
a lista de pacotes e versões dos lockfiles para `api.osv.dev`; não usa token. O que sai e o que é filtrado antes da
consulta está decidido em [`architecture/decisions/0001-auditoria-envia-ao-osv-so-pacotes-publicos.md`](architecture/decisions/0001-auditoria-envia-ao-osv-so-pacotes-publicos.md).

## Severidade

Bloqueia quando a nota CVSS é 7.0 ou mais, ou quando a severidade do banco é `HIGH` ou `CRITICAL`. `MODERATE` e `LOW` são
listadas e não falham. Uma vulnerabilidade **sem severidade publicada** também falha ("sem severidade publicada"): a
auditoria falha fechada, e a saída é uma exceção. Isso vale em especial para as entradas `GO-*` do banco de Go, que muitas
vezes não trazem nota.

Uma entrada `GO-*` sem severidade publicada continua falhando fechada: ela bloqueia, e a regra não é afrouxada no código. O repositório Go registra a exceção datada no arquivo de exceções (`.github/dependency-audit-exceptions.txt`, formato `ID | motivo | AAAA-MM-DD`).

## Exceções

Um arquivo versionado no repositório do componente, por padrão `.github/dependency-audit-exceptions.txt`. Uma por linha:

```text
# ID | motivo | data de revisão
GHSA-p6mc-m468-83gw | só roda em ferramenta de desenvolvimento, sem entrada externa | 2027-03-01
CVE-2024-3651 | atualização depende do upstream, acompanhada na issue #123 | 2027-01-15
```

- O ID é o da vulnerabilidade ou qualquer alias dela (CVE, GHSA, PYSEC, GO).
- A data é a da revisão. A exceção vale até o fim desse dia em UTC (a data de hoje é a de UTC, a mesma no CI e no seu laptop); **vencida, ela falha** e o relatório diz qual.
- A data tem teto: no máximo **90 dias a partir de hoje** (UTC). Uma exceção com revisão além disso falha com a mensagem `excecao com revisao alem do limite`, que diz o ID e a data máxima permitida, e não libera o achado dela. Hoje + 90 dias ainda vale; hoje + 91, não. Exceção sem prazo curto é dívida escondida: renove a revisão quando o prazo chegar.
- Linha malformada falha e o relatório diz a linha. Exceção que não casa com nada vira só um aviso.
- Um `osv-scanner.toml` do componente não pula nada disso: o script entrega ao `osv-scanner` a própria configuração.

## Pacotes privados

`--private` (no workflow, `private-packages`) lista, separados por espaço ou vírgula, os pacotes internos que nenhum
registro público conhece. Cada item é um **nome exato** (`@barte/internal-lib`) ou um **prefixo/escopo terminado em `*`**
(`@barte/*`, `github.com/barte-ai-services/*`). O prefixo casa pelo começo do nome: `@barte/*` cobre `@barte/a` e não
cobre `@barteish/a`.

O `osv-scanner` os tira do inventário antes de consultar o OSV (o filtro roda antes do casamento com o banco), então
eles não falham a auditoria e o nome deles não sai da máquina. O `osv-scanner` só filtra por nome exato, então o script
expande cada prefixo para os nomes exatos que aparecem nos lockfiles, com uma leitura offline (`--offline`, nenhuma
requisição, com um config vazio do próprio script, para que o `osv-scanner.toml` do componente não esconda um pacote
privado do inventário), e entrega esses nomes ao filtro. Se a leitura offline falha, a auditoria termina com erro
(saída `2`) sem consultar o OSV, e diz o motivo no stderr em campos nomeados, sem nome de pacote. A saída mostra uma linha `has been filtered out` por pacote filtrado.

Só entram `A-Z a-z 0-9 @ _ . / + -` e um `*` final; aspas, barra invertida, `*` no meio e qualquer outro caractere
são recusados (saída `2`), porque o nome vira uma linha de um TOML gerado. O que sai e o que não sai está no
[ADR 0001](architecture/decisions/0001-auditoria-envia-ao-osv-so-pacotes-publicos.md).

`--keep-config ARQUIVO` copia para `ARQUIVO` o `osv-scanner.toml` que o script gerou, para conferir o que o scanner
recebeu (testes e diagnóstico). Ele lista os nomes privados: não o publique.

## No CI do componente

```yaml
# .github/workflows/ci.yml
on:
  pull_request:
  push:
    branches: [main]
jobs:
  dependency-audit:
    permissions:
      contents: read
    uses: barte-ai-services/.github/.github/workflows/dependency-audit.yml@<sha> # <data ou tag>
    with:
      exceptions: .github/dependency-audit-exceptions.txt   # padrão
      private-packages: "@barte/internal-lib"               # opcional
      working-directory: .                                  # opcional
```

Fixe pelo SHA do commit. O workflow baixa os scripts deste repositório nesse mesmo commit (`job.workflow_sha`), então
quem chama roda exatamente o que fixou.

## Local, no `make check`

Este repositório é público. O `Makefile` do componente busca o script e o avaliador no mesmo SHA, para um cache fora do
git, e roda:

```make
DEPENDENCY_AUDIT_SHA := <sha>
DEPENDENCY_AUDIT_DIR := .cache/dependency-audit/$(DEPENDENCY_AUDIT_SHA)
DEPENDENCY_AUDIT_URL := https://raw.githubusercontent.com/barte-ai-services/.github/$(DEPENDENCY_AUDIT_SHA)/.github/scripts

$(DEPENDENCY_AUDIT_DIR)/dependency-audit.sh:
	mkdir -p $(DEPENDENCY_AUDIT_DIR)
	curl -fsSL -o $(DEPENDENCY_AUDIT_DIR)/dependency_audit.py $(DEPENDENCY_AUDIT_URL)/dependency_audit.py
	curl -fsSL -o $@ $(DEPENDENCY_AUDIT_URL)/dependency-audit.sh

.PHONY: dependency-audit
dependency-audit: $(DEPENDENCY_AUDIT_DIR)/dependency-audit.sh
	bash $< --root .

check: dependency-audit
```

Ponha `.cache/` no `.gitignore`. Use o mesmo `<sha>` do `uses:` do workflow, para o CI e a máquina auditarem igual.
O script precisa de `bash`, `curl`, `python3` (3.10 ou mais novo) e de `sha256sum` ou `shasum`.

## Saída e códigos

Uma linha por achado: severidade, ID e aliases, pacote, versão, ecossistema, lockfile, a versão que corrige (quando o OSV
informa) e se há exceção. Saída `0` passa, `1` achado bloqueante ou exceção vencida, além do teto de 90 dias ou malformada, `2` erro de uso ou da
ferramenta (a auditoria nunca passa quando o `osv-scanner` não conseguiu ler).

## Testes

`python3 -m unittest discover -s .github/scripts -p dependency_audit_test.py -v` (offline) e
`bash .github/scripts/test-dependency-audit.sh` (baixa o `osv-scanner` e consulta o OSV).
