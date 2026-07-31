from __future__ import annotations

import gzip as gzip_module
import io
import json
import os
import posixpath
import tarfile
from pathlib import Path

from .errors import QueryError
from .git import GitRepository
from .model import Match


def metadata_bytes(match: Match) -> bytes:
    return (
        json.dumps(match.to_dict(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    ).encode()


def archive_matches(
    repository: GitRepository,
    matches: list[Match],
    fileobj: object,
    *,
    gzip: bool = False,
) -> None:
    if gzip:
        with gzip_module.GzipFile(
            filename="", mode="wb", fileobj=fileobj, mtime=0
        ) as compressed:
            _write_tar(repository, matches, compressed)
        return
    _write_tar(repository, matches, fileobj)


def _write_tar(
    repository: GitRepository,
    matches: list[Match],
    fileobj: object,
) -> None:
    emitted_directories: set[str] = set()
    with tarfile.open(fileobj=fileobj, mode="w|", format=tarfile.PAX_FORMAT) as archive:
        for match in matches:
            base = export_base(match)
            _tar_directories(archive, base, emitted_directories)
            _tar_bytes(
                archive,
                posixpath.join(base, ".astraquery.json"),
                metadata_bytes(match),
                0o644,
            )
            materialization = match.stored.materialization
            artifact_name = posixpath.basename(materialization.path.rstrip("/"))
            if materialization.artifact_kind == "file":
                data = repository.blob(match.stored.oid)
                _tar_bytes(
                    archive,
                    posixpath.join(base, _safe_segment(artifact_name)),
                    data,
                    _git_file_mode(match.stored.mode),
                )
                continue
            root = posixpath.join(base, _safe_segment(artifact_name))
            _tar_directories(archive, root, emitted_directories)
            entries = repository.files_below(match.commit, materialization.path)
            prefix = materialization.path.rstrip("/") + "/"
            for entry in entries:
                relative = entry.path.removeprefix(prefix)
                destination = posixpath.join(root, _safe_relative(relative))
                _tar_directories(
                    archive,
                    posixpath.dirname(destination),
                    emitted_directories,
                )
                _tar_bytes(
                    archive,
                    destination,
                    repository.blob(entry.oid),
                    _git_file_mode(entry.mode),
                )


def save_matches(
    repository: GitRepository,
    matches: list[Match],
    destination: Path,
    *,
    force: bool = False,
) -> list[Path]:
    written: list[Path] = []
    destination.mkdir(parents=True, exist_ok=True)
    for match in matches:
        base = destination.joinpath(*export_base(match).split("/"))
        base.mkdir(parents=True, exist_ok=True)
        metadata_path = base / ".astraquery.json"
        _write_file(metadata_path, metadata_bytes(match), force=force)
        written.append(metadata_path)
        materialization = match.stored.materialization
        artifact_name = _safe_segment(
            posixpath.basename(materialization.path.rstrip("/"))
        )
        if materialization.artifact_kind == "file":
            path = base / artifact_name
            _write_file(
                path,
                repository.blob(match.stored.oid),
                force=force,
                mode=_git_file_mode(match.stored.mode),
            )
            written.append(path)
            continue
        root = base / artifact_name
        root.mkdir(parents=True, exist_ok=True)
        prefix = materialization.path.rstrip("/") + "/"
        for entry in repository.files_below(match.commit, materialization.path):
            relative = _safe_relative(entry.path.removeprefix(prefix))
            path = root.joinpath(*relative.split("/"))
            path.parent.mkdir(parents=True, exist_ok=True)
            _write_file(
                path,
                repository.blob(entry.oid),
                force=force,
                mode=_git_file_mode(entry.mode),
            )
            written.append(path)
    return written


def export_base(match: Match) -> str:
    materialization = match.stored.materialization
    return posixpath.join(
        _safe_segment(materialization.artifact),
        _safe_segment(materialization.context.id),
        match.commit,
    )


def _safe_segment(value: str) -> str:
    cleaned = value.replace("/", "_").replace("\\", "_")
    if cleaned in {"", ".", ".."}:
        raise QueryError(f"unsafe archive path component: {value!r}")
    return cleaned


def _safe_relative(value: str) -> str:
    normalized = posixpath.normpath(value)
    if normalized.startswith("/") or normalized == ".." or normalized.startswith("../"):
        raise QueryError(f"unsafe artifact path: {value!r}")
    return normalized


def _git_file_mode(mode: str) -> int:
    return 0o755 if mode == "100755" else 0o644


def _tar_directories(
    archive: tarfile.TarFile,
    path: str,
    emitted: set[str],
) -> None:
    if not path or path == ".":
        return
    current = ""
    for component in path.split("/"):
        current = component if not current else f"{current}/{component}"
        if current in emitted:
            continue
        info = tarfile.TarInfo(current + "/")
        info.type = tarfile.DIRTYPE
        info.mode = 0o755
        info.uid = 0
        info.gid = 0
        info.uname = ""
        info.gname = ""
        info.mtime = 0
        info.size = 0
        archive.addfile(info)
        emitted.add(current)


def _tar_bytes(
    archive: tarfile.TarFile,
    path: str,
    data: bytes,
    mode: int,
) -> None:
    info = tarfile.TarInfo(path)
    info.size = len(data)
    info.mode = mode
    info.uid = 0
    info.gid = 0
    info.uname = ""
    info.gname = ""
    info.mtime = 0
    archive.addfile(info, io.BytesIO(data))


def _write_file(
    path: Path,
    data: bytes,
    *,
    force: bool,
    mode: int = 0o644,
) -> None:
    if path.exists() and not force:
        raise QueryError(f"refusing to overwrite {path}; pass --force")
    path.write_bytes(data)
    os.chmod(path, mode)
