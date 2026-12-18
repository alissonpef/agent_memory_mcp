"""Synthetic repository fixtures (ledger-cli, nimbus-infra)."""

from __future__ import annotations

from memkeep.eval.synthetic.content_models import Chain, D, RepoSpec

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
