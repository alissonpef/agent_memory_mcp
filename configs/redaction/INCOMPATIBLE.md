# Gitleaks rules not vendored

Upstream commit: `5f6ec56cfa6f8c67648d863582c7ae2f206d5c1c`. Vendored: 221 rules. Omitted: 1.

| rule id | reason |
|---|---|
| `pkcs12-file` | path-only rule (no content regex) |

Coverage for formats whose upstream rule was omitted, or whose upstream rule needs
context we do not have, is provided by `custom_rules.toml`.
