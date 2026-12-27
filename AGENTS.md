# AGENTS.md

<!-- barte:handbook:start -->
## Handbook de engenharia da Barte

Este repositório segue o handbook de engenharia da Barte, publicado na [documentação do Backstage](https://backstage.barte.ai/docs), aberta a toda conta barte.com, cuja fonte é o `docs/` do repositório [`barte-ai-services/backstage`](https://github.com/barte-ai-services/backstage/tree/main/docs). Este bloco mora em `agents/handbook-block.md` do `barte-ai-services/.github`. Toda IA que trabalha aqui o segue e o consulta antes de trabalho de engenharia: pelo site, ou pelo MCP `docs` do Brain (as ferramentas `docs_*`, pelo Entry) quando ele estiver registrado no repositório. Em conflito, o handbook vence, exceto onde um ADR deste repositório, em `docs/architecture/decisions/`, diz o contrário.

- **Plano primeiro.** Trabalho que pede mais de um PR começa num plano, aprovado numa sub-issue `plan` própria, antes de construir. Cada PR leva `Refs #<plano>`; o último PR fecha o plano, e o último PR do último plano fecha a issue mãe.
- **Issue primeiro.** Toda mudança nasce numa issue com critérios `AC-n`, e cada critério tem um teste que nomeia `#<issue>/AC-<n>`.
- **A agência do Ahrena constrói.** O trabalho passa pela Athena, e o quality gate passa antes de pedir review.
- **O Loom é o único orquestrador.** Nada de Step Functions, cron em Lambda ou GitHub Actions como orquestrador.
- **Dados passam pelo Data Operator; processos duráveis e de alta carga, e todo workflow, pelo Workflow Manager; Airflow só para paralelismo dentro de um pipeline de dados.**
- **O Identity Manager é o único login.** Toda API e todo MCP valida o token dele.
- **O `ci` é obrigatório, e o `argos/verdict` passa a ser, em rollout.** Ligue o auto-merge ao abrir o PR (`gh pr merge <n> --auto --squash --delete-branch`); se o `ci` ficar vermelho, conserte.
- **A review é automática.** O Argos revisa; um PR com `argos:hold` espera uma pessoa. Enquanto o repositório não exige o `argos/verdict`, ponha `argos:hold` antes do `gh pr ready`.
- **A documentação vai no PR**, escrita por um subagent de documentação, na forma de cada assunto: sequência para fluxos entre componentes, BPMN com raias para processos da organização, estilo C4 para como os componentes se ligam, Gantt horizontal para cronogramas, `<Steps>` para passo a passo e árvore ASCII para pastas.
- **Segurança antes de meta.** A organização entra pela internet, com login: o Shell, o MCP e a API nascem abertos, e isso não é mais exposição nem pede ADR. Nada responde sem o login do Identity Manager na frente, fora o que a D6 do [ADR-040 do Backstage](https://github.com/barte-ai-services/backstage/blob/main/architecture/decisions/ADR-040-the-organization-reaches-the-platform-over-the-internet-with-login.md) lista. Bancos, filas, APIs internas e a administração do login seguem privados. Integrações só de saída, executores efêmeros, escopo mínimo; acesso além desse pede um ADR.
- **«Organização», nunca «cliente»**, para a empresa que a Barte atende.
- **O Backstage é a fonte dos nomes** de organização, projeto e repositório.
- **Bastidores em inglês, pt-BR na tela.** Commits em Conventional Commits, em inglês.
- **APIs e erros seguem as especificações do handbook.**
<!-- barte:handbook:end -->

<!-- ahrena:agency:start -->
## Build work enters through the agency

Build work enters through a session that takes the role of the `athena` agent
(`ahrena-engineering-development:athena`, opened with `/issue-tl` on Claude Code):
the session reads her definition and is the tech lead of the issue until it ends.
She plans the issue, routes the concern, and delegates each layer to `iris`
(frontend), `apollo` (backend) or `clio` (data), running the develop→Argos loop
(at most three rounds) before each stacked pull request. Do not implement build
work directly. Where a session cannot take her role, call her as a subagent and
write what she returns for the person under `person-facing-text`, never pasting
her protocol block. Athena orchestrates; she does not write production code, pass
a review verdict, or apply a fix.
<!-- ahrena:agency:end -->
