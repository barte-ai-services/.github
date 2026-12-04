# Conferência das camadas de projeto da ontologia

Um workflow reutilizável, igual em todo repositório que tem camada de projeto (`barte-ai-services/platform-ontology#67`,
plano `#69`). Ele roda o `check` do `platform-ontology` em cada projeto de `projects/<p>/`, com o leitor que vem da
imagem fixada por digest, e escreve no resumo do job o orçamento de expressividade de cada camada.

## O que ele faz

1. Recusa a imagem que não termina em `@sha256:<64 hexadecimais minúsculos>`, antes do login e de qualquer uso da imagem.
2. Entra no `ghcr.io` com o token do próprio job, entregue ao `docker login` por stdin, copia da imagem as wheels e a ontologia, e remove o container mesmo se a cópia falhar.
3. Instala o leitor num venv, com hashes (`--require-hashes`), com a wheel da imagem. As dependências vêm do PyPI, conferidas pelos hashes do `requirements.txt` da imagem. O `setup-uv` baixa o `uv` (versão fixada) e o `uv venv --python` pode baixar um Python gerenciado.
4. Para cada pasta que o glob `projects` casa, roda `platform-ontology check <ontologia> --top <p> --extra <pasta>`. Um projeto que falha **não interrompe os outros**: o job falha no fim.
5. No resumo do job, cada projeto aparece como aprovado ou reprovado. Os problemas (regra, arquivo, caminho e mensagem) vão numa tabela, e o texto vindo do YAML é escapado.
6. Para cada projeto aprovado, o resumo traz o **orçamento** como tabela camada × campo: o número de expressões e os construtos usados (só os que aparecem pelo menos uma vez; `—` quando nenhum).

O script é `.github/scripts/ontology_check.py`, só da biblioteca padrão, e o workflow o roda no commit que o repositório chamador fixou no `uses:`. O teste é `.github/scripts/ontology_check_test.py`, offline, com um leitor falso em `.github/scripts/ontology-check-fake/`.

## Ativação no repositório chamador

```yaml
on:
  pull_request:
  push:
    branches: [main]

jobs:
  ontology-check:
    permissions:
      contents: read
      packages: read
    uses: barte-ai-services/.github/.github/workflows/ontology-check.yml@<sha> # <data ou tag>
    with:
      image: ghcr.io/barte-ai-services/platform-ontology:<versão>@sha256:<digest>
```

Fixe o `uses:` por SHA, como toda action. A imagem é o único lugar onde se troca a versão da ontologia: ao subir a versão, troque a tag e o digest juntos.

## Entradas

| Entrada | Obrigatória | Padrão | O que é |
|---|---|---|---|
| `image` | sim | | a imagem do `platform-ontology`, fixada por digest |
| `projects` | não | `projects/*` | glob das pastas de projeto, relativo à raiz do repositório. Vazio de pastas, absoluto ou com `..` é erro |
| `ontology` | não | `/ontology` | a pasta da ontologia dentro da imagem (absoluta, sem `..`) |
| `python` | não | `3.12` | o Python do venv do leitor |

O valor de cada entrada chega ao shell só por variável de ambiente, e o script valida a imagem, a pasta da ontologia e a versão do Python antes de usá-los.

## O orçamento e o aviso

O `platform-ontology budget` conta, por camada e por tipo de campo (`assert`, `when`, `where`, `formula`), as expressões e os construtos da gramática fechada. O resumo mostra essa contagem para que o crescimento da expressividade de uma camada apareça no review.

Uma imagem anterior ao ADR-0003 não tem o subcomando `budget`. Nesse caso o `check` roda normalmente, o resumo traz **uma** linha de aviso e o job **não falha por isso**: o aviso some quando a imagem fixada passa a ter o `budget`.

## Por que está aqui

O custo maior de uma ontologia declarativa é o efeito de plataforma interna: o YAML ganhando `if`, laço e expressão até virar uma linguagem pior que o Python. O ADR-0003 do `platform-ontology` ([`docs/architecture/decisions/0003-ontology-expressions-have-a-closed-grammar.md`](https://github.com/barte-ai-services/platform-ontology/blob/main/docs/architecture/decisions/0003-ontology-expressions-have-a-closed-grammar.md)) fecha a gramática das expressões e põe um orçamento de construtos. O guardrail vive neste repositório, como workflow reutilizável, para valer em todo repositório que tem camada de projeto, sem que cada um escreva o seu job à mão.
