# ADR-003: LLM padrão local (Ollama); Gemini só por opt-in e só com texto redigido

- **Status:** aceita (Fase 0)
- **Data:** 2026-12-14
- **Fonte:** PRD, seções 1 (item 6), 5 e 7; risco R4

## Contexto

O projeto indexa conversas reais com código, caminhos e, às vezes, segredos. O free tier da Gemini API permite que os dados sejam usados para melhorar produtos Google e lidos por revisores humanos. Os termos pedem: "Do not submit sensitive, confidential, or personal information to the Unpaid Services". O custo do projeto precisa ser R$ 0.

## Decisão

- O provedor padrão de LLM (só usado na consolidação de decisões, v1) é o **Ollama local** (`llm.provider = "ollama"`).
- O Gemini (`gemini-3.5-flash-lite`, com fallback `gemini-3.1-flash-lite`) exige **opt-in duplo**:
  1. `llm.provider = "gemini"` na configuração;
  2. `allow_cloud_llm = 1` no repositório, o que só é possível com `is_confidential = 0` (`CHECK` na tabela `repos`).
  Todo repositório nasce confidencial (`privacy.default_repo_confidential = true`). Um repositório confidencial com a config pedindo Gemini recebe o erro `CLOUD_LLM_BLOCKED`.
- O Gemini só recebe janelas de texto **já redigidas**. O tipo `RedactedText` impede, em tempo de validação, que texto com segredo residual chegue ao prompt.
- A cota deste app é uma fatia da cota do projeto: `rpm=8`, `rpd=250`, `tpm=120000`. Ela é controlada por um token bucket persistente em SQLite e cada chamada é auditada na tabela `llm_calls`.
- `--offline` bloqueia qualquer rede externa (netguard testado) e força `HF_HUB_OFFLINE=1`.
- Busca, handoff e o MVP **não** dependem de LLM.

## Alternativas rejeitadas

- **Gemini como padrão:** contradiz os termos do free tier para dados confidenciais.
- **API paga (OpenAI/Anthropic/Gemini pago):** viola a restrição de custo zero.
- **Sem LLM nenhum:** a consolidação ficaria só com heurísticas. Elas continuam como primeira etapa e como fallback.

## Consequências

- Sem Ollama instalado, a consolidação roda só a parte heurística e marca o resultado como `degraded`.
- Os testes usam `FakeChatModel` (respostas roteirizadas) e o marcador `needs_ollama` / `needs_gemini` para o que depende do modelo real.
