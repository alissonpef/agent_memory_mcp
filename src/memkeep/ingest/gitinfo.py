"""Git facts from the filesystem, without subprocess: root, HEAD, remote, repo identity.

- ``repo_id = "git:" + sha1(sanitized_remote)[:16]`` or ``"path:" + sha1(root_norm)[:16]``.
- Remotes never keep credentials: ``https://u:p@github.com/x/y.git`` → ``https://github.com/x/y``;
  scp-style ``git@github.com:x/y.git`` maps to the same https form, so both ids match.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit, urlunsplit

from memkeep.models.canonical import BranchSource, Repo
from memkeep.paths import normalize_path, path_basename

if TYPE_CHECKING:
    from memkeep.store.repo import Store

_SCP_LIKE = re.compile(r"^(?:[\w.+-]+@)?([\w.-]+):(?!//)(.+)$")
_REMOTE_SECTION = re.compile(r'^\s*\[remote\s+"([^"]+)"\]\s*$')
_SECTION = re.compile(r"^\s*\[")
_URL_LINE = re.compile(r"^\s*url\s*=\s*(.+?)\s*$")


def sanitize_remote(url: str) -> str:
    """Credential-free, normalized remote URL (https form for hosted remotes)."""
    u = url.strip()
    if not u:
        return u
    m = _SCP_LIKE.match(u)
    if m and "://" not in u and not re.match(r"^[A-Za-z]:[\\/]", u):
        host, path = m.group(1), m.group(2)
        u = f"https://{host}/{path.lstrip('/')}"
    parts = urlsplit(u)
    if parts.scheme in ("http", "https", "ssh", "git", "git+ssh"):
        host = parts.hostname or ""
        if parts.port and parts.scheme in ("http", "https"):
            host = f"{host}:{parts.port}"
        scheme = "https" if parts.scheme in ("ssh", "git", "git+ssh") else parts.scheme
        path = re.sub(r"\.git/?$", "", parts.path).rstrip("/")
        return urlunsplit((scheme, host.lower(), path, "", ""))
    if parts.scheme == "file":
        return urlunsplit(("file", "", parts.path.rstrip("/"), "", ""))
    # local path remote
    return normalize_path(u)


def repo_id_for_remote(remote: str) -> str:
    key = sanitize_remote(remote).casefold()
    return "git:" + hashlib.sha1(key.encode("utf-8"), usedforsecurity=False).hexdigest()[:16]


def repo_id_for_path(root: str) -> str:
    return (
        "path:"
        + hashlib.sha1(normalize_path(root).encode("utf-8"), usedforsecurity=False).hexdigest()[:16]
    )


def repo_name_from_remote(remote: str) -> str:
    return path_basename(sanitize_remote(remote)) or sanitize_remote(remote)


@dataclass(frozen=True)
class GitFacts:
    root: Path
    git_dir: Path
    branch: str | None
    commit: str | None
    remote: str | None  # sanitized


def _resolve_git_dir(dot_git: Path) -> Path | None:
    if dot_git.is_dir():
        return dot_git
    if dot_git.is_file():  # worktree / submodule: "gitdir: <path>"
        try:
            line = dot_git.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            return None
        if line.startswith("gitdir:"):
            target = Path(line[len("gitdir:") :].strip())
            if not target.is_absolute():
                target = (dot_git.parent / target).resolve()
            return target if target.is_dir() else None
    return None


def find_git_root(cwd: str | Path) -> tuple[Path, Path] | None:
    try:
        p = Path(cwd)
        if not p.exists():
            return None
        p = p.resolve()
    except (OSError, ValueError):
        return None
    for d in (p, *p.parents):
        gd = _resolve_git_dir(d / ".git")
        if gd is not None:
            return d, gd
    return None


def _common_dir(git_dir: Path) -> Path:
    cd = git_dir / "commondir"
    if cd.is_file():
        try:
            target = Path(cd.read_text(encoding="utf-8").strip())
            return target if target.is_absolute() else (git_dir / target).resolve()
        except OSError:
            return git_dir
    return git_dir


def read_head(git_dir: Path) -> tuple[str | None, str | None]:
    try:
        head = (git_dir / "HEAD").read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None, None
    if head.startswith("ref:"):
        ref = head[4:].strip()
        branch = ref.removeprefix("refs/heads/")
        return branch, _read_ref(_common_dir(git_dir), ref) or _read_ref(git_dir, ref)
    return None, head if re.fullmatch(r"[0-9a-f]{40,64}", head) else None


REF_FIELD_COUNT = 2


def _read_ref(git_dir: Path, ref: str) -> str | None:
    f = git_dir / ref
    try:
        if f.is_file():
            return f.read_text(encoding="utf-8").strip() or None
        packed = git_dir / "packed-refs"
        if packed.is_file():
            for line in packed.read_text(encoding="utf-8", errors="replace").splitlines():
                parts = line.split()
                if len(parts) == REF_FIELD_COUNT and parts[1] == ref:
                    return parts[0]
    except OSError:
        return None
    return None


def read_remote(git_dir: Path, prefer: str = "origin") -> str | None:
    cfg = _common_dir(git_dir) / "config"
    try:
        lines = cfg.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    remotes: dict[str, str] = {}
    current: str | None = None
    for line in lines:
        m = _REMOTE_SECTION.match(line)
        if m:
            current = m.group(1)
            continue
        if _SECTION.match(line):
            current = None
            continue
        if current:
            u = _URL_LINE.match(line)
            if u and current not in remotes:
                remotes[current] = u.group(1)
    raw = remotes.get(prefer) or (next(iter(remotes.values())) if remotes else None)
    return sanitize_remote(raw) if raw else None


def git_facts(cwd: str | Path) -> GitFacts | None:
    found = find_git_root(cwd)
    if found is None:
        return None
    root, git_dir = found
    branch, commit = read_head(git_dir)
    return GitFacts(
        root=root, git_dir=git_dir, branch=branch, commit=commit, remote=read_remote(git_dir)
    )


def gemini_project_hash(root: str) -> str:
    """Gemini CLI names ``~/.gemini/tmp/<hash>`` after sha256 of the project root string."""
    return hashlib.sha256(root.encode("utf-8")).hexdigest()


def _path_prefixes(path_norm: str) -> list[str]:
    """``/a/b/c`` → ``[/a/b/c, /a/b, /a]`` (longest first; never the bare root)."""
    out = [path_norm]
    cur = path_norm
    while "/" in cur.strip("/"):
        cur = cur.rsplit("/", 1)[0]
        if not cur or cur.endswith(":"):
            break
        out.append(cur)
    return out


@dataclass(frozen=True)
class RepoResolution:
    repo_id: str | None
    branch: str | None
    branch_source: BranchSource
    commit: str | None


@dataclass(frozen=True)
class SessionHints:
    """Optional parser-level git commit and Gemini project-hash hints."""

    commit: str | None = None
    project_hash: str | None = None


class RepoResolver:
    """RF-07: ``repo_id`` from the sanitized ``origin`` remote, else from the normalized root.

    Rules beyond the PRD (see DECISIONS D-021):
    - every cwd/root seen is stored as an alias (casefolded on Windows), so a session that only
      has a path (Claude, Gemini) lands in the repo that a session with a remote already
      claimed for the same path; when a path-only repo's alias is later claimed by a git repo,
      the path repo is merged into it;
    - ``reconcile()`` merges a path-only repo whose root does not exist on this machine into the
      *unique* git repo with the same name (transcripts copied from another machine).
    """

    def __init__(
        self,
        store: Store,
        *,
        default_confidential: bool = True,
        facts: Callable[[str], GitFacts | None] = git_facts,
    ) -> None:
        self.store = store
        self.default_confidential = default_confidential
        self._facts_fn = facts
        self._facts: dict[str, GitFacts | None] = {}
        self._known: set[str] = {r.repo_id for r in store.list_repos()}
        self.moved_chunks: list[str] = []  # chunk ids whose repo changed (vector metadata refresh)

    def _git(self, cwd: str) -> GitFacts | None:
        key = normalize_path(cwd)
        if key not in self._facts:
            self._facts[key] = self._facts_fn(cwd)
        return self._facts[key]

    def cwd_for_project_hash(self, project_hash: str) -> str | None:
        candidates: set[str] = set()
        for repo in self.store.list_repos():
            if repo.root_path:
                candidates.add(repo.root_path)
        for row in self.store.db.query("SELECT DISTINCT cwd FROM sessions WHERE cwd IS NOT NULL"):
            candidates.add(row[0])
        for c in sorted(candidates):
            if gemini_project_hash(c) == project_hash:
                return c
        return None

    def resolve(
        self,
        *,
        cwd: str | None,
        remote: str | None = None,
        branch: str | None = None,
        branch_source: BranchSource = "unknown",
        hints: SessionHints | None = None,
    ) -> RepoResolution:
        commit = hints.commit if hints else None
        project_hash = hints.project_hash if hints else None
        if not cwd and project_hash:
            cwd = self.cwd_for_project_hash(project_hash)
        facts = self._git(cwd) if cwd else None
        if not (branch and branch_source == "native"):
            branch, branch_source = None, "unknown"
            if facts and facts.branch:
                branch, branch_source = facts.branch, "git_head_at_ingest"
        commit = commit or (facts.commit if facts else None)

        sanitized = sanitize_remote(remote) if remote else (facts.remote if facts else None)
        repo_id: str | None
        if sanitized:
            repo_id = repo_id_for_remote(sanitized)
            root = str(facts.root) if facts else cwd
            self._ensure(repo_id, repo_name_from_remote(sanitized), root, sanitized)
        elif facts:
            root = str(facts.root)
            repo_id = repo_id_for_path(root)
            self._ensure(repo_id, path_basename(root), root, None)
        elif cwd:
            repo_id = self._alias_lookup(cwd)
            if repo_id is None:
                repo_id = repo_id_for_path(cwd)
                self._ensure(repo_id, path_basename(cwd), cwd, None)
            root = None
        else:
            return RepoResolution(None, branch, branch_source, commit)

        for p in (cwd, root):
            if p:
                self._claim_alias(normalize_path(p), repo_id)
        return RepoResolution(repo_id, branch, branch_source, commit)

    def _alias_lookup(self, cwd: str) -> str | None:
        """Exact alias of any repo, or an ancestor alias of a *git* repo (a subdirectory of a
        clone). Path-only repos never capture sub-paths: a session started in ``~`` must not
        swallow every later session under the home directory."""
        for i, prefix in enumerate(_path_prefixes(normalize_path(cwd))):
            rid = self.store.repo_for_alias(prefix)
            if rid and (i == 0 or rid.startswith("git:")):
                return rid
        return None

    def _ensure(self, repo_id: str, name: str, root: str | None, remote: str | None) -> None:
        if repo_id in self._known:
            if root or remote:
                self.store.upsert_repo(
                    Repo(repo_id=repo_id, name=name, root_path=root, remote_url=remote)
                )
            return
        self.store.upsert_repo(
            Repo(
                repo_id=repo_id,
                name=name or repo_id,
                root_path=root,
                remote_url=remote,
                is_confidential=self.default_confidential,
                allow_cloud_llm=False,
            )
        )
        self._known.add(repo_id)

    def _claim_alias(self, path_norm: str, repo_id: str) -> None:
        current = self.store.repo_for_alias(path_norm)
        if current == repo_id:
            return
        if current and current.startswith("path:") and repo_id.startswith("git:"):
            self._merge(current, repo_id)
        elif current:
            return  # first git repo to claim a path keeps it
        self.store.add_alias(path_norm, repo_id)

    def _merge(self, src: str, dst: str) -> None:
        self.moved_chunks.extend(self.store.merge_repo(src, dst))
        self._known.discard(src)

    def reconcile(self) -> int:
        """Merge orphan path-only repos into the unique git repo of the same name."""
        merged = 0
        repos = self.store.list_repos()
        git_by_name: dict[str, list[str]] = {}
        for r in repos:
            if r.repo_id.startswith("git:"):
                git_by_name.setdefault(r.name.casefold(), []).append(r.repo_id)
        for r in repos:
            if not r.repo_id.startswith("path:") or (r.root_path and _exists(r.root_path)):
                continue
            targets = git_by_name.get(r.name.casefold(), [])
            if len(targets) == 1:
                self._merge(r.repo_id, targets[0])
                merged += 1
        return merged


def _exists(path: str) -> bool:
    try:
        return Path(path).exists()
    except (OSError, ValueError):
        return False
