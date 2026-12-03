# 0001. A auditoria de dependências envia ao OSV só pacotes públicos

- Status: aceito
- Data: 2026-12-03
- Issue: `barte-ai-services/.github#67`

## Contexto

A auditoria de dependências (`docs/dependency-audit.md`) lê os lockfiles de um componente e consulta o OSV
(`api.osv.dev`) para saber quais versões têm vulnerabilidade conhecida. O OSV só responde por pacote e versão, então a
consulta leva o inventário dos lockfiles para fora da máquina e da rede da Barte. Um componente também depende de
pacotes privados (por exemplo `@barte/*` ou `github.com/barte-ai-services/*`), e o nome de um pacote interno revela um
projeto, uma organização cliente ou uma integração que não é pública.

## Decisão

- **O que sai:** só os nomes e versões de pacotes públicos, com o ecossistema, para `api.osv.dev`. Nenhum token, nenhum
  caminho, nenhum trecho de código e nenhum conteúdo do repositório vai junto.
- **O que não sai:** os pacotes privados. O componente os declara em `--private` (no workflow, `private-packages`), por
  nome exato ou por prefixo/escopo terminado em `*` (`@barte/*`). O script tira esses pacotes do inventário antes da
  consulta: o `osv-scanner` os descarta como `PackageOverrides` com `ignore = true`, e um prefixo é expandido para os
  nomes exatos que aparecem nos lockfiles, por uma leitura offline que não faz nenhuma requisição.
- **Fail-closed:** se a expansão de um prefixo falha, a auditoria termina com erro (saída 2) e não consulta o OSV.
- **Entrada controlada:** o nome entra num TOML gerado, então só é aceito `A-Z a-z 0-9 @ _ . / + -`, com um `*` final
  opcional. Aspas, quebra de linha e qualquer outro caractere são recusados.
- **Responsabilidade:** a lista de privados é do componente. Um pacote privado que ninguém declarou é tratado como
  público e o nome dele vai ao OSV.

## Consequências

- O OSV recebe o inventário público do componente, que já é público por natureza (o registro dele é público). Isso é
  aceito e fica registrado aqui.
- Um pacote privado nunca falha a auditoria por engano nem vaza o nome dele, desde que esteja coberto por `--private`.
- Quem adiciona um escopo privado novo atualiza `private-packages`; um prefixo cobre os pacotes novos dele sem outra
  mudança.
- Trocar o `osv-scanner` por uma versão que não filtre antes da consulta, ou que aceite curinga de outro jeito, exige
  rever esta decisão. Os testes de rede (`test-dependency-audit.sh`) provam que nenhum nome privado chega à consulta.
