"""Synthetic repository fixtures (pixel-web, sigma-ml)."""

from __future__ import annotations

from memkeep.eval.synthetic.content_models import Chain, D, RepoSpec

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
