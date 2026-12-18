"""Static content for the synthetic dataset generator."""

from __future__ import annotations

from memkeep.eval.synthetic.content_models import Chain, D, DecisionItem, RepoSpec
from memkeep.eval.synthetic.content_repos_a import ACME, ORBIT
from memkeep.eval.synthetic.content_repos_b import LEDGER, NIMBUS
from memkeep.eval.synthetic.content_repos_c import PIXEL, SIGMA

__all__ = [
    "ABSTENTION_QUERIES",
    "ACME",
    "LEDGER",
    "NIMBUS",
    "ORBIT",
    "PIXEL",
    "REPOS",
    "SIGMA",
    "WEB_NOTES",
    "Chain",
    "D",
    "DecisionItem",
    "RepoSpec",
]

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
