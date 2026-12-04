<!-- barte:ontology:start -->
## A ontologia manda

Este componente evolui a partir da ontologia da plataforma, em [`barte-ai-services/platform-ontology`](https://github.com/barte-ai-services/platform-ontology). Conceito de domínio novo, conector novo, tipo de autenticação novo, visão nova ou tela nova nasce primeiro lá, e só depois entra aqui. Este bloco mora em `agents/ontology-block.md` do `barte-ai-services/.github`.

- **A versão da ontologia é fixada** em `.ontology/version.yml`, e o índice dos objetos, conectores e clades dessa versão está em `.ontology/index.json`. Não edite o índice à mão.
- **`.ontology/surfaces.yml` lista as superfícies** que derivam da ontologia. Numa superfície v0 (congelada) não entra conceito novo, o arquivo diz onde ele entra. Numa superfície derivada, todo conceito aponta para um objeto que existe no índice.
- **O plugin `barte-ontology` do Forge já vem habilitado** neste repositório. Suas skills são `reading-the-ontology` (ler antes de construir), `extending-the-ontology` (levar o conceito novo para o `platform-ontology`) e `conforming-to-the-ontology` (conferir o que já foi escrito). O hook do plugin recusa a edição que fica fora disso.
- **O `ontology-conformance` recusa o PR** que traz conceito novo fora da ontologia, e o `agents-block-check` recusa o PR em que este bloco está defasado.
- **Se o conceito não existe na ontologia**, não o invente aqui. Abra a mudança no `platform-ontology`, espere a versão nova e suba a fixação.
<!-- barte:ontology:end -->
