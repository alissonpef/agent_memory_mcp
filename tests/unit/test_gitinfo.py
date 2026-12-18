from __future__ import annotations

from pathlib import Path

import pytest

from memkeep.ingest.gitinfo import (
    GitFacts,
    RepoResolver,
    SessionHints,
    gemini_project_hash,
    git_facts,
    repo_id_for_path,
    repo_id_for_remote,
    repo_name_from_remote,
    sanitize_remote,
)
from memkeep.paths import normalize_path
from memkeep.store.db import Database
from memkeep.store.repo import Store


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(Database(tmp_path / "db" / "memkeep.db"))


def _no_git(_: str) -> GitFacts | None:
    return None


def test_remote_url_credentials_stripped() -> None:
    assert sanitize_remote("https://u:p@github.com/x/y.git") == "https://github.com/x/y"
    assert sanitize_remote("https://ghp_token@github.com/x/y") == "https://github.com/x/y"
    assert sanitize_remote("ssh://git@github.com/x/y.git") == "https://github.com/x/y"
    assert sanitize_remote("git@github.com:x/y.git") == "https://github.com/x/y"
    assert sanitize_remote("https://GitHub.com/x/y/") == "https://github.com/x/y"
    ids = {
        repo_id_for_remote(u)
        for u in (
            "https://u:p@github.com/x/y.git",
            "git@github.com:x/y.git",
            "ssh://git@github.com/x/y",
        )
    }
    assert len(ids) == 1
    assert ids.pop().startswith("git:")
    assert repo_name_from_remote("git@github.com:acme-org/acme-billing.git") == "acme-billing"


def test_windows_path_alias_casefold(store: Store) -> None:
    a = normalize_path("C:\\Users\\Dev\\Work\\Acme-Billing\\")
    b = normalize_path("c:/users/dev/work/acme-billing")
    assert a == b == "c:/users/dev/work/acme-billing"
    assert repo_id_for_path("C:\\Users\\Dev\\Work\\Acme-Billing") == repo_id_for_path(b)

    resolver = RepoResolver(store, facts=_no_git)
    r1 = resolver.resolve(cwd="C:\\Users\\Dev\\Work\\Acme-Billing")
    r2 = resolver.resolve(cwd="c:/users/dev/work/acme-billing/")
    assert r1.repo_id == r2.repo_id
    assert store.repo_for_alias("c:/users/dev/work/acme-billing") == r1.repo_id
    assert len(store.list_repos()) == 1


def test_posix_paths_keep_case_off_windows() -> None:
    assert normalize_path("/home/Dev/x/") == normalize_path("/home/Dev/x")


def _make_repo(
    root: Path, *, remote: str | None, branch: str = "main", packed: bool = False
) -> None:
    git = root / ".git"
    (git / "refs" / "heads").mkdir(parents=True)
    (git / "HEAD").write_text(f"ref: refs/heads/{branch}\n", encoding="utf-8")
    sha = "a" * 40
    if packed:
        (git / "packed-refs").write_text(
            f"# pack-refs\n{sha} refs/heads/{branch}\n", encoding="utf-8"
        )
    else:
        ref = git / "refs" / "heads" / branch
        ref.parent.mkdir(parents=True, exist_ok=True)
        ref.write_text(sha + "\n", encoding="utf-8")
    cfg = (
        '[core]\n\tbare = false\n[remote "upstream"]\n\turl = https://example.com/other/repo.git\n'
    )
    if remote:
        cfg += (
            f'[remote "origin"]\n\turl = {remote}\n\tfetch = +refs/heads/*:refs/remotes/origin/*\n'
        )
    (git / "config").write_text(cfg, encoding="utf-8")


def test_git_facts_reads_head_and_sanitized_origin(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    _make_repo(
        root, remote="https://user:pw@github.com/acme/proj.git", branch="feature/x", packed=True
    )
    sub = root / "src" / "pkg"
    sub.mkdir(parents=True)
    facts = git_facts(sub)
    assert facts is not None
    assert facts.root == root.resolve()
    assert facts.branch == "feature/x"
    assert facts.commit == "a" * 40
    assert facts.remote == "https://github.com/acme/proj"


def test_git_facts_worktree_file(tmp_path: Path) -> None:
    main = tmp_path / "main"
    _make_repo(main, remote="git@github.com:acme/proj.git")
    wt_git = main / ".git" / "worktrees" / "wt"
    wt_git.mkdir(parents=True)
    (wt_git / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (wt_git / "commondir").write_text("../..\n", encoding="utf-8")
    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / ".git").write_text(f"gitdir: {wt_git}\n", encoding="utf-8")
    facts = git_facts(wt)
    assert facts is not None
    assert facts.branch == "main"
    assert facts.commit == "a" * 40
    assert facts.remote == "https://github.com/acme/proj"


def test_git_facts_missing_dir_is_none(tmp_path: Path) -> None:
    assert git_facts(tmp_path / "does-not-exist") is None
    assert git_facts("/home/dev/work/not-here") is None


def test_resolver_local_repo_infers_branch(store: Store, tmp_path: Path) -> None:
    root = tmp_path / "proj"
    _make_repo(root, remote="https://github.com/acme/proj.git", branch="dev")
    res = RepoResolver(store).resolve(cwd=str(root))
    assert res.repo_id == repo_id_for_remote("https://github.com/acme/proj")
    assert (res.branch, res.branch_source) == ("dev", "git_head_at_ingest")
    native = RepoResolver(store).resolve(cwd=str(root), branch="main", branch_source="native")
    assert (native.branch, native.branch_source) == ("main", "native")
    repo = store.get_repo(res.repo_id)
    assert repo is not None and repo.name == "proj"
    assert repo.is_confidential is True and repo.allow_cloud_llm is False


def test_resolver_git_claims_path_alias_and_merges(store: Store) -> None:
    resolver = RepoResolver(store, facts=_no_git)
    path_res = resolver.resolve(cwd="/home/dev/work/acme-billing")
    assert path_res.repo_id is not None and path_res.repo_id.startswith("path:")
    git_res = resolver.resolve(
        cwd="/home/dev/work/acme-billing", remote="git@github.com:acme-org/acme-billing.git"
    )
    assert git_res.repo_id is not None and git_res.repo_id.startswith("git:")
    assert store.get_repo(path_res.repo_id) is None
    assert resolver.resolve(cwd="/home/dev/work/acme-billing").repo_id == git_res.repo_id
    # a subdirectory of a git repo resolves to it
    assert resolver.resolve(cwd="/home/dev/work/acme-billing/src").repo_id == git_res.repo_id


def test_resolver_home_dir_does_not_capture_subpaths(store: Store) -> None:
    resolver = RepoResolver(store, facts=_no_git)
    home = resolver.resolve(cwd="/home/dev").repo_id
    other = resolver.resolve(cwd="/home/dev/scratch").repo_id
    assert home != other


def test_reconcile_merges_orphan_path_repo_by_unique_name(store: Store) -> None:
    resolver = RepoResolver(store, facts=_no_git)
    win = resolver.resolve(cwd="C:\\Users\\dev\\work\\acme-billing").repo_id
    resolver.resolve(
        cwd="/home/dev/work/acme-billing", remote="https://github.com/acme-org/acme-billing"
    )
    lonely = resolver.resolve(cwd="/home/dev/work/lonely").repo_id
    assert win is not None and win.startswith("path:")
    assert resolver.reconcile() == 1
    git_id = repo_id_for_remote("https://github.com/acme-org/acme-billing")
    assert store.get_repo(win) is None
    assert store.repo_for_alias(normalize_path("C:\\Users\\dev\\work\\acme-billing")) == git_id
    assert store.get_repo(lonely or "") is not None


def test_reconcile_skips_ambiguous_names(store: Store) -> None:
    resolver = RepoResolver(store, facts=_no_git)
    orphan = resolver.resolve(cwd="/old/box/api").repo_id
    resolver.resolve(cwd="/a/api", remote="https://github.com/one/api")
    resolver.resolve(cwd="/b/api", remote="https://github.com/two/api")
    assert resolver.reconcile() == 0
    assert store.get_repo(orphan or "") is not None


def test_reconcile_keeps_existing_local_path_repo(store: Store, tmp_path: Path) -> None:
    local = tmp_path / "api"
    local.mkdir()
    resolver = RepoResolver(store, facts=_no_git)
    rid = resolver.resolve(cwd=str(local)).repo_id
    resolver.resolve(cwd="/x/api", remote="https://github.com/one/api")
    assert resolver.reconcile() == 0
    assert store.get_repo(rid or "") is not None


def test_gemini_project_hash_maps_to_known_path(store: Store) -> None:
    resolver = RepoResolver(store, facts=_no_git)
    git_id = resolver.resolve(
        cwd="/home/dev/work/pixel-web", remote="https://github.com/acme-org/pixel-web"
    ).repo_id
    res = resolver.resolve(
        cwd=None, hints=SessionHints(project_hash=gemini_project_hash("/home/dev/work/pixel-web"))
    )
    assert res.repo_id == git_id
    assert resolver.resolve(cwd=None, hints=SessionHints(project_hash="0" * 64)).repo_id is None
