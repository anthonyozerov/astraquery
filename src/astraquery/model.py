from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class TreeEntry:
    mode: str
    kind: str
    oid: str
    path: str


@dataclass(frozen=True)
class Context:
    kind: str
    id: str
    decisions: tuple[tuple[str, str], ...] = ()
    multiverses: tuple[str, ...] = ()

    @classmethod
    def make(
        cls,
        kind: str,
        context_id: str,
        decisions: dict[str, str] | None = None,
        multiverses: list[str] | tuple[str, ...] | None = None,
    ) -> "Context":
        return cls(
            kind=kind,
            id=context_id,
            decisions=tuple(sorted((decisions or {}).items())),
            multiverses=tuple(sorted(multiverses or ())),
        )

    def decision_dict(self) -> dict[str, str]:
        return dict(self.decisions)


@dataclass(frozen=True)
class Materialization:
    artifact: str
    output_type: str
    path: str
    artifact_kind: str
    context: Context
    analysis_file: str
    parameter_decisions: tuple[tuple[str, str], ...] = ()

    @property
    def key(self) -> tuple[str, str, str, str]:
        return (self.artifact, self.context.kind, self.context.id, self.path)

    def parameter_decision_dict(self) -> dict[str, str]:
        return dict(self.parameter_decisions)


@dataclass(frozen=True)
class StoredArtifact:
    materialization: Materialization
    oid: str
    mode: str
    git_kind: str
    origin_commit: str

    @property
    def key(self) -> tuple[str, str, str, str]:
        return self.materialization.key


@dataclass(frozen=True)
class CommitMetadata:
    commit: str
    committed_at: str
    author_name: str
    author_email: str
    message: str


@dataclass
class Match:
    stored: StoredArtifact
    commit: str
    metadata: CommitMetadata
    refs: list[str] = field(default_factory=list)
    occurrence: bool = False

    def to_dict(self) -> dict[str, Any]:
        materialization = self.stored.materialization
        context = materialization.context
        result: dict[str, Any] = {
            "artifact": materialization.artifact,
            "output_type": materialization.output_type,
            "artifact_kind": materialization.artifact_kind,
            "path": materialization.path,
            "analysis_file": materialization.analysis_file,
            "git_oid": self.stored.oid,
            "commit": self.commit,
            "committed_at": self.metadata.committed_at,
            "author": {
                "name": self.metadata.author_name,
                "email": self.metadata.author_email,
            },
            "message": self.metadata.message,
            "refs": self.refs,
            "context": {
                "kind": context.kind,
                "id": context.id,
                "decisions": context.decision_dict(),
                "multiverses": list(context.multiverses),
            },
            "parameter_decisions": materialization.parameter_decision_dict(),
        }
        if self.occurrence:
            result["occurrence"] = True
            result["origin_commit"] = self.stored.origin_commit
        return result


@dataclass(frozen=True)
class Ref:
    name: str
    short_name: str
    kind: str
    commit: str
