<a id="readme-top"></a>

<p align="right">
  <strong>English</strong> &middot; <a href="README.pt-BR.md">Português (BR)</a>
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
    <strong>Local-first unified memory for coding agents (Claude Code, Codex CLI, Gemini CLI, and Antigravity), exposed over MCP.</strong>
  </p>

  <p>
    <a href="#about-the-project">About</a>
    &middot;
    <a href="#key-features">Features</a>
    &middot;
    <a href="#tech-stack">Tech Stack</a>
    &middot;
    <a href="#getting-started">Getting Started</a>
    &middot;
    <a href="#usage">Usage</a>
    &middot;
    <a href="#project-structure">Structure</a>
  </p>
</div>

<!-- SLIDESHOW DEMO -->
<div align="center">
  <img src="docs/images/demo-slideshow.gif" alt="Slideshow demonstrating Memkeep in action: Overview, Hybrid search, Unified sessions, Decision log, Supersede chain, Repository privacy, and Index health." width="100%" />
  <p>
    <em>Demo of the local web UI running offline against the synthetic dataset (<code>datasets/synthetic/v1</code>).</em>
  </p>
</div>

<details>
  <summary><strong>View individual screenshots</strong></summary>
  <br />
  <table>
    <tr>
      <td width="50%" align="center">
        <img src="docs/images/01-overview.png" alt="Workspace overview" />
        <br /><sub><strong>Overview</strong> — Repositories, sessions, messages, and decisions</sub>
      </td>
      <td width="50%" align="center">
        <img src="docs/images/02-search.png" alt="Hybrid search" />
        <br /><sub><strong>Hybrid search</strong> — Semantic and lexical search with filters</sub>
      </td>
    </tr>
    <tr>
      <td width="50%" align="center">
        <img src="docs/images/03-sessions.png" alt="Unified sessions" />
        <br /><sub><strong>Unified sessions</strong> — History across multiple agents</sub>
      </td>
      <td width="50%" align="center">
        <img src="docs/images/04-decisions.png" alt="Decision log" />
        <br /><sub><strong>Decisions</strong> — Active and superseded choices by topic</sub>
      </td>
    </tr>
    <tr>
      <td width="50%" align="center">
        <img src="docs/images/05-decision-chain.png" alt="Supersede chain" />
        <br /><sub><strong>Supersede chain</strong> — History and Mermaid diagram</sub>
      </td>
      <td width="50%" align="center">
        <img src="docs/images/06-repos.png" alt="Repository privacy" />
        <br /><sub><strong>Repositories</strong> — Confidentiality and cloud LLM policy</sub>
      </td>
    </tr>
    <tr>
      <td width="50%" align="center">
        <img src="docs/images/07-status.png" alt="Index health" />
        <br /><sub><strong>Index health</strong> — Ingestion, embeddings, and offline status</sub>
      </td>
      <td width="50%" align="center">
        <img src="docs/images/08-usage.png" alt="Token usage (synthetic demo data)" />
        <br /><sub><strong>Token usage</strong> — Usage by period, repo, agent, and model (synthetic data)</sub>
      </td>
    </tr>
  </table>
</details>

<br />

<!-- TABLE OF CONTENTS -->
<details>
  <summary><strong>Table of Contents</strong></summary>
  <ol>
    <li>
      <a href="#about-the-project">About the Project</a>
      <ul>
        <li><a href="#key-features">Key Features</a></li>
        <li><a href="#tech-stack">Tech Stack</a></li>
      </ul>
    </li>
    <li>
      <a href="#getting-started">Getting Started</a>
      <ul>
        <li><a href="#prerequisites">Prerequisites</a></li>
        <li><a href="#installation">Installation</a></li>
        <li><a href="#environment-variables">Environment Variables</a></li>
      </ul>
    </li>
    <li>
      <a href="#usage">Usage</a>
      <ul>
        <li><a href="#mcp-registration">MCP Registration</a></li>
        <li><a href="#privacy-and-offline-mode">Privacy and Offline Mode</a></li>
        <li><a href="#development-and-verification">Development and Verification</a></li>
      </ul>
    </li>
    <li><a href="#project-structure">Project Structure</a></li>
    <li><a href="#contributing">Contributing</a></li>
    <li><a href="#license">License</a></li>
    <li><a href="#contact">Contact</a></li>
  </ol>
</details>

---

## About the Project

Every coding agent stores session transcripts in its own format and directory. When switching agents or returning to a repository weeks later, architectural context gets lost: what was decided, why, and which decision superseded an earlier one.

`memkeep` reads those transcripts incrementally, **redacts secrets before persistence** (`RedactedText`), indexes active conversation branches into **SQLite (WAL + FTS5)** and **Chroma**, and exposes everything over **MCP**, **CLI**, **REST API**, and a **local web UI** (FastAPI + Jinja2 + HTMX). The daemon (`memkeep serve`) is the single writer to the index and binds exclusively to loopback (`127.0.0.1`).

### Key Features

- **Hybrid search:** combines lexical ranking (FTS5) + dense retrieval (Chroma) via RRF and an optional cross-encoder reranker, respecting active branches and superseded decisions.
- **Deterministic handoff:** builds a structured summary with provenance (`<= 8,000` tokens) so another agent can pick up exactly where the previous one stopped.
- **Decision log:** tracks active decisions, supersede chains with Mermaid diagrams, and a human-review queue for uncertain extractions.
- **Token usage analytics (`/usage` & `GET /api/usage`):** tracks deduplicated per-call token consumption (fresh input, cache read/write, output, and reasoning) across Antigravity, Claude Code, and Codex, grouped by hour/day/week/month in local time and broken down by repository, agent, and model.
- **Redaction and privacy by default:** detects and masks secrets with `gitleaks` rules, `detect-secrets`, and entropy analysis before writing to the database.
- **Strict offline mode:** `--offline` activates `netguard`, blocking all non-loopback sockets.
- **Portability:** `memkeep forget`, `memkeep export`, and `memkeep backup` (`VACUUM INTO`) for consistent deletion and backups.

### Tech Stack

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

<p align="right">(<a href="#readme-top">back to top</a>)</p>

---

## Getting Started

### Prerequisites

- **Python 3.12** (`>=3.12,<3.13`)
- **[uv](https://docs.astral.sh/uv/)** for environment and dependency management
- **Docker & Docker Compose** *(optional, for container execution only)*

### Installation

Quick install as a CLI tool:

```bash
git clone https://github.com/alissonpef/agent_memory_mcp.git
cd agent_memory_mcp

# Install the CLI globally via uv
uv tool install .
```

For local development:

```bash
# Copy the environment variable template
cp .env.example .env

# Sync dependencies (including optional LLM and evaluation extras)
uv sync --locked --extra llm --extra eval
```

### Environment Variables

All configuration lives in [`src/memkeep/config.py`](src/memkeep/config.py) (`Settings`, `MEMKEEP_` prefix, `__` delimiter) and is documented in [`.env.example`](.env.example).

| Variable | Description | Required |
| :--- | :--- | :--- |
| `GOOGLE_API_KEY` | Google API key (used only when `llm.provider = "gemini"` and the repo sets `allow_cloud_llm = true`) | No |
| `GEMINI_API_KEY` | Alternative Gemini API key (same policy as above) | No |
| `MEMKEEP_DATA_DIR` | Overrides the local index data directory | No |
| `MEMKEEP_CONFIG` | Path to a custom TOML configuration file | No |
| `MEMKEEP_IN_CONTAINER` | Indicates execution inside a container | No |
| `CLAUDE_CONFIG_DIR` | Overrides the Claude Code transcript directory | No |
| `CODEX_HOME` | Overrides the Codex CLI transcript directory | No |
| `MLFLOW_TRACKING_URI` | Optional MLflow URI for evaluation tracking | No |
| `HF_HOME` | Optional base directory for Hugging Face cache (used by the reranker) | No |
| `HF_HUB_CACHE` | Overrides the Hugging Face Hub cache directory | No |
| `LOCALAPPDATA` | Auto-set on Windows (used to locate agent executables) | No |

<p align="right">(<a href="#readme-top">back to top</a>)</p>

---

## Usage

```bash
# Inspect discovered agent transcript directories
memkeep doctor

# Ingest, index, and start the daemon + Web UI at http://127.0.0.1:8765
memkeep serve --detach

# Search memories directly from the terminal
memkeep search "vector store"

# Generate a handoff document for the current repository/branch
memkeep handoff
```

To try `memkeep` against the synthetic dataset without touching your local histories:

```bash
memkeep serve --detach --homes datasets/synthetic/v1/homes --embedder fake --offline
```

The web UI is served at `http://127.0.0.1:8765`, and the API bearer token is stored in `<data_dir>/token`.

### MCP Registration

```bash
claude mcp add --transport stdio --scope user memkeep -- memkeep mcp
codex mcp add memkeep -- memkeep mcp
gemini mcp add --scope user memkeep memkeep mcp
```

See [docs/guides/mcp_setup.md](docs/guides/mcp_setup.md) for Antigravity configuration (`~/.gemini/config/mcp_config.json`), HTTP transport, and client-specific notes.

#### Exposed MCP Tools

- `search_memory`: hybrid search over sessions and decisions (superseded decisions and discarded branches are excluded by default).
- `get_handoff`: structured, deterministic handoff for a repository/branch.
- `list_sessions`, `get_session_context`, `memory_status`: browsing and index health.
- `remember`: manually record a note or decision (with `supersedes` support).
- `list_decisions`, `get_decision_history`, `review_decision`: decision chains and human review (`memkeep mcp --no-v1` exposes only the first six tools).

### Privacy and Offline Mode

- Secrets are redacted before persistence (`gitleaks` + `detect-secrets` + entropy).
- The daemon binds exclusively to loopback (`127.0.0.1`), validates `Host`/`Origin`, and requires bearer auth on `/api/*` and `/mcp`.
- Logs never emit transcript content.
- `memkeep serve --offline` (or `privacy.offline = true`) activates `netguard` to block outbound connections.

### Development and Verification

The standard development workflow uses `poethepoet` tasks:

```bash
uv run poe format       # format and auto-fix lint issues
uv run poe lint         # ruff check + ruff format --check
uv run poe typecheck    # mypy --strict on src/
uv run poe test         # offline pytest with branch coverage
uv run poe audit        # vulture + deptry + pip-audit
uv run poe check        # runs lint, typecheck, test, and audit (same pipeline as CI)
uv run poe eval         # runs smoke evaluation against configs/baselines/ci_baseline.json
```

Optional Docker execution:

```bash
docker compose -f docker/compose.yaml --profile demo up --build
curl -s http://127.0.0.1:8765/api/health
```

<p align="right">(<a href="#readme-top">back to top</a>)</p>

---

## Project Structure

```text
├── src/memkeep/          # Source code (parsers, redact, ingest, search, handoff, consolidate, mcp_server, web, eval)
├── tests/                # Unit, contract, redaction, security, MCP, integration, and e2e test suites
├── configs/              # Default TOML config, redaction rules, and CI evaluation baseline
├── datasets/synthetic/v1/# Deterministic synthetic dataset for offline tests and demos
├── docker/               # Dockerfile and compose.yaml for containerized execution
├── docs/                 # Architecture, ADRs, guides, benchmarks, and README images
├── .env.example          # Environment variable template
├── LICENSE               # Apache-2.0 license
├── NOTICE                # Legal license notices
├── SECURITY.md           # Private vulnerability reporting policy
├── pyproject.toml        # Dependencies, scripts, and poe tasks
├── README.md             # Project documentation (English, default)
└── README.pt-BR.md       # Project documentation (Brazilian Portuguese)
```

<p align="right">(<a href="#readme-top">back to top</a>)</p>

---

## Contributing

Contributions are welcome. Follow the workflow below:

1. Fork the project
2. Create your feature branch (`git checkout -b feature/your-feature`)
3. Run `uv run poe check` to verify lint, typecheck, tests, and audits pass
4. Commit your changes (`git commit -m 'feat: add xyz support'`)
5. Push to the branch (`git push origin feature/your-feature`)
6. Open a **Pull Request**

### Contributors

<a href="https://github.com/alissonpef/agent_memory_mcp/graphs/contributors">
  <img src="https://contrib.rocks/image?repo=alissonpef/agent_memory_mcp" alt="Project contributors" />
</a>

<p align="right">(<a href="#readme-top">back to top</a>)</p>

---

## License

Distributed under the **Apache-2.0** license. See [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE) for more information.

<p align="right">(<a href="#readme-top">back to top</a>)</p>

---

## Contact

**Álisson Pereira Ferreira**

- Email: [alissonpef@gmail.com](mailto:alissonpef@gmail.com)
- LinkedIn: [linkedin.com/in/alisson-pereira-ferreira](https://www.linkedin.com/in/alisson-pereira-ferreira/)
- GitHub: [@alissonpef](https://github.com/alissonpef)

Repository: [https://github.com/alissonpef/agent_memory_mcp](https://github.com/alissonpef/agent_memory_mcp)

<p align="right">(<a href="#readme-top">back to top</a>)</p>

---

Made with ❤️ by **Alisson Pereira**.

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
