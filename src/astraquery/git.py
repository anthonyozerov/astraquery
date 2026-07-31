from __future__ import annotations

import fnmatch
import os
import subprocess
from collections.abc import Iterable
from pathlib import Path

from .errors import GitError
from .model import CommitMetadata, Ref, TreeEntry


class GitRepository:
    def __init__(self, path: str | os.PathLike[str] = ".") -> None:
        requested = Path(path)
        result = self._run_raw(
            ["git", "-C", str(requested), "rev-parse", "--show-toplevel"],
            check=False,
        )
        if result.returncode != 0:
            detail = result.stderr.decode(errors="replace").strip()
            raise GitError(detail or f"not a Git repository: {requested}")
        self.root = Path(result.stdout.decode().strip())
        self._blob_cache: dict[str, bytes] = {}
        self._tree_cache: dict[str, dict[str, TreeEntry]] = {}

    @staticmethod
    def _run_raw(
        args: list[str],
        *,
        input_bytes: bytes | None = None,
        check: bool = True,
    ) -> subprocess.CompletedProcess[bytes]:
        result = subprocess.run(
            args,
            input=input_bytes,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        if check and result.returncode != 0:
            command = " ".join(args)
            detail = result.stderr.decode(errors="replace").strip()
            raise GitError(f"{command}: {detail or 'Git command failed'}")
        return result

    def run(
        self,
        args: list[str],
        *,
        input_bytes: bytes | None = None,
        check: bool = True,
    ) -> bytes:
        return self._run_raw(
            ["git", "-C", str(self.root), *args],
            input_bytes=input_bytes,
            check=check,
        ).stdout

    def resolve_commit(self, revision: str) -> str:
        result = self._run_raw(
            [
                "git",
                "-C",
                str(self.root),
                "rev-parse",
                "--verify",
                f"{revision}^{{commit}}",
            ],
            check=False,
        )
        if result.returncode != 0:
            raise GitError(f"unknown commit or ref: {revision}")
        return result.stdout.decode().strip()

    def local_refs(self) -> list[Ref]:
        raw = self.run(
            [
                "for-each-ref",
                "--format=%(refname)%00%(refname:short)%00%(objecttype)%00%(objectname)%00%(*objectname)",
                "refs/heads",
                "refs/tags",
            ]
        )
        refs: list[Ref] = []
        for line in raw.decode(errors="replace").splitlines():
            fields = line.split("\0")
            if len(fields) != 5:
                continue
            name, short_name, object_type, object_oid, peeled_oid = fields
            commit = peeled_oid if object_type == "tag" and peeled_oid else object_oid
            kind = "branch" if name.startswith("refs/heads/") else "tag"
            try:
                commit = self.resolve_commit(name)
            except GitError:
                continue
            refs.append(Ref(name, short_name, kind, commit))
        return refs

    def select_refs(
        self,
        *,
        branches: list[str] | None = None,
        tags: list[str] | None = None,
        revisions: list[str] | None = None,
        allow_empty: bool = False,
    ) -> list[Ref]:
        all_refs = self.local_refs()
        has_filter = bool(branches or tags or revisions)
        selected: list[Ref] = []
        if not has_filter:
            selected.extend(all_refs)
        else:
            for ref in all_refs:
                patterns = branches if ref.kind == "branch" else tags
                if patterns and any(
                    fnmatch.fnmatch(ref.short_name, pattern)
                    or fnmatch.fnmatch(ref.name, pattern)
                    for pattern in patterns
                ):
                    selected.append(ref)
        for revision in revisions or []:
            selected.append(
                Ref(
                    name=revision,
                    short_name=revision,
                    kind="revision",
                    commit=self.resolve_commit(revision),
                )
            )
        deduplicated: dict[tuple[str, str], Ref] = {}
        for ref in selected:
            deduplicated[(ref.name, ref.commit)] = ref
        refs = list(deduplicated.values())
        if not refs:
            if allow_empty:
                return []
            if has_filter:
                raise GitError(
                    "no local branches, tags, or revisions matched the filters"
                )
            raise GitError("the repository has no local branches or tags")
        return refs

    def commit_graph(
        self, refs: Iterable[Ref]
    ) -> tuple[list[str], dict[str, tuple[str, ...]]]:
        ref_names = [ref.name for ref in refs]
        raw = self.run(
            ["rev-list", "--topo-order", "--reverse", "--parents", *ref_names]
        )
        order: list[str] = []
        parents: dict[str, tuple[str, ...]] = {}
        for line in raw.decode().splitlines():
            fields = line.split()
            if not fields:
                continue
            order.append(fields[0])
            parents[fields[0]] = tuple(fields[1:])
        return order, parents

    def tree(self, commit: str) -> dict[str, TreeEntry]:
        cached = self._tree_cache.get(commit)
        if cached is not None:
            return cached
        raw = self.run(["ls-tree", "-r", "-t", "-z", "--full-tree", commit])
        entries: dict[str, TreeEntry] = {}
        for record in raw.split(b"\0"):
            if not record:
                continue
            header, path_bytes = record.split(b"\t", 1)
            mode, kind, oid = header.decode().split(" ", 2)
            path = path_bytes.decode("utf-8", errors="surrogateescape")
            entries[path] = TreeEntry(mode=mode, kind=kind, oid=oid, path=path)
        self._tree_cache[commit] = entries
        return entries

    def blob(self, oid: str) -> bytes:
        cached = self._blob_cache.get(oid)
        if cached is not None:
            return cached
        data = self.run(["cat-file", "blob", oid])
        self._blob_cache[oid] = data
        return data

    def file_at(self, commit: str, path: str) -> bytes:
        entry = self.tree(commit).get(path)
        if entry is None or entry.kind not in {"blob", "commit"}:
            raise GitError(f"{path} is not a file at {commit}")
        return self.blob(entry.oid)

    def files_below(self, commit: str, path: str) -> list[TreeEntry]:
        prefix = path.rstrip("/") + "/"
        return sorted(
            (
                entry
                for entry in self.tree(commit).values()
                if entry.kind == "blob" and entry.path.startswith(prefix)
            ),
            key=lambda entry: entry.path,
        )

    def commit_metadata(self, commits: Iterable[str]) -> dict[str, CommitMetadata]:
        commit_list = list(dict.fromkeys(commits))
        result: dict[str, CommitMetadata] = {}
        chunk_size = 256
        for start in range(0, len(commit_list), chunk_size):
            chunk = commit_list[start : start + chunk_size]
            raw = self.run(
                [
                    "show",
                    "-s",
                    "--format=%x1e%H%x00%cI%x00%an%x00%ae%x00%s",
                    *chunk,
                ]
            )
            for record in raw.split(b"\x1e"):
                record = record.strip(b"\n")
                if not record:
                    continue
                fields = record.decode("utf-8", errors="replace").split("\0", 4)
                if len(fields) != 5:
                    continue
                commit, committed_at, name, email, message = fields
                result[commit] = CommitMetadata(
                    commit=commit,
                    committed_at=committed_at,
                    author_name=name,
                    author_email=email,
                    message=message,
                )
        return result

    def refs_by_commit(
        self, refs: Iterable[Ref], interesting_commits: set[str]
    ) -> dict[str, list[str]]:
        result = {commit: [] for commit in interesting_commits}
        for ref in refs:
            reachable = set(self.run(["rev-list", ref.name]).decode().splitlines())
            for commit in interesting_commits & reachable:
                result[commit].append(ref.name)
        for names in result.values():
            names.sort()
        return result
