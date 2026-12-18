# ADR-002: o core não depende de Docker

- **Status:** aceita (Fase 0)
- **Data:** 2026-12-14
- **Fonte:** PRD, seção 5.1

## Contexto

O servidor lê os históricos `~/.claude`, `~/.codex` e `~/.gemini` do **host** e observa mudanças em tempo real (watchdog). O usuário principal está em Windows 11.

## Decisão

A instalação é nativa (`uv tool install .`, Python 3.12). O Docker Compose é **opcional** e serve só para:

- `demo`: Web App e MCP HTTP sobre o dataset sintético, sem acesso ao home;
- `mlflow`: UI de experimentos;
- `ollama`: profile `llm`.

## Motivos

1. Ler os homes de dentro de um container exige bind mounts e mapeamento de caminhos entre Windows e Linux.
2. Eventos de sistema de arquivos de um host Windows não se propagam de forma confiável para containers Linux via bind mount (limitação conhecida do Docker Desktop/WSL2), e isso quebraria o watcher.
3. MCP stdio via `docker run -i` acrescenta latência de inicialização e complexidade de registro nas três CLIs.

## Alternativas rejeitadas

- **Imagem única com tudo dentro:** cai nos três problemas acima.
- **Docker só para o daemon, com shims nativos:** mantém o problema 2 e acrescenta rede entre host e container.

## Consequências

- O CI roda os testes nativamente em Linux, Windows e macOS.
- O Dockerfile (Fase 3) monta só `datasets/synthetic/v1` e nunca o home do usuário.
