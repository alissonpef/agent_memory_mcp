<a id="readme-top"></a>

<p align="right">
  <a href="README.md">English</a> &middot; <strong>Português (BR)</strong>
</p>

<!-- PROJECT SHIELDS -->
<div align="center">

[![Contributors][contributors-shield]][contributors-url]
[![Forks][forks-shield]][forks-url]
[![Stargazers][stars-shield]][stars-url]
[![Issues][issues-shield]][issues-url]
[![License: Apache-2.0][license-shield]][license-url]
[![LinkedIn][linkedin-shield]][linkedin-url]

</div>

<!-- PROJECT HEADER -->
<br />
<div align="center">
  <h1>Memkeep (<code>memkeep</code>)</h1>

  <p>
    <strong>Memória unificada local-first para agentes de código (Claude Code, Codex CLI, Gemini CLI e Antigravity), exposta via MCP.</strong>
  </p>

  <p>
    <a href="#sobre-o-projeto">Sobre</a>
    &middot;
    <a href="#principais-funcionalidades">Funcionalidades</a>
    &middot;
    <a href="#tecnologias-utilizadas">Tecnologias</a>
    &middot;
    <a href="#comecando">Começando</a>
    &middot;
    <a href="#uso">Uso</a>
    &middot;
    <a href="#estrutura-do-projeto">Estrutura</a>
  </p>
</div>

<!-- SLIDESHOW DEMO -->
<div align="center">
  <img src="docs/images/demo-slideshow.gif" alt="Slideshow demonstrando o Memkeep em funcionamento: Visão geral, Busca híbrida, Sessões unificadas, Registro de decisões, Cadeia de substituição, Privacidade por repositório e Saúde do índice." width="100%" />
  <p>
    <em>Demonstração da interface web local executada offline com o dataset sintético (<code>datasets/synthetic/v1</code>).</em>
  </p>
</div>

<details>
  <summary><strong>Ver capturas de tela individuais</strong></summary>
  <br />
  <table>
    <tr>
      <td width="50%" align="center">
        <img src="docs/images/01-overview.png" alt="Visão geral do workspace" />
        <br /><sub><strong>Visão geral</strong> — Repositórios, sessões, mensagens e decisões</sub>
      </td>
      <td width="50%" align="center">
        <img src="docs/images/02-search.png" alt="Busca híbrida" />
        <br /><sub><strong>Busca híbrida</strong> — Pesquisa semântica e lexical com filtros</sub>
      </td>
    </tr>
    <tr>
      <td width="50%" align="center">
        <img src="docs/images/03-sessions.png" alt="Sessões unificadas" />
        <br /><sub><strong>Sessões unificadas</strong> — Histórico entre múltiplos agentes</sub>
      </td>
      <td width="50%" align="center">
        <img src="docs/images/04-decisions.png" alt="Registro de decisões" />
        <br /><sub><strong>Decisões</strong> — Escolhas ativas e substituídas por tópico</sub>
      </td>
    </tr>
    <tr>
      <td width="50%" align="center">
        <img src="docs/images/05-decision-chain.png" alt="Cadeia de substituição" />
        <br /><sub><strong>Cadeia de substituição</strong> — Histórico e diagrama Mermaid</sub>
      </td>
      <td width="50%" align="center">
        <img src="docs/images/06-repos.png" alt="Privacidade por repositório" />
        <br /><sub><strong>Repositórios</strong> — Confidencialidade e política de LLM em nuvem</sub>
      </td>
    </tr>
    <tr>
      <td width="50%" align="center">
        <img src="docs/images/07-status.png" alt="Saúde do índice" />
        <br /><sub><strong>Saúde do índice</strong> — Ingestão, embeddings e status offline</sub>
      </td>
      <td width="50%" align="center">
        <img src="docs/images/08-usage.png" alt="Uso de tokens (dados sintéticos)" />
        <br /><sub><strong>Uso de tokens</strong> — Consumo por período, repo, agente e modelo (dados sintéticos)</sub>
      </td>
    </tr>
  </table>
</details>

<br />

<!-- TABLE OF CONTENTS -->
<details>
  <summary><strong>Sumário</strong></summary>
  <ol>
    <li>
      <a href="#sobre-o-projeto">Sobre o Projeto</a>
      <ul>
        <li><a href="#principais-funcionalidades">Principais Funcionalidades</a></li>
        <li><a href="#tecnologias-utilizadas">Tecnologias Utilizadas</a></li>
      </ul>
    </li>
    <li>
      <a href="#comecando">Começando</a>
      <ul>
        <li><a href="#pre-requisitos">Pré-requisitos</a></li>
        <li><a href="#instalacao">Instalação</a></li>
        <li><a href="#variaveis-de-ambiente">Variáveis de Ambiente</a></li>
      </ul>
    </li>
    <li>
      <a href="#uso">Uso</a>
      <ul>
        <li><a href="#registro-mcp">Registro MCP</a></li>
        <li><a href="#privacidade-e-modo-offline">Privacidade e Modo Offline</a></li>
        <li><a href="#desenvolvimento-e-verificacao">Desenvolvimento e Verificação</a></li>
      </ul>
    </li>
    <li><a href="#estrutura-do-projeto">Estrutura do Projeto</a></li>
    <li><a href="#contribuindo">Contribuindo</a></li>
    <li><a href="#licenca">Licença</a></li>
    <li><a href="#contato">Contato</a></li>
  </ol>
</details>

---

## Sobre o Projeto

Cada agente de código armazena transcrições de sessão em um formato e diretório próprios. Ao alternar entre agentes ou retornar a um repositório semanas depois, o contexto arquitetural se perde: o que foi decidido, por que e qual decisão substituiu a anterior.

O `memkeep` lê essas transcrições de forma incremental, **redige segredos antes da persistência** (`RedactedText`), indexa as branches ativas de conversa em **SQLite (WAL + FTS5)** e **Chroma**, e disponibiliza tudo via servidor **MCP**, **CLI**, **API REST** e **interface web local** (FastAPI + Jinja2 + HTMX). O daemon (`memkeep serve`) atua como escritor único do índice e escuta apenas em loopback (`127.0.0.1`).

### Principais Funcionalidades

- **Busca híbrida:** combina ranking lexical (FTS5) + busca densa (Chroma) via RRF e reranker opcional cross-encoder, respeitando branches ativas e decisões substituídas.
- **Handoff determinístico:** gera um resumo estruturado com proveniência (`<= 8.000` tokens) para outro agente continuar o trabalho exatamente de onde parou.
- **Registro de decisões:** acompanha decisões ativas, cadeias de substituição com diagramas Mermaid e fila de revisão humana para extrações incertas.
- **Métricas de uso de tokens (`/usage` e `GET /api/usage`):** acompanha o consumo deduplicado por chamada (input novo, leitura/escrita de cache, output e reasoning) em Antigravity, Claude Code e Codex, agrupado por hora/dia/semana/mês no fuso local e detalhado por repositório, agente e modelo.
- **Redação e privacidade por padrão:** detecta e mascara segredos com regras `gitleaks`, `detect-secrets` e análise de entropia antes de gravar no banco.
- **Modo offline estrito:** a flag `--offline` ativa o `netguard`, bloqueando sockets não-loopback.
- **Portabilidade:** comandos `memkeep forget`, `memkeep export` e `memkeep backup` (`VACUUM INTO`) para exclusão e backup consistentes.

### Tecnologias Utilizadas

- [![Python][python-shield]][python-url]
- [![uv][uv-shield]][uv-url]
- [![FastAPI][fastapi-shield]][fastapi-url]
- [![SQLite][sqlite-shield]][sqlite-url]
- [![Chroma][chroma-shield]][chroma-url]
- [![MCP][mcp-shield]][mcp-url]
- [![Pydantic][pydantic-shield]][pydantic-url]
- [![Ruff][ruff-shield]][ruff-url]
- [![mypy][mypy-shield]][mypy-url]
- [![pytest][pytest-shield]][pytest-url]

<p align="right">(<a href="#readme-top">voltar ao topo</a>)</p>

---

<a id="comecando"></a>
## Começando

<a id="pre-requisitos"></a>
### Pré-requisitos

- **Python 3.12** (`>=3.12,<3.13`)
- **[uv](https://docs.astral.sh/uv/)** para gerenciamento de ambiente e dependências
- **Docker & Docker Compose** *(opcional, apenas para execução em container)*

<a id="instalacao"></a>
### Instalação

Instalação rápida como ferramenta CLI:

```bash
git clone https://github.com/alissonpef/agent_memory_mcp.git
cd agent_memory_mcp

# Instalar CLI globalmente via uv
uv tool install .
```

Para desenvolvimento local:

```bash
# Copiar template de variáveis de ambiente
cp .env.example .env

# Sincronizar dependências (com extras opcionais de LLM e avaliação)
uv sync --locked --extra llm --extra eval
```

<a id="variaveis-de-ambiente"></a>
### Variáveis de Ambiente

Todas as configurações ficam centralizadas em [`src/memkeep/config.py`](src/memkeep/config.py) (`Settings`, prefixo `MEMKEEP_`, delimitador `__`) e documentadas em [`.env.example`](.env.example).

| Variável | Descrição | Obrigatória |
| :--- | :--- | :--- |
| `GOOGLE_API_KEY` | Chave da API Google (usada apenas se `llm.provider = "gemini"` e o repositório tiver `allow_cloud_llm = true`) | Não |
| `GEMINI_API_KEY` | Chave alternativa da API Gemini (mesma política acima) | Não |
| `MEMKEEP_DATA_DIR` | Sobrescreve o diretório de dados local do índice | Não |
| `MEMKEEP_CONFIG` | Caminho para arquivo TOML de configuração customizado | Não |
| `MEMKEEP_IN_CONTAINER` | Indica execução dentro de container | Não |
| `CLAUDE_CONFIG_DIR` | Sobrescreve o diretório de transcrições do Claude Code | Não |
| `CODEX_HOME` | Sobrescreve o diretório de transcrições do Codex CLI | Não |
| `MLFLOW_TRACKING_URI` | URI opcional do MLflow para rastreamento de avaliações | Não |
| `HF_HOME` | Diretório base opcional do cache do Hugging Face (usado pelo reranker) | Não |
| `HF_HUB_CACHE` | Sobrescreve o diretório de cache do Hugging Face Hub | Não |
| `LOCALAPPDATA` | Definida automaticamente no Windows (usada para localizar executáveis de agentes) | Não |

<p align="right">(<a href="#readme-top">voltar ao topo</a>)</p>

---

## Uso

```bash
# Verificar diretórios de transcrições descobertos dos agentes
memkeep doctor

# Ingerir, indexar e iniciar o daemon + Web UI em http://127.0.0.1:8765
memkeep serve --detach

# Buscar memórias diretamente pelo terminal
memkeep search "vector store"

# Gerar documento de handoff do repositório/branch atual
memkeep handoff
```

Para testar o `memkeep` usando o dataset sintético sem tocar nos seus históricos locais:

```bash
memkeep serve --detach --homes datasets/synthetic/v1/homes --embedder fake --offline
```

A interface web é servida em `http://127.0.0.1:8765` e o token bearer da API fica salvo em `<data_dir>/token`.

### Registro MCP

```bash
claude mcp add --transport stdio --scope user memkeep -- memkeep mcp
codex mcp add memkeep -- memkeep mcp
gemini mcp add --scope user memkeep memkeep mcp
```

Consulte [docs/guides/mcp_setup.md](docs/guides/mcp_setup.md) para configuração no Antigravity (`~/.gemini/config/mcp_config.json`), transporte HTTP e observações por cliente.

#### Ferramentas MCP Expostas

- `search_memory`: busca híbrida em sessões e decisões (decisões substituídas e branches descartadas são excluídas por padrão).
- `get_handoff`: handoff estruturado e determinístico para um repositório/branch.
- `list_sessions`, `get_session_context`, `memory_status`: navegação e saúde do índice.
- `remember`: registra manualmente uma nota ou decisão (com suporte a `supersedes`).
- `list_decisions`, `get_decision_history`, `review_decision`: cadeias de decisão e revisão humana (`memkeep mcp --no-v1` expõe apenas as seis primeiras ferramentas).

<a id="privacidade-e-modo-offline"></a>
### Privacidade e Modo Offline

- Segredos são redigidos antes da persistência (`gitleaks` + `detect-secrets` + entropia).
- O daemon escuta exclusivamente em loopback (`127.0.0.1`), valida `Host`/`Origin` e exige autenticação bearer em `/api/*` e `/mcp`.
- Os logs nunca emitem conteúdo de transcrições.
- `memkeep serve --offline` (ou `privacy.offline = true`) ativa o `netguard` para bloquear conexões externas.

<a id="desenvolvimento-e-verificacao"></a>
### Desenvolvimento e Verificação

O fluxo padrão de desenvolvimento utiliza tarefas `poethepoet`:

```bash
uv run poe format       # formata e corrige problemas de lint automaticamente
uv run poe lint         # ruff check + ruff format --check
uv run poe typecheck    # mypy --strict em src/
uv run poe test         # pytest (offline) com cobertura de branches
uv run poe audit        # vulture + deptry + pip-audit
uv run poe check        # executa lint, typecheck, test e audit (mesmo pipeline do CI)
uv run poe eval         # executa avaliação smoke contra configs/baselines/ci_baseline.json
```

Execução opcional via Docker:

```bash
docker compose -f docker/compose.yaml --profile demo up --build
curl -s http://127.0.0.1:8765/api/health
```

<p align="right">(<a href="#readme-top">voltar ao topo</a>)</p>

---

## Estrutura do Projeto

```text
├── src/memkeep/          # Código-fonte (parsers, redact, ingest, search, handoff, consolidate, mcp_server, web, eval)
├── tests/                # Suíte de testes unitários, contrato, redação, segurança, MCP, integração e e2e
├── configs/              # Configuração TOML padrão, regras de redação e baseline de avaliação do CI
├── datasets/synthetic/v1/# Dataset sintético determinístico para testes e demos offline
├── docker/               # Dockerfile e compose.yaml para execução em container
├── docs/                 # Arquitetura, ADRs, guias, benchmarks e imagens do README
├── .env.example          # Template de variáveis de ambiente
├── LICENSE               # Licença Apache-2.0
├── NOTICE                # Avisos legais da licença
├── SECURITY.md           # Política de reporte privado de vulnerabilidades
├── pyproject.toml        # Dependências, scripts e tarefas poe
├── README.md             # Documentação do projeto (inglês, padrão)
└── README.pt-BR.md       # Documentação do projeto (português)
```

<p align="right">(<a href="#readme-top">voltar ao topo</a>)</p>

---

## Contribuindo

Contribuições são bem-vindas. Siga o fluxo abaixo:

1. Faça um fork do projeto
2. Crie sua branch de feature (`git checkout -b feature/sua-feature`)
3. Execute `uv run poe check` para garantir que lint, typecheck, testes e auditoria passem
4. Faça o commit das alterações (`git commit -m 'feat: add xyz support'`)
5. Envie para a branch (`git push origin feature/sua-feature`)
6. Abra um **Pull Request**

### Contribuidores

<a href="https://github.com/alissonpef/agent_memory_mcp/graphs/contributors">
  <img src="https://contrib.rocks/image?repo=alissonpef/agent_memory_mcp" alt="Contribuidores do projeto" />
</a>

<p align="right">(<a href="#readme-top">voltar ao topo</a>)</p>

---

<a id="licenca"></a>
## Licença

Distribuído sob a licença **Apache-2.0**. Veja [`LICENSE`](LICENSE) e [`NOTICE`](NOTICE) para mais informações.

<p align="right">(<a href="#readme-top">voltar ao topo</a>)</p>

---

## Contato

**Álisson Pereira Ferreira**

- Email: [alissonpef@gmail.com](mailto:alissonpef@gmail.com)
- LinkedIn: [linkedin.com/in/alisson-pereira-ferreira](https://www.linkedin.com/in/alisson-pereira-ferreira/)
- GitHub: [@alissonpef](https://github.com/alissonpef)

Repositório: [https://github.com/alissonpef/agent_memory_mcp](https://github.com/alissonpef/agent_memory_mcp)

<p align="right">(<a href="#readme-top">voltar ao topo</a>)</p>

---

Feito com ❤️ por **Alisson Pereira**.

<!-- MARKDOWN SHIELDS & URL REFERENCES -->

[contributors-shield]: https://img.shields.io/github/contributors/alissonpef/agent_memory_mcp.svg?style=for-the-badge
[contributors-url]: https://github.com/alissonpef/agent_memory_mcp/graphs/contributors
[forks-shield]: https://img.shields.io/github/forks/alissonpef/agent_memory_mcp.svg?style=for-the-badge
[forks-url]: https://github.com/alissonpef/agent_memory_mcp/network/members
[stars-shield]: https://img.shields.io/github/stars/alissonpef/agent_memory_mcp.svg?style=for-the-badge
[stars-url]: https://github.com/alissonpef/agent_memory_mcp/stargazers
[issues-shield]: https://img.shields.io/github/issues/alissonpef/agent_memory_mcp.svg?style=for-the-badge
[issues-url]: https://github.com/alissonpef/agent_memory_mcp/issues
[license-shield]: https://img.shields.io/badge/License-Apache--2.0-blue.svg?style=for-the-badge
[license-url]: LICENSE
[linkedin-shield]: https://img.shields.io/badge/-LinkedIn-black.svg?style=for-the-badge&logo=linkedin&colorB=555
[linkedin-url]: https://www.linkedin.com/in/alisson-pereira-ferreira/
[python-shield]: https://img.shields.io/badge/Python-3.12-3776AB?style=for-the-badge&logo=python&logoColor=white
[python-url]: https://www.python.org/
[uv-shield]: https://img.shields.io/badge/uv-Package%20Manager-DE5FE9?style=for-the-badge&logo=astral&logoColor=white
[uv-url]: https://docs.astral.sh/uv/
[fastapi-shield]: https://img.shields.io/badge/FastAPI-009688?style=for-the-badge&logo=fastapi&logoColor=white
[fastapi-url]: https://fastapi.tiangolo.com/
[sqlite-shield]: https://img.shields.io/badge/SQLite%20FTS5-003B57?style=for-the-badge&logo=sqlite&logoColor=white
[sqlite-url]: https://www.sqlite.org/fts5.html
[chroma-shield]: https://img.shields.io/badge/Chroma-Vector%20Store-FF6B35?style=for-the-badge
[chroma-url]: https://www.trychroma.com/
[mcp-shield]: https://img.shields.io/badge/MCP-Protocol-1E1E1E?style=for-the-badge
[mcp-url]: https://modelcontextprotocol.io/
[pydantic-shield]: https://img.shields.io/badge/Pydantic-v2-E92063?style=for-the-badge&logo=pydantic&logoColor=white
[pydantic-url]: https://docs.pydantic.dev/
[ruff-shield]: https://img.shields.io/badge/Linter-Ruff-D7FF64?style=for-the-badge&logo=ruff&logoColor=black
[ruff-url]: https://docs.astral.sh/ruff/
[mypy-shield]: https://img.shields.io/badge/Typecheck-mypy%20strict-2A6DB2?style=for-the-badge
[mypy-url]: https://mypy-lang.org/
[pytest-shield]: https://img.shields.io/badge/Tests-pytest-0A9EDC?style=for-the-badge&logo=pytest&logoColor=white
[pytest-url]: https://docs.pytest.org/
