"""Repository and branch resolution for search, ingest, and tool operations (PRD 5.7)."""

from __future__ import annotations

from memkeep.ingest.gitinfo import git_facts, repo_id_for_path, repo_id_for_remote
from memkeep.models.canonical import Repo
from memkeep.models.tools import MemkeepToolError
from memkeep.paths import normalize_path
from memkeep.store.repo import Store

CURRENT_BRANCH = "@current"
AMBIGUOUS_LIMIT = 10


def _ancestors(path_norm: str) -> list[str]:
    out = [path_norm]
    cur = path_norm
    while "/" in cur.strip("/"):
        cur = cur.rsplit("/", 1)[0]
        if not cur or cur.endswith(":"):
            break
        out.append(cur)
    return out


def repo_for_path(store: Store, path: str) -> str | None:
    """Resolve an indexed ``repo_id`` from a filesystem path via aliases or git metadata."""
    for i, prefix in enumerate(_ancestors(normalize_path(path))):
        rid = store.repo_for_alias(prefix)
        if rid and (i == 0 or rid.startswith("git:")):
            return rid
    facts = git_facts(path)
    if facts is not None:
        rid = (
            repo_id_for_remote(facts.remote) if facts.remote else repo_id_for_path(str(facts.root))
        )
        if store.get_repo(rid) is not None:
            return rid
    return None


def _missing(ref: str) -> Repo:
    raise MemkeepToolError("REPO_NOT_FOUND", f"repository not found: {ref}")


def _resolve_by_ref(store: Store, repo: str) -> Repo:
    found = store.get_repo(repo)
    if found is not None:
        return found
    named = store.repos_by_name(repo)
    if len(named) == 1:
        return named[0]
    git_named = [r for r in named if r.repo_id.startswith("git:")]
    if len(git_named) == 1:
        # path: twins of a git repo are aliases waiting for reconcile (D-021, D-028)
        return git_named[0]
    if len(named) > 1:
        raise MemkeepToolError(
            "REPO_AMBIGUOUS",
            f"{len(named)} repositories are named {repo!r}",
            [r.repo_id for r in named][:AMBIGUOUS_LIMIT],
        )
    rid = repo_for_path(store, repo)
    if rid:
        return store.get_repo(rid) or _missing(repo)
    return _missing(repo)


def _resolve_by_cwd(store: Store, cwd: str | None, fallback_cwd: str | None) -> Repo | None:
    if cwd:
        rid = repo_for_path(store, cwd)
        if rid is None:
            raise MemkeepToolError("REPO_NOT_FOUND", "no indexed repository contains this cwd")
        return store.get_repo(rid) or _missing(cwd)
    if fallback_cwd:
        rid = repo_for_path(store, fallback_cwd)
        if rid:
            return store.get_repo(rid)
    return None


def resolve_repo(
    store: Store, repo: str | None, cwd: str | None, fallback_cwd: str | None = None
) -> Repo:
    """``repo`` -> ``cwd`` -> the shim's cwd -> the only repo -> ``REPO_AMBIGUOUS`` (PRD 5.7)."""
    if repo:
        return _resolve_by_ref(store, repo)
    resolved = _resolve_by_cwd(store, cwd, fallback_cwd)
    if resolved is not None:
        return resolved
    repos = store.list_repos()
    if len(repos) == 1:
        return repos[0]
    if not repos:
        raise MemkeepToolError("REPO_NOT_FOUND", "the index has no repositories yet")
    raise MemkeepToolError(
        "REPO_AMBIGUOUS",
        "pass repo or cwd",
        [f"{r.name} ({r.repo_id})" for r in repos][:AMBIGUOUS_LIMIT],
    )


def resolve_branch(branch: str | None, cwd: str | None) -> tuple[str | None, list[str]]:
    """Expand ``@current`` using the git branch at ``cwd`` when available."""
    if branch != CURRENT_BRANCH:
        return branch, []
    facts = git_facts(cwd) if cwd else None
    if facts and facts.branch:
        return facts.branch, []
    return None, [
        "branch_unresolved: @current needs a cwd inside a git checkout; searching all branches"
    ]
