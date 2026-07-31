from __future__ import annotations

from dataclasses import dataclass, field

from .errors import QueryError
from .git import GitRepository
from .model import CommitMetadata, Match, Ref, StoredArtifact
from .spec import Catalog, CatalogBuilder, Snapshot


@dataclass
class ScanResult:
    refs: list[Ref]
    order: list[str]
    parents: dict[str, tuple[str, ...]]
    catalogs: dict[str, Catalog]
    states: dict[str, dict[tuple[str, str, str, str], StoredArtifact]]
    events: list[StoredArtifact]
    event_commits: list[str]
    warnings: list[str]


@dataclass
class QueryOptions:
    artifact: str | None = None
    branches: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    refs: list[str] = field(default_factory=list)
    universes: list[str] = field(default_factory=list)
    multiverses: list[str] = field(default_factory=list)
    decisions: list[tuple[str, str]] = field(default_factory=list)
    current_universe: str | None = None
    at: str | None = None
    occurrences: bool = False
    reverse: bool = False
    limit: int | None = None


@dataclass
class QueryResult:
    matches: list[Match]
    warnings: list[str]


class Scanner:
    def __init__(self, repository: GitRepository) -> None:
        self.repository = repository

    def scan(self, refs: list[Ref]) -> ScanResult:
        order, parents = self.repository.commit_graph(refs)
        order_index = {commit: index for index, commit in enumerate(order)}
        catalog_cache: dict[tuple[tuple[str, str], ...], Catalog] = {}
        catalogs: dict[str, Catalog] = {}
        states: dict[str, dict[tuple[str, str, str, str], StoredArtifact]] = {}
        events: list[StoredArtifact] = []
        event_commits: list[str] = []
        warnings: list[str] = []

        for commit in order:
            tree = self.repository.tree(commit)
            fingerprint = tuple(
                sorted(
                    (path, entry.oid)
                    for path, entry in tree.items()
                    if entry.kind == "blob" and path.lower().endswith((".yaml", ".yml"))
                )
            )
            catalog = catalog_cache.get(fingerprint)
            if catalog is None:
                catalog = CatalogBuilder(Snapshot(tree, self.repository.blob)).build()
                catalog_cache[fingerprint] = catalog
            catalogs[commit] = catalog
            warnings.extend(catalog.warnings)

            parent_states = [
                states[parent] for parent in parents.get(commit, ()) if parent in states
            ]
            state: dict[tuple[str, str, str, str], StoredArtifact] = {}
            for materialization in catalog.materializations:
                entry = tree.get(materialization.path)
                if entry is None:
                    continue
                if materialization.artifact_kind == "file" and entry.kind != "blob":
                    continue
                if (
                    materialization.artifact_kind == "directory"
                    and entry.kind != "tree"
                ):
                    continue
                inherited = [
                    parent_state[materialization.key]
                    for parent_state in parent_states
                    if materialization.key in parent_state
                    and parent_state[materialization.key].oid == entry.oid
                ]
                if inherited:
                    predecessor = min(
                        inherited,
                        key=lambda stored: order_index.get(
                            stored.origin_commit, len(order)
                        ),
                    )
                    stored = StoredArtifact(
                        materialization=materialization,
                        oid=entry.oid,
                        mode=entry.mode,
                        git_kind=entry.kind,
                        origin_commit=predecessor.origin_commit,
                    )
                else:
                    stored = StoredArtifact(
                        materialization=materialization,
                        oid=entry.oid,
                        mode=entry.mode,
                        git_kind=entry.kind,
                        origin_commit=commit,
                    )
                    events.append(stored)
                    event_commits.append(commit)
                state[materialization.key] = stored
            states[commit] = state

        return ScanResult(
            refs=refs,
            order=order,
            parents=parents,
            catalogs=catalogs,
            states=states,
            events=events,
            event_commits=event_commits,
            warnings=list(dict.fromkeys(warnings)),
        )


class QueryService:
    def __init__(self, repository: GitRepository) -> None:
        self.repository = repository

    def search(self, options: QueryOptions) -> QueryResult:
        target_revision = options.at
        may_supply_head = bool(target_revision or options.current_universe)
        explicit_ref_filters = bool(options.branches or options.tags or options.refs)
        refs = self.repository.select_refs(
            branches=options.branches,
            tags=options.tags,
            revisions=options.refs,
            allow_empty=may_supply_head and not explicit_ref_filters,
        )
        target_commit: str | None = None
        if target_revision:
            target_commit = self.repository.resolve_commit(target_revision)
            if all(ref.commit != target_commit for ref in refs):
                refs.append(
                    Ref(
                        name=target_revision,
                        short_name=target_revision,
                        kind="revision",
                        commit=target_commit,
                    )
                )

        current_universe_decisions: dict[str, str] | None = None
        current_catalog_warnings: list[str] = []
        if options.current_universe:
            current_universe_commit = self.repository.resolve_commit("HEAD")
            if not refs:
                refs.append(
                    Ref(
                        name="HEAD",
                        short_name="HEAD",
                        kind="revision",
                        commit=current_universe_commit,
                    )
                )
            current_tree = self.repository.tree(current_universe_commit)
            current_catalog = CatalogBuilder(
                Snapshot(current_tree, self.repository.blob)
            ).build()
            current_catalog_warnings = current_catalog.warnings
            universe = current_catalog.named_universes.get(options.current_universe)
            if universe is None:
                available = ", ".join(sorted(current_catalog.named_universes)) or "none"
                raise QueryError(
                    f"current universe {options.current_universe!r} does not exist "
                    f"at HEAD (available: {available})"
                )
            current_universe_decisions = universe.decision_dict()

        scan = Scanner(self.repository).scan(refs)

        metadata_commits: set[str]
        candidates: list[tuple[StoredArtifact, str, bool]]
        if target_commit is not None:
            target_state = scan.states.get(target_commit)
            if target_state is None:
                raise QueryError(f"cannot inspect target commit {target_revision!r}")
            if options.occurrences:
                candidates = [
                    (stored, target_commit, True) for stored in target_state.values()
                ]
            else:
                candidates = [
                    (stored, stored.origin_commit, False)
                    for stored in target_state.values()
                ]
        elif options.occurrences:
            candidates = [
                (stored, commit, True)
                for commit in scan.order
                for stored in scan.states[commit].values()
            ]
        else:
            candidates = [
                (stored, commit, False)
                for stored, commit in zip(scan.events, scan.event_commits, strict=True)
            ]

        candidates = self._filter_candidates(
            candidates,
            options,
            current_universe_decisions=current_universe_decisions,
        )
        metadata_commits = {commit for _, commit, _ in candidates}
        metadata = self.repository.commit_metadata(metadata_commits)
        refs_by_commit = self.repository.refs_by_commit(refs, metadata_commits)
        matches = [
            Match(
                stored=stored,
                commit=commit,
                metadata=metadata.get(
                    commit,
                    CommitMetadata(commit, "", "", "", ""),
                ),
                refs=refs_by_commit.get(commit, []),
                occurrence=occurrence,
            )
            for stored, commit, occurrence in candidates
        ]
        order_index = {commit: index for index, commit in enumerate(scan.order)}
        matches.sort(
            key=lambda match: (
                order_index.get(match.commit, -1),
                match.stored.materialization.artifact,
                match.stored.materialization.context.id,
                match.stored.materialization.path,
            ),
            reverse=not options.reverse,
        )
        if options.limit is not None:
            matches = matches[: options.limit]
        return QueryResult(
            matches,
            list(dict.fromkeys([*scan.warnings, *current_catalog_warnings])),
        )

    def _filter_candidates(
        self,
        candidates: list[tuple[StoredArtifact, str, bool]],
        options: QueryOptions,
        *,
        current_universe_decisions: dict[str, str] | None,
    ) -> list[tuple[StoredArtifact, str, bool]]:
        artifact_query = options.artifact
        context_query: str | None = None
        if artifact_query and "@" in artifact_query:
            artifact_query, context_query = artifact_query.rsplit("@", 1)
        if artifact_query:
            identities = {
                stored.materialization.artifact
                for stored, _, _ in candidates
                if _artifact_matches(stored.materialization.artifact, artifact_query)
            }
            if len(identities) > 1 and (
                artifact_query not in identities or "." not in artifact_query
            ):
                choices = ", ".join(sorted(identities))
                raise QueryError(
                    f"artifact {artifact_query!r} is ambiguous; use one of: {choices}"
                )
            candidates = [
                item
                for item in candidates
                if _artifact_matches(item[0].materialization.artifact, artifact_query)
            ]

        universe_filters = _split_filters(options.universes)
        multiverse_filters = _split_filters(options.multiverses)
        result: list[tuple[StoredArtifact, str, bool]] = []
        for item in candidates:
            stored = item[0]
            context = stored.materialization.context
            if context_query and not (
                context.id == context_query or context_query in context.multiverses
            ):
                continue
            if universe_filters and not (
                context.kind == "universe" and context.id in universe_filters
            ):
                continue
            if multiverse_filters and not (
                (context.kind == "multiverse" and context.id in multiverse_filters)
                or any(
                    multiverse in multiverse_filters
                    for multiverse in context.multiverses
                )
            ):
                continue
            decisions = context.decision_dict()
            if not _decisions_match(decisions, options.decisions):
                continue
            if current_universe_decisions is not None and not _selection_equals(
                decisions, current_universe_decisions
            ):
                continue
            result.append(item)
        return result


def _artifact_matches(identity: str, query: str) -> bool:
    return identity == query or identity.endswith(f".{query}")


def _split_filters(values: list[str]) -> set[str]:
    return {
        item.strip() for value in values for item in value.split(",") if item.strip()
    }


def _decision_key(requested: str, decisions: dict[str, str]) -> str | None:
    if requested in decisions:
        return requested
    candidates = [key for key in decisions if key.endswith(f".{requested}")]
    return candidates[0] if len(candidates) == 1 else None


def _decisions_match(decisions: dict[str, str], filters: list[tuple[str, str]]) -> bool:
    for requested, value in filters:
        key = _decision_key(requested, decisions)
        if key is None or decisions[key] != value:
            return False
    return True


def _selection_equals(historical: dict[str, str], current: dict[str, str]) -> bool:
    if len(historical) != len(current):
        return False
    for key, value in current.items():
        resolved = _decision_key(key, historical)
        if resolved is None or historical[resolved] != value:
            return False
    return True
