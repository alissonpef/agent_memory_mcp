"""Static content for the synthetic dataset generator (repos, vocabulary, decision chains).

Everything here is fictional. Kept apart from gen_synthetic.py so the generator logic stays
readable. Each decision chain item: (title, statement, rationale) per language.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class DecisionItem:
    option: str
    title_pt: str
    title_en: str
    rationale_pt: str
    rationale_en: str


@dataclass(frozen=True)
class Chain:
    topic: str
    desc_pt: str  # e.g. "banco vetorial"
    desc_en: str
    items: tuple[DecisionItem, ...]
    branch: str | None = None
    retracted: bool = False


@dataclass(frozen=True)
class RepoSpec:
    name: str
    prefix: str
    stack: str
    branches: tuple[str, ...]
    files: tuple[str, ...]
    commands: tuple[str, ...]
    idents: tuple[str, ...]
    tasks: tuple[tuple[str, str], ...]
    behaviors: tuple[tuple[str, str, str], ...]  # (ident, pt, en)
    chains: tuple[Chain, ...] = field(default_factory=tuple)
    lang: str = "python"


def D(option: str, tpt: str, ten: str, rpt: str, ren: str) -> DecisionItem:
    return DecisionItem(option, tpt, ten, rpt, ren)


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

LEDGER = RepoSpec(
    name="ledger-cli",
    prefix="ledger",
    stack="Rust",
    branches=("main", "feature/csv-import", "feature/budget"),
    files=(
        "src/main.rs",
        "src/parser/journal.rs",
        "src/report/balance.rs",
        "src/amount.rs",
        "Cargo.toml",
        "tests/balance_test.rs",
    ),
    commands=(
        "cargo test",
        "cargo clippy -- -D warnings",
        "cargo build --release",
        "cargo fmt --check",
    ),
    idents=("JournalParser", "BalanceReport", "Amount", "Posting", "CsvImporter"),
    tasks=(
        ("suportar comentários inline no journal", "support inline comments in the journal"),
        ("ordenar o relatório de saldo por conta", "sort the balance report by account"),
        ("tratar datas com barra no parser", "handle slash dates in the parser"),
        ("melhorar mensagens de erro de parse", "improve parse error messages"),
        ("adicionar subcomando de orçamento", "add a budget subcommand"),
    ),
    behaviors=(
        (
            "JournalParser::parse_posting",
            "aceita valores com vírgula decimal e separador de milhar",
            "accepts decimal commas and thousands separators",
        ),
        (
            "BalanceReport::render_tree",
            "agrupa contas por prefixo separado por dois pontos",
            "groups accounts by colon-separated prefix",
        ),
        (
            "Amount::checked_add",
            "retorna erro ao somar moedas diferentes",
            "returns an error when adding different commodities",
        ),
        (
            "CsvImporter::map_columns",
            "lê o mapeamento de colunas do arquivo rules.toml",
            "reads the column mapping from rules.toml",
        ),
        (
            "BudgetPeriod::from_str",
            "interpreta períodos como 2026-11 ou Q4-2026",
            "parses periods such as 2026-11 or Q4-2026",
        ),
        (
            "parse_date_lenient",
            "aceita AAAA/MM/DD e DD/MM/AAAA",
            "accepts YYYY/MM/DD and DD/MM/YYYY",
        ),
    ),
    chains=(
        Chain(
            "cli-parser",
            "parser de argumentos",
            "argument parser",
            (
                D(
                    "structopt",
                    "Usar structopt para o parser de argumentos",
                    "Use structopt as the argument parser",
                    "derive simples",
                    "simple derive",
                ),
                D(
                    "clap4",
                    "Migrar o parser de argumentos para clap v4",
                    "Move the argument parser to clap v4",
                    "structopt foi incorporado ao clap",
                    "structopt was merged into clap",
                ),
            ),
        ),
        Chain(
            "decimal-lib",
            "biblioteca decimal",
            "decimal library",
            (
                D(
                    "f64",
                    "Usar f64 para valores",
                    "Use f64 for amounts",
                    "rápido de implementar",
                    "fast to implement",
                ),
                D(
                    "rust_decimal",
                    "Usar rust_decimal como biblioteca decimal",
                    "Use rust_decimal as the decimal library",
                    "f64 errava centavos em saldos longos",
                    "f64 drifted cents on long balances",
                ),
            ),
        ),
        Chain(
            "error-handling",
            "tratamento de erros",
            "error handling",
            (
                D(
                    "boxdyn",
                    "Tratar erros com Box<dyn Error>",
                    "Handle errors with Box<dyn Error>",
                    "mínimo de dependências",
                    "minimal dependencies",
                ),
                D(
                    "anyhow",
                    "Adotar anyhow no tratamento de erros",
                    "Adopt anyhow for error handling",
                    "contexto nas mensagens",
                    "context in messages",
                ),
                D(
                    "thiserror",
                    "Usar thiserror na biblioteca e anyhow só no binário",
                    "Use thiserror in the library and anyhow only in the binary",
                    "erros tipados para quem usa a lib",
                    "typed errors for library users",
                ),
            ),
        ),
        Chain(
            "config-format",
            "formato de configuração",
            "config format",
            (
                D(
                    "yaml",
                    "Usar YAML no arquivo de configuração",
                    "Use YAML for the config file",
                    "familiar para usuários",
                    "familiar to users",
                ),
                D(
                    "toml",
                    "Trocar YAML por TOML no formato de configuração",
                    "Switch the config format from YAML to TOML",
                    "ecossistema Rust e menos ambiguidades",
                    "Rust ecosystem fit and fewer ambiguities",
                ),
            ),
        ),
        Chain(
            "csv-crate",
            "importação de CSV",
            "CSV import",
            (
                D(
                    "csv-serde",
                    "Importar CSV com a crate csv e serde",
                    "Import CSV with the csv crate and serde",
                    "desserialização tipada",
                    "typed deserialization",
                ),
            ),
            branch="feature/csv-import",
        ),
        Chain(
            "budget-period",
            "período de orçamento",
            "budget period",
            (
                D(
                    "monthly",
                    "Orçamento por período mensal fechado",
                    "Budget by closed monthly periods",
                    "bate com o fechamento contábil",
                    "matches the accounting close",
                ),
            ),
            branch="feature/budget",
        ),
        Chain(
            "hledger-compat",
            "compatibilidade com hledger",
            "hledger compatibility",
            (
                D(
                    "hledger",
                    "Suportar o formato hledger completo",
                    "Support the full hledger format",
                    "atrair usuários do hledger",
                    "attract hledger users",
                ),
            ),
            retracted=True,
        ),
        Chain(
            "logging-crate",
            "crate de logging",
            "logging crate",
            (
                D(
                    "tracing",
                    "Usar a crate tracing para logs",
                    "Use the tracing crate for logs",
                    "spans e níveis configuráveis",
                    "spans and configurable levels",
                ),
            ),
        ),
    ),
    lang="rust",
)

NIMBUS = RepoSpec(
    name="nimbus-infra",
    prefix="nimbus",
    stack="Terraform",
    branches=("main", "feature/eks-migration"),
    files=(
        "modules/vpc/main.tf",
        "modules/rds/variables.tf",
        "envs/prod/main.tf",
        "envs/staging/main.tf",
        ".github/workflows/plan.yml",
        "modules/eks/main.tf",
    ),
    commands=(
        "terraform plan -out tfplan",
        "terraform validate",
        "tflint --recursive",
        "terraform fmt -check",
    ),
    idents=("module.vpc", "aws_db_instance.primary", "var.rds_instance_class", "module.eks"),
    tasks=(
        ("separar sub-redes privadas por zona", "split private subnets per availability zone"),
        ("habilitar backups automáticos do banco", "enable automated database backups"),
        ("adicionar job de plan no PR", "add a plan job on pull requests"),
        ("restringir o security group do bastion", "restrict the bastion security group"),
        ("criar ambiente de staging", "create the staging environment"),
    ),
    behaviors=(
        (
            "module.vpc.private_subnet_cidrs",
            "reserva blocos /20 por zona a partir de 10.40.0.0/16",
            "reserves /20 blocks per zone from 10.40.0.0/16",
        ),
        (
            "aws_db_instance.primary.backup_window",
            "agenda o backup entre 03:00 e 04:00 UTC",
            "schedules backups between 03:00 and 04:00 UTC",
        ),
        (
            "var.rds_instance_class",
            "usa db.r6g.large em produção e db.t4g.medium em staging",
            "uses db.r6g.large in production and db.t4g.medium in staging",
        ),
        (
            "module.eks.node_groups",
            "cria dois node groups spot e on-demand com taints",
            "creates spot and on-demand node groups with taints",
        ),
        (
            "plan_on_pr_workflow",
            "comenta o plan no PR usando o artefato tfplan",
            "comments the plan on the PR using the tfplan artifact",
        ),
        (
            "bastion_ingress_cidrs",
            "libera SSH só a partir do IP da VPN corporativa",
            "only allows SSH from the corporate VPN address",
        ),
    ),
    chains=(
        Chain(
            "tf-state",
            "backend de estado",
            "state backend",
            (
                D(
                    "local",
                    "Manter o estado do Terraform local",
                    "Keep Terraform state local",
                    "início do projeto",
                    "project bootstrap",
                ),
                D(
                    "s3-dynamo",
                    "Usar S3 com lock no DynamoDB como backend de estado",
                    "Use S3 with DynamoDB locking as the state backend",
                    "estado compartilhado pelo time",
                    "shared state for the team",
                ),
                D(
                    "s3-native",
                    "Usar S3 com lockfile nativo como backend de estado",
                    "Use S3 with native lockfiles as the state backend",
                    "dispensa a tabela DynamoDB",
                    "removes the DynamoDB table",
                ),
            ),
        ),
        Chain(
            "db-engine",
            "motor do banco",
            "database engine",
            (
                D(
                    "rds-mysql",
                    "Usar RDS MySQL como motor do banco",
                    "Use RDS MySQL as the database engine",
                    "legado da aplicação",
                    "application legacy",
                ),
                D(
                    "aurora-pg",
                    "Migrar o motor do banco para Aurora PostgreSQL",
                    "Migrate the database engine to Aurora PostgreSQL",
                    "extensões e réplicas de leitura",
                    "extensions and read replicas",
                ),
            ),
        ),
        Chain(
            "ci-runner",
            "runner de CI",
            "CI runner",
            (
                D(
                    "jenkins",
                    "Rodar o plan no Jenkins",
                    "Run the plan on Jenkins",
                    "infra existente",
                    "existing infrastructure",
                ),
                D(
                    "gha",
                    "Trocar Jenkins por GitHub Actions como runner de CI",
                    "Replace Jenkins with GitHub Actions as the CI runner",
                    "OIDC sem chaves estáticas",
                    "OIDC without static keys",
                ),
            ),
        ),
        Chain(
            "secrets-store",
            "cofre de segredos",
            "secrets store",
            (
                D(
                    "envvars",
                    "Passar segredos por variáveis de ambiente",
                    "Pass secrets through environment variables",
                    "simples",
                    "simple",
                ),
                D(
                    "ssm",
                    "Guardar segredos no SSM Parameter Store",
                    "Store secrets in SSM Parameter Store",
                    "criptografia com KMS",
                    "KMS encryption",
                ),
                D(
                    "secrets-manager",
                    "Migrar o cofre de segredos para o Secrets Manager",
                    "Move the secrets store to Secrets Manager",
                    "rotação automática",
                    "automatic rotation",
                ),
                D(
                    "vault",
                    "Adotar HashiCorp Vault como cofre de segredos",
                    "Adopt HashiCorp Vault as the secrets store",
                    "segredos dinâmicos para o banco",
                    "dynamic database credentials",
                ),
            ),
        ),
        Chain(
            "k8s-ingress",
            "controlador de ingress",
            "ingress controller",
            (
                D(
                    "ingress-nginx",
                    "Usar ingress-nginx no cluster EKS",
                    "Use ingress-nginx on the EKS cluster",
                    "time já opera nginx",
                    "the team already runs nginx",
                ),
            ),
            branch="feature/eks-migration",
        ),
        Chain(
            "iac-tool",
            "ferramenta de IaC",
            "IaC tool",
            (
                D(
                    "pulumi",
                    "Usar Pulumi em vez de Terraform",
                    "Use Pulumi instead of Terraform",
                    "código em TypeScript",
                    "TypeScript code",
                ),
            ),
            retracted=True,
        ),
        Chain(
            "resource-tagging",
            "padrão de tags",
            "tagging standard",
            (
                D(
                    "owner-cc",
                    "Exigir tags owner e cost-center em todos os recursos",
                    "Require owner and cost-center tags on every resource",
                    "rateio de custos",
                    "cost allocation",
                ),
            ),
        ),
    ),
    lang="hcl",
)

PIXEL = RepoSpec(
    name="pixel-web",
    prefix="pixel",
    stack="TypeScript/React",
    branches=("main", "feature/infinite-scroll", "feature/a11y"),
    files=(
        "src/components/ImageGrid.tsx",
        "src/hooks/useLazyLoad.ts",
        "src/api/client.ts",
        "src/store/gallery.ts",
        "package.json",
        "vite.config.ts",
        "src/components/ImageGrid.test.tsx",
    ),
    commands=("npm test -- --run", "npm run lint", "npx tsc --noEmit", "npm run build"),
    idents=("ImageGrid", "useLazyLoad", "fetchThumbnails", "galleryStore", "ApiClient"),
    tasks=(
        ("corrigir layout quebrado no Safari", "fix the broken layout on Safari"),
        ("adicionar skeleton enquanto as imagens carregam", "add a skeleton while images load"),
        ("reduzir o bundle inicial", "reduce the initial bundle"),
        ("tratar erro 429 da API de thumbnails", "handle HTTP 429 from the thumbnails API"),
        ("adicionar navegação por teclado na galeria", "add keyboard navigation to the gallery"),
    ),
    behaviors=(
        (
            "useLazyLoad",
            "usa IntersectionObserver com rootMargin de 200px",
            "uses IntersectionObserver with a 200px rootMargin",
        ),
        (
            "fetchThumbnails",
            "reenvia com backoff ao receber 429 e respeita Retry-After",
            "retries with backoff on 429 and honors Retry-After",
        ),
        (
            "ImageGrid.columnCount",
            "calcula colunas por breakpoint de 320px",
            "computes columns per 320px breakpoint",
        ),
        (
            "galleryStore.selectVisible",
            "memoiza a lista visível com shallow compare",
            "memoizes the visible list with shallow compare",
        ),
        (
            "ApiClient.withAuth",
            "injeta o header Authorization a partir do cookie de sessão",
            "injects the Authorization header from the session cookie",
        ),
        (
            "useCursorPagination",
            "guarda o cursor da próxima página no estado da URL",
            "keeps the next page cursor in the URL state",
        ),
    ),
    chains=(
        Chain(
            "state-mgmt",
            "gerenciamento de estado",
            "state management",
            (
                D(
                    "redux",
                    "Usar Redux para gerenciamento de estado",
                    "Use Redux for state management",
                    "devtools maduros",
                    "mature devtools",
                ),
                D(
                    "zustand",
                    "Trocar Redux por Zustand no gerenciamento de estado",
                    "Replace Redux with Zustand for state management",
                    "menos boilerplate",
                    "less boilerplate",
                ),
            ),
        ),
        Chain(
            "bundler",
            "bundler",
            "bundler",
            (
                D(
                    "webpack",
                    "Usar webpack como bundler",
                    "Use webpack as the bundler",
                    "configuração herdada",
                    "inherited configuration",
                ),
                D(
                    "vite",
                    "Migrar o bundler de webpack para Vite",
                    "Move the bundler from webpack to Vite",
                    "dev server muito mais rápido",
                    "much faster dev server",
                ),
            ),
        ),
        Chain(
            "test-runner",
            "executor de testes",
            "test runner",
            (
                D(
                    "jest",
                    "Usar Jest como executor de testes",
                    "Use Jest as the test runner",
                    "padrão do create-react-app",
                    "create-react-app default",
                ),
                D(
                    "vitest",
                    "Trocar Jest por Vitest como executor de testes",
                    "Replace Jest with Vitest as the test runner",
                    "compartilha a config do Vite",
                    "shares the Vite config",
                ),
            ),
        ),
        Chain(
            "css-approach",
            "estratégia de CSS",
            "CSS approach",
            (
                D(
                    "sass",
                    "Estilizar com Sass global",
                    "Style with global Sass",
                    "time conhece",
                    "the team knows it",
                ),
                D(
                    "css-modules",
                    "Migrar a estratégia de CSS para CSS Modules",
                    "Move the CSS approach to CSS Modules",
                    "escopo por componente",
                    "per-component scope",
                ),
                D(
                    "tailwind",
                    "Adotar Tailwind como estratégia de CSS",
                    "Adopt Tailwind as the CSS approach",
                    "velocidade no protótipo",
                    "prototype speed",
                ),
                D(
                    "vanilla-extract",
                    "Trocar Tailwind por vanilla-extract na estratégia de CSS",
                    "Replace Tailwind with vanilla-extract as the CSS approach",
                    "tipagem dos tokens de design",
                    "typed design tokens",
                ),
            ),
        ),
        Chain(
            "pagination",
            "paginação",
            "pagination",
            (
                D(
                    "cursor",
                    "Paginar a galeria por cursor",
                    "Paginate the gallery with cursors",
                    "estável com inserções",
                    "stable under inserts",
                ),
            ),
            branch="feature/infinite-scroll",
        ),
        Chain(
            "i18n-lib",
            "biblioteca de i18n",
            "i18n library",
            (
                D(
                    "i18next",
                    "Usar i18next para internacionalização",
                    "Use i18next for internationalization",
                    "plurais e lazy loading de idiomas",
                    "plurals and lazy-loaded locales",
                ),
            ),
        ),
    ),
    lang="typescript",
)

SIGMA = RepoSpec(
    name="sigma-ml",
    prefix="sigma",
    stack="PyTorch",
    branches=("main", "feature/distributed", "feature/eval-suite"),
    files=(
        "sigma/train.py",
        "sigma/models/encoder.py",
        "sigma/data/loader.py",
        "sigma/eval/metrics.py",
        "configs/base.yaml",
        "pyproject.toml",
        "tests/test_loader.py",
    ),
    commands=(
        "python -m sigma.train --config configs/base.yaml",
        "pytest tests -q",
        "python -m sigma.eval --split val",
        "torchrun --nproc_per_node=2 -m sigma.train",
    ),
    idents=("ContrastiveEncoder", "build_dataloader", "cosine_warmup_schedule", "EvalSuite"),
    tasks=(
        ("corrigir vazamento de memória no dataloader", "fix the memory leak in the dataloader"),
        ("adicionar early stopping", "add early stopping"),
        ("logar métricas de validação por época", "log validation metrics per epoch"),
        ("reduzir o tempo de checkpoint", "speed up checkpointing"),
        ("suportar gradient accumulation", "support gradient accumulation"),
    ),
    behaviors=(
        (
            "cosine_warmup_schedule",
            "faz warmup linear por 500 passos e decai em cosseno",
            "does a 500-step linear warmup then cosine decay",
        ),
        (
            "ContrastiveEncoder.temperature",
            "aprende a temperatura com clamp mínimo de 0.01",
            "learns the temperature with a 0.01 lower clamp",
        ),
        (
            "build_dataloader",
            "usa persistent_workers e pin_memory quando há GPU",
            "uses persistent_workers and pin_memory when a GPU is present",
        ),
        (
            "EvalSuite.ndcg_at_k",
            "calcula nDCG com ganho binário e corte em k",
            "computes binary-gain nDCG cut at k",
        ),
        (
            "save_checkpoint_async",
            "grava checkpoints numa thread separada com safetensors",
            "writes checkpoints on a background thread with safetensors",
        ),
        (
            "GradAccumulator.step",
            "acumula gradientes por 8 micro-batches antes do optimizer.step",
            "accumulates gradients over 8 micro-batches before optimizer.step",
        ),
    ),
    chains=(
        Chain(
            "experiment-tracking",
            "rastreamento de experimentos",
            "experiment tracking",
            (
                D(
                    "tensorboard",
                    "Rastrear experimentos com TensorBoard",
                    "Track experiments with TensorBoard",
                    "já vem com o PyTorch",
                    "ships with PyTorch",
                ),
                D(
                    "mlflow",
                    "Migrar o rastreamento de experimentos para MLflow",
                    "Move experiment tracking to MLflow",
                    "comparação de runs e registro de modelos",
                    "run comparison and model registry",
                ),
            ),
        ),
        Chain(
            "data-format",
            "formato dos dados",
            "data format",
            (
                D(
                    "csv",
                    "Guardar o dataset em CSV",
                    "Store the dataset as CSV",
                    "fácil de inspecionar",
                    "easy to inspect",
                ),
                D(
                    "parquet",
                    "Converter o formato dos dados para Parquet",
                    "Convert the data format to Parquet",
                    "leitura colunar e compressão",
                    "columnar reads and compression",
                ),
                D(
                    "webdataset",
                    "Usar WebDataset em shards tar como formato dos dados",
                    "Use WebDataset tar shards as the data format",
                    "streaming para treino distribuído",
                    "streaming for distributed training",
                ),
            ),
        ),
        Chain(
            "lr-schedule",
            "agenda de learning rate",
            "learning rate schedule",
            (
                D(
                    "step",
                    "Usar step decay na agenda de learning rate",
                    "Use step decay for the learning rate schedule",
                    "baseline simples",
                    "simple baseline",
                ),
                D(
                    "cosine",
                    "Trocar a agenda de learning rate para cosine com warmup",
                    "Switch the learning rate schedule to cosine with warmup",
                    "convergência mais estável",
                    "more stable convergence",
                ),
            ),
        ),
        Chain(
            "mixed-precision",
            "precisão mista",
            "mixed precision",
            (
                D(
                    "fp32",
                    "Treinar em fp32",
                    "Train in fp32",
                    "evitar instabilidade",
                    "avoid instability",
                ),
                D(
                    "fp16",
                    "Usar precisão mista fp16 com GradScaler",
                    "Use fp16 mixed precision with GradScaler",
                    "metade da memória",
                    "half the memory",
                ),
                D(
                    "bf16",
                    "Trocar a precisão mista para bf16",
                    "Switch mixed precision to bf16",
                    "sem overflow e sem GradScaler",
                    "no overflow and no GradScaler",
                ),
            ),
        ),
        Chain(
            "dist-backend",
            "backend distribuído",
            "distributed backend",
            (
                D(
                    "ddp-nccl",
                    "Treino distribuído com DDP e backend NCCL",
                    "Distributed training with DDP and the NCCL backend",
                    "padrão para multi-GPU",
                    "standard for multi-GPU",
                ),
            ),
            branch="feature/distributed",
        ),
        Chain(
            "eval-metric",
            "métrica principal de avaliação",
            "primary eval metric",
            (
                D(
                    "ndcg10",
                    "Usar nDCG@10 como métrica principal de avaliação",
                    "Use nDCG@10 as the primary eval metric",
                    "considera a ordem do ranking",
                    "accounts for ranking order",
                ),
            ),
            branch="feature/eval-suite",
        ),
        Chain(
            "framework",
            "framework de treino",
            "training framework",
            (
                D(
                    "jax",
                    "Usar JAX no lugar do PyTorch",
                    "Use JAX instead of PyTorch",
                    "compilação XLA",
                    "XLA compilation",
                ),
            ),
            retracted=True,
        ),
    ),
    lang="python",
)

REPOS: tuple[RepoSpec, ...] = (ACME, ORBIT, LEDGER, NIMBUS, PIXEL, SIGMA)

ABSTENTION_QUERIES: tuple[tuple[str, str, str], ...] = (
    ("ledger-cli", "pt", "qual a política de cache do Redis no ledger-cli?"),
    ("pixel-web", "en", "which Kafka topic does pixel-web consume?"),
    ("orbit-mobile", "pt", "como o orbit-mobile integra com o Salesforce?"),
    ("sigma-ml", "en", "what is the Elasticsearch shard count in sigma-ml?"),
    ("acme-billing", "pt", "qual o tamanho do cluster Cassandra do acme-billing?"),
    ("nimbus-infra", "en", "which Heroku dyno type does nimbus-infra use?"),
    ("ledger-cli", "en", "how does ledger-cli render GraphQL subscriptions?"),
    ("pixel-web", "pt", "qual versão do Angular o pixel-web usa?"),
    ("orbit-mobile", "en", "what Flutter plugin handles payments in orbit-mobile?"),
    ("sigma-ml", "pt", "qual o tempo de resposta do endpoint SOAP do sigma-ml?"),
    ("acme-billing", "en", "which COBOL batch job exports invoices in acme-billing?"),
    ("nimbus-infra", "pt", "quantos servidores mainframe o nimbus-infra provisiona?"),
    ("ledger-cli", "pt", "qual o template de e-mail de boas-vindas do ledger-cli?"),
    ("pixel-web", "en", "which Unity shader renders thumbnails in pixel-web?"),
    ("sigma-ml", "en", "how many Spark executors does sigma-ml request?"),
)

WEB_NOTES: tuple[str, ...] = (
    "Resultado da busca: documentação oficial recomenda fixar a versão menor.",
    "Search result: the changelog lists a breaking change in the latest major.",
)
