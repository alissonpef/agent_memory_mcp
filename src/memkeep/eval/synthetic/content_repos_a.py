"""Synthetic repository fixtures (acme-billing, orbit-mobile)."""

from __future__ import annotations

from memkeep.eval.synthetic.content_models import Chain, D, RepoSpec

ACME = RepoSpec(
    name="acme-billing",
    prefix="acme",
    stack="Python/FastAPI",
    branches=("main", "feature/invoices", "feature/tax-rules"),
    files=(
        "src/billing/invoice.py",
        "src/billing/tax.py",
        "src/billing/fees.py",
        "src/api/routes/invoices.py",
        "src/core/settings.py",
        "src/core/vector_index.py",
        "tests/test_invoice.py",
        "tests/test_tax.py",
        "pyproject.toml",
        "alembic/versions/0007_add_due_date.py",
    ),
    commands=(
        "pytest -q tests/test_invoice.py",
        "uv run ruff check .",
        "alembic upgrade head",
        "uv run pytest -k tax -q",
        "uv run mypy src/billing",
    ),
    idents=(
        "InvoiceRenderer",
        "TaxRuleEngine",
        "InvoiceRepository",
        "BillingSettings",
        "apply_discount_tiers",
        "render_pdf",
    ),
    tasks=(
        (
            "adicionar validação de CNPJ no cadastro de clientes",
            "add tax id validation to customer signup",
        ),
        (
            "corrigir o cálculo de juros de faturas vencidas",
            "fix late interest on overdue invoices",
        ),
        ("criar endpoint para reemitir fatura", "create an endpoint to reissue an invoice"),
        (
            "melhorar a paginação da listagem de faturas",
            "improve pagination of the invoice listing",
        ),
        (
            "migrar a coluna due_date para timestamp com fuso",
            "migrate the due_date column to a timezone-aware timestamp",
        ),
        ("escrever testes para descontos progressivos", "write tests for tiered discounts"),
    ),
    behaviors=(
        (
            "compute_late_fee_v2",
            "aplica multa de 2% e juros pro rata por dia de atraso",
            "applies a 2% penalty plus pro-rata daily interest",
        ),
        (
            "InvoiceRenderer.render_pdf",
            "embute a fonte Inter e gera o PDF em memória",
            "embeds the Inter font and builds the PDF in memory",
        ),
        (
            "TaxRuleEngine.resolve_iss_rate",
            "busca a alíquota de ISS pelo código do município IBGE",
            "looks up the ISS rate by the IBGE city code",
        ),
        (
            "apply_discount_tiers",
            "aplica descontos progressivos de 5%, 10% e 15% por volume",
            "applies tiered volume discounts of 5%, 10% and 15%",
        ),
        (
            "InvoiceRepository.list_overdue",
            "lista faturas vencidas usando o índice parcial ix_invoices_open",
            "lists overdue invoices through the partial index ix_invoices_open",
        ),
        (
            "BillingSettings.BILLING_CURRENCY",
            "define BRL como moeda padrão e aceita override por tenant",
            "sets BRL as the default currency with a per-tenant override",
        ),
        (
            "reissue_invoice_handler",
            "cancela a fatura antiga e copia os itens para uma nova numeração",
            "voids the old invoice and copies its items into a new number",
        ),
        (
            "normalize_cnpj",
            "remove pontuação e valida os dígitos verificadores do CNPJ",
            "strips punctuation and checks the CNPJ check digits",
        ),
    ),
    chains=(
        Chain(
            "vector-store",
            "banco vetorial",
            "vector store",
            (
                D(
                    "ChromaDB",
                    "Usar ChromaDB como banco vetorial",
                    "Use ChromaDB as the vector store",
                    "tem filtros por metadados e roda embutido",
                    "it has metadata filters and runs embedded",
                ),
                D(
                    "sqlite-vec",
                    "Usar sqlite-vec como banco vetorial",
                    "Use sqlite-vec as the vector store",
                    "um único arquivo, sem processo extra e backup trivial",
                    "a single file, no extra process and trivial backups",
                ),
            ),
        ),
        Chain(
            "task-queue",
            "fila de tarefas",
            "task queue",
            (
                D(
                    "Celery",
                    "Usar Celery como fila de tarefas",
                    "Use Celery as the task queue",
                    "padrão de mercado com retries",
                    "industry standard with retries",
                ),
                D(
                    "RQ",
                    "Trocar Celery por RQ na fila de tarefas",
                    "Replace Celery with RQ for the task queue",
                    "Celery ficou pesado para poucos jobs",
                    "Celery is too heavy for a handful of jobs",
                ),
                D(
                    "Dramatiq",
                    "Migrar a fila de tarefas de RQ para Dramatiq",
                    "Move the task queue from RQ to Dramatiq",
                    "precisamos de rate limiting e middlewares",
                    "we need rate limiting and middlewares",
                ),
            ),
        ),
        Chain(
            "pdf-engine",
            "gerador de PDF",
            "PDF engine",
            (
                D(
                    "WeasyPrint",
                    "Gerar PDFs de fatura com WeasyPrint",
                    "Render invoice PDFs with WeasyPrint",
                    "reaproveita os templates HTML",
                    "it reuses the HTML templates",
                ),
                D(
                    "ReportLab",
                    "Trocar WeasyPrint por ReportLab no gerador de PDF",
                    "Switch the PDF engine from WeasyPrint to ReportLab",
                    "WeasyPrint exige libs nativas no container",
                    "WeasyPrint needs native libraries in the container",
                ),
            ),
        ),
        Chain(
            "money-type",
            "tipo para valores monetários",
            "money type",
            (
                D(
                    "float",
                    "Representar valores monetários como float",
                    "Represent money amounts as float",
                    "simplicidade no protótipo",
                    "prototype simplicity",
                ),
                D(
                    "Decimal",
                    "Usar Decimal com quantize para valores monetários",
                    "Use Decimal with quantize for money amounts",
                    "float gerou diferença de centavos nos totais",
                    "float caused cent differences in totals",
                ),
            ),
        ),
        Chain(
            "http-client",
            "cliente HTTP",
            "HTTP client",
            (
                D(
                    "requests",
                    "Usar requests como cliente HTTP",
                    "Use requests as the HTTP client",
                    "já é dependência transitiva",
                    "already a transitive dependency",
                ),
                D(
                    "httpx",
                    "Trocar requests por httpx como cliente HTTP",
                    "Replace requests with httpx as the HTTP client",
                    "suporte async e timeouts por fase",
                    "async support and per-phase timeouts",
                ),
            ),
        ),
        Chain(
            "invoice-numbering",
            "numeração de faturas",
            "invoice numbering",
            (
                D(
                    "per-tenant",
                    "Numeração sequencial de faturas por tenant",
                    "Sequential invoice numbering per tenant",
                    "exigência fiscal de sequência sem buracos",
                    "tax rules require gapless sequences",
                ),
            ),
            branch="feature/invoices",
        ),
        Chain(
            "tax-rounding",
            "arredondamento de impostos",
            "tax rounding",
            (
                D(
                    "half-even",
                    "Arredondar impostos com ROUND_HALF_EVEN por item",
                    "Round taxes with ROUND_HALF_EVEN per line item",
                    "evita viés acumulado nos totais",
                    "avoids accumulated bias in totals",
                ),
            ),
            branch="feature/tax-rules",
        ),
        Chain(
            "graphql-api",
            "API GraphQL",
            "GraphQL API",
            (
                D(
                    "graphql",
                    "Expor faturas via GraphQL",
                    "Expose invoices through GraphQL",
                    "facilitaria o painel do cliente",
                    "it would simplify the customer dashboard",
                ),
            ),
            retracted=True,
        ),
        Chain(
            "structured-logging",
            "logging estruturado",
            "structured logging",
            (
                D(
                    "structlog",
                    "Usar structlog para logging estruturado",
                    "Use structlog for structured logging",
                    "logs JSON com contexto de request",
                    "JSON logs with request context",
                ),
            ),
        ),
    ),
)

ORBIT = RepoSpec(
    name="orbit-mobile",
    prefix="orbit",
    stack="Kotlin/Android",
    branches=("main", "feature/offline-sync", "feature/dark-mode"),
    files=(
        "app/src/main/java/com/orbit/sync/SyncWorker.kt",
        "app/src/main/java/com/orbit/ui/HomeViewModel.kt",
        "app/src/main/java/com/orbit/data/OrbitDatabase.kt",
        "app/src/main/java/com/orbit/net/OrbitApi.kt",
        "app/build.gradle.kts",
        "app/src/test/java/com/orbit/sync/SyncWorkerTest.kt",
    ),
    commands=(
        "./gradlew testDebugUnitTest",
        "./gradlew lint",
        "./gradlew assembleRelease",
        "./gradlew :app:connectedAndroidTest",
    ),
    idents=("SyncWorker", "HomeViewModel", "OrbitDatabase", "OfflineQueue", "OrbitApi"),
    tasks=(
        ("corrigir crash ao girar a tela na home", "fix the crash when rotating the home screen"),
        ("adicionar retry exponencial no SyncWorker", "add exponential retry to SyncWorker"),
        ("reduzir o tempo de cold start do app", "reduce the app cold start time"),
        ("exibir estado offline na barra superior", "show the offline state in the top bar"),
        ("atualizar targetSdk para 35", "bump targetSdk to 35"),
    ),
    behaviors=(
        (
            "OfflineQueue.flushPending",
            "envia as operações pendentes em lotes de 50 quando a rede volta",
            "sends pending operations in batches of 50 once the network is back",
        ),
        (
            "SyncWorker.computeBackoff",
            "usa backoff exponencial com teto de 30 minutos",
            "uses exponential backoff capped at 30 minutes",
        ),
        (
            "HomeViewModel.uiState",
            "expõe um StateFlow com o último snapshot do feed",
            "exposes a StateFlow with the latest feed snapshot",
        ),
        (
            "OrbitDatabase.MIGRATION_4_5",
            "adiciona a coluna synced_at na tabela orbit_items",
            "adds the synced_at column to the orbit_items table",
        ),
        (
            "OrbitApi.fetchFeedPage",
            "pagina o feed por cursor opaco vindo do header X-Next-Cursor",
            "pages the feed with an opaque cursor from the X-Next-Cursor header",
        ),
        (
            "ThemeTokens.surfaceContainer",
            "mapeia a cor de superfície para o token surfaceContainerHigh",
            "maps the surface color to the surfaceContainerHigh token",
        ),
    ),
    chains=(
        Chain(
            "local-db",
            "banco local",
            "local database",
            (
                D(
                    "SQLite",
                    "Usar SQLite puro como banco local",
                    "Use plain SQLite as the local database",
                    "sem dependência extra",
                    "no extra dependency",
                ),
                D(
                    "Room",
                    "Migrar o banco local para Room",
                    "Move the local database to Room",
                    "migrações verificadas em compilação",
                    "compile-time checked migrations",
                ),
                D(
                    "SQLDelight",
                    "Trocar Room por SQLDelight no banco local",
                    "Replace Room with SQLDelight for the local database",
                    "SQL tipado e preparação para multiplataforma",
                    "typed SQL and multiplatform readiness",
                ),
            ),
        ),
        Chain(
            "di-framework",
            "injeção de dependência",
            "dependency injection",
            (
                D(
                    "Dagger",
                    "Usar Dagger para injeção de dependência",
                    "Use Dagger for dependency injection",
                    "já conhecido pelo time",
                    "the team already knows it",
                ),
                D(
                    "Hilt",
                    "Migrar a injeção de dependência de Dagger para Hilt",
                    "Migrate dependency injection from Dagger to Hilt",
                    "menos boilerplate e integração com ViewModel",
                    "less boilerplate and ViewModel integration",
                ),
            ),
        ),
        Chain(
            "image-loader",
            "carregador de imagens",
            "image loader",
            (
                D(
                    "Picasso",
                    "Usar Picasso como carregador de imagens",
                    "Use Picasso as the image loader",
                    "API simples",
                    "simple API",
                ),
                D(
                    "Glide",
                    "Trocar Picasso por Glide no carregador de imagens",
                    "Replace Picasso with Glide as the image loader",
                    "melhor cache de disco",
                    "better disk cache",
                ),
                D(
                    "Coil",
                    "Adotar Coil como carregador de imagens",
                    "Adopt Coil as the image loader",
                    "nativo em Kotlin com coroutines",
                    "Kotlin-first with coroutines",
                ),
            ),
        ),
        Chain(
            "sync-strategy",
            "estratégia de sincronização",
            "sync strategy",
            (
                D(
                    "polling",
                    "Sincronizar por polling a cada 15 minutos",
                    "Sync by polling every 15 minutes",
                    "implementação rápida",
                    "quick to implement",
                ),
                D(
                    "WorkManager",
                    "Sincronizar com WorkManager periódico e constraints de rede",
                    "Sync with periodic WorkManager jobs and network constraints",
                    "polling drenava bateria",
                    "polling drained the battery",
                ),
            ),
        ),
        Chain(
            "conflict-resolution",
            "resolução de conflitos",
            "conflict resolution",
            (
                D(
                    "lww-field",
                    "Resolver conflitos com last-write-wins por campo",
                    "Resolve conflicts with per-field last-write-wins",
                    "evita perder edições concorrentes",
                    "avoids losing concurrent edits",
                ),
            ),
            branch="feature/offline-sync",
        ),
        Chain(
            "theme-tokens",
            "tokens de tema",
            "theme tokens",
            (
                D(
                    "m3",
                    "Usar tokens de cor do Material 3 no tema escuro",
                    "Use Material 3 color tokens for the dark theme",
                    "contraste consistente",
                    "consistent contrast",
                ),
            ),
            branch="feature/dark-mode",
        ),
        Chain(
            "kmp-network",
            "módulo de rede multiplataforma",
            "multiplatform network module",
            (
                D(
                    "kmp",
                    "Usar Kotlin Multiplatform no módulo de rede",
                    "Use Kotlin Multiplatform for the network module",
                    "compartilhar com o app iOS",
                    "share it with the iOS app",
                ),
            ),
            retracted=True,
        ),
    ),
    lang="kotlin",
)
