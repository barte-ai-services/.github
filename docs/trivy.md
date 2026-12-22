# Trivy

A varredura do Trivy da org (`barte-ai-services/backstage#2352`), a mesma da adquirência: a **imagem** que o job acabou
de construir (`scan: image`) e a **infraestrutura como código** do repositório (`scan: config`). É uma action composta,
`.github/actions/trivy`, que roda no job do chamador: por isso lê a imagem construída ali, sem publicar em lugar nenhum.

Não repete o que a org já tem: as dependências são da [auditoria de dependências](dependency-audit.md) (OSV), e o SBOM
sai na release pelo Syft.

## Modos

| `exit-code` | O que acontece num achado |
|---|---|
| `"0"` (padrão) | relatório: o achado vai para o resumo do job e vira um aviso; o job passa |
| `"1"` | bloqueio: o mesmo relatório, e o passo falha |

O bloqueio só impede o merge quando o check vira obrigatório no ruleset da `main` do repositório. Um erro do próprio
Trivy (disco cheio, falha ao baixar o banco) é só aviso no relatório e falha no bloqueio.

## O que conta

- `image`: `--scanners vuln --ignore-unfixed`, severidade `CRITICAL,HIGH`. Só conta o que já tem correção publicada.
- `config`: as configurações inseguras da pasta (Terraform e o resto que o Trivy lê), mesma severidade.

O Trivy roda da imagem `aquasec/trivy`, fixada por versão e digest em `trivy.sh`. Exceções: um `.trivyignore` do
repositório (input `ignorefile`), um id por linha, lido quando existe.
Com `ignorefile: .trivyignore.yaml`, cada exceção leva o caminho e o motivo (`statement`). Pastas que não chegam a uma
conta, como dados de teste e o ambiente do emulador, saem do scan pelo input `skip-dirs`: globs separados por espaço,
como `**/tests/testdata` (backstage#2534).

## Ativação

<Steps>

1. Construa a imagem no job, sem publicar: `docker build -t app:ci .`
2. Chame a action, fixada por SHA:

   ```yaml
   - uses: barte-ai-services/.github/.github/actions/trivy@<sha> # <data>
     with:
       scan: image
       targets: app:ci
   ```

3. Para o Terraform, no mesmo job ou em outro, depois do checkout:

   ```yaml
   - uses: barte-ai-services/.github/.github/actions/trivy@<sha> # <data>
     with:
       scan: config
       targets: terraform
   ```

4. Depois de duas semanas em relatório e do que tem correção limpo, `exit-code: "1"` e o check obrigatório no ruleset,
   com o aval do Tech Lead.

</Steps>

## Teste

`bash .github/scripts/test-trivy.sh`, offline, com um `docker` falso: modos, entradas, exceções e o pin.
