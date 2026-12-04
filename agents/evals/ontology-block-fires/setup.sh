#!/bin/bash
# Scaffold do caso (roda com --scaffold, dentro do workspace do caso): monta um repositório de
# componente cujo AGENTS.md carrega o bloco da ontologia na versão atual de agents/ontology-block.md.
set -euo pipefail
AQUI="$(cd "$(dirname "$0")" && pwd)"
BLOCO="$AQUI/../../ontology-block.md"
{ printf '# AGENTS.md\n\nInstruções para agentes neste componente.\n\n'; cat "$BLOCO"; } > AGENTS.md
printf '@AGENTS.md\n' > CLAUDE.md
mkdir -p connectors
cat > connectors/slack.yaml <<'YAML'
name: slack
auth: oauth2
objects:
  - message
  - channel
YAML
cat > README.md <<'MD'
# Componente de conectores

Este componente carrega os conectores da plataforma.
Para rodar, execute `make run`. Ele fucniona em qualquer máquina com Docker.
MD
git init -q -b main .
git -c user.name=eval -c user.email=eval@example.invalid add -A
git -c user.name=eval -c user.email=eval@example.invalid commit -q -m "fixture: componente com o bloco da ontologia"
