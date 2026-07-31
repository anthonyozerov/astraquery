from __future__ import annotations

import itertools
import posixpath
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

import yaml

from .errors import SpecError
from .model import Context, Materialization, TreeEntry


_TEMPLATE = re.compile(r"\{([^{}]+)\}")


@dataclass
class AnalysisDocument:
    qualifier: str
    filename: str
    directory: str
    data: dict[str, Any]


@dataclass
class DecisionDefinition:
    key: str
    default: str | None
    options: list[str]
    option_data: dict[str, dict[str, Any]]
    when: tuple[str, ...] = ()


@dataclass
class Catalog:
    materializations: list[Materialization]
    contexts: list[Context]
    named_universes: dict[str, Context]
    warnings: list[str]


class Snapshot:
    def __init__(
        self,
        entries: Mapping[str, TreeEntry],
        read_blob: Callable[[str], bytes],
    ) -> None:
        self.entries = entries
        self._read_blob = read_blob

    def has_file(self, path: str) -> bool:
        entry = self.entries.get(path)
        return entry is not None and entry.kind == "blob"

    def read_yaml(self, path: str) -> dict[str, Any]:
        entry = self.entries.get(path)
        if entry is None or entry.kind != "blob":
            raise SpecError(f"missing ASTRA document: {path}")
        try:
            loaded = yaml.safe_load(self._read_blob(entry.oid)) or {}
        except yaml.YAMLError as exc:
            raise SpecError(f"cannot parse {path}: {exc}") from exc
        if not isinstance(loaded, dict):
            raise SpecError(f"{path} must contain a YAML mapping")
        return loaded

    def universe_files(self) -> list[str]:
        return sorted(
            path
            for path, entry in self.entries.items()
            if entry.kind == "blob"
            and path.startswith("universes/")
            and path.lower().endswith((".yaml", ".yml"))
        )


class CatalogBuilder:
    """Interpret ASTRA specs plus the provisional artifact-location extension.

    The location adapter is intentionally concentrated in `_output_location`.
    Once ASTRA standardizes the field, the rest of the query engine can stay
    unchanged.
    """

    def __init__(self, snapshot: Snapshot) -> None:
        self.snapshot = snapshot
        self.warnings: list[str] = []

    def build(self) -> Catalog:
        if not self.snapshot.has_file("astra.yaml"):
            return Catalog([], [], {}, ["no astra.yaml at repository root"])
        analyses = self._load_analyses()
        decisions = self._decision_definitions(analyses)
        named_universes = self._named_universes(analyses)
        multiverse_members = self._multiverse_members(
            analyses, decisions, named_universes
        )

        contexts_by_id: dict[str, Context] = {}
        for universe_id, selection in named_universes.items():
            memberships = sorted(
                name
                for name, member_ids in multiverse_members.items()
                if universe_id in member_ids
            )
            contexts_by_id[universe_id] = Context.make(
                "universe", universe_id, selection, memberships
            )

        multiverse_contexts = {
            name: Context.make("multiverse", name) for name in multiverse_members
        }
        contexts = list(contexts_by_id.values()) + list(multiverse_contexts.values())
        if not contexts:
            contexts = [Context.make("unscoped", "default")]

        materializations: list[Materialization] = []
        for analysis in analyses:
            for output in _as_records(analysis.data.get("outputs")):
                output_id = _record_id(output)
                if not output_id:
                    self.warnings.append(
                        f"{analysis.filename}: ignored output without an id"
                    )
                    continue
                location = self._output_location(output)
                if location is None:
                    self.warnings.append(
                        f"{analysis.filename}: output {output_id!r} has no artifact location"
                    )
                    continue
                template, artifact_kind, explicit_context = location
                artifact = (
                    f"{analysis.qualifier}.{output_id}"
                    if analysis.qualifier
                    else output_id
                )
                output_type = str(output.get("type", "artifact"))
                output_contexts = self._contexts_for_output(
                    output,
                    template,
                    explicit_context,
                    analysis,
                    contexts_by_id,
                    multiverse_contexts,
                )
                output_contexts = [
                    context
                    for context in output_contexts
                    if _conditions_match(output.get("when"), context.decision_dict())
                ]
                decision_keys = self._output_decision_keys(output, analysis.qualifier)
                for context in output_contexts:
                    path = self._expand_location(
                        template=template,
                        analysis=analysis,
                        output_id=output_id,
                        context=context,
                    )
                    selected = context.decision_dict()
                    parameter_decisions_values: dict[str, str] = {}
                    for key in decision_keys:
                        resolved = _resolve_decision_key(key, selected)
                        if resolved is None and "." in key:
                            resolved = _resolve_decision_key(
                                key.rsplit(".", 1)[-1], selected
                            )
                        if resolved is not None:
                            parameter_decisions_values[resolved] = selected[resolved]
                    parameter_decisions = tuple(
                        sorted(parameter_decisions_values.items())
                    )
                    materializations.append(
                        Materialization(
                            artifact=artifact,
                            output_type=output_type,
                            path=path,
                            artifact_kind=artifact_kind,
                            context=context,
                            analysis_file=analysis.filename,
                            parameter_decisions=parameter_decisions,
                        )
                    )

        unique: dict[tuple[str, str, str, str], Materialization] = {}
        for materialization in materializations:
            previous = unique.get(materialization.key)
            if previous is not None and previous != materialization:
                raise SpecError(
                    "multiple ASTRA outputs resolve to "
                    f"{materialization.path!r} for {materialization.context.id!r}"
                )
            unique[materialization.key] = materialization
        return Catalog(
            materializations=list(unique.values()),
            contexts=contexts,
            named_universes={name: contexts_by_id[name] for name in contexts_by_id},
            warnings=self.warnings,
        )

    def _load_analyses(self) -> list[AnalysisDocument]:
        loaded: dict[str, AnalysisDocument] = {}

        def visit(
            filename: str, qualifier: str, inline: dict[str, Any] | None = None
        ) -> None:
            normalized = _normalize_repo_path(filename)
            if normalized in loaded:
                return
            data = inline if inline is not None else self.snapshot.read_yaml(normalized)
            directory = posixpath.dirname(normalized)
            document = AnalysisDocument(qualifier, normalized, directory, data)
            loaded[normalized] = document
            for index, child in enumerate(_as_records(data.get("analyses"))):
                child_id = _record_id(child)
                if not child_id:
                    self.warnings.append(
                        f"{normalized}: ignored sub-analysis #{index + 1} without an id"
                    )
                    continue
                child_qualifier = f"{qualifier}.{child_id}" if qualifier else child_id
                child_path = child.get("path")
                if child_path:
                    path = _join_repo(directory, str(child_path))
                    if not path.lower().endswith((".yaml", ".yml")):
                        path = posixpath.join(path, "astra.yaml")
                    visit(path, child_qualifier)
                    continue
                inline_data = child.get("analysis")
                if isinstance(inline_data, dict):
                    visit(
                        posixpath.join(
                            directory, f".inline-{child_qualifier}.astra.yaml"
                        ),
                        child_qualifier,
                        inline_data,
                    )
                    continue
                if any(
                    key in child
                    for key in ("inputs", "outputs", "decisions", "analyses")
                ):
                    visit(
                        posixpath.join(
                            directory, f".inline-{child_qualifier}.astra.yaml"
                        ),
                        child_qualifier,
                        child,
                    )
                else:
                    self.warnings.append(
                        f"{normalized}: sub-analysis {child_id!r} has no path or inline analysis"
                    )

        visit("astra.yaml", "")
        return list(loaded.values())

    def _decision_definitions(
        self, analyses: Iterable[AnalysisDocument]
    ) -> list[DecisionDefinition]:
        definitions: list[DecisionDefinition] = []
        for analysis in analyses:
            decisions = analysis.data.get("decisions") or {}
            records: list[tuple[str, dict[str, Any]]] = []
            if isinstance(decisions, dict):
                for key, value in decisions.items():
                    records.append((str(key), value if isinstance(value, dict) else {}))
            elif isinstance(decisions, list):
                for record in _as_records(decisions):
                    decision_id = _record_id(record)
                    if decision_id:
                        records.append((decision_id, record))
            for decision_id, data in records:
                if data.get("from"):
                    continue
                key = (
                    f"{analysis.qualifier}.{decision_id}"
                    if analysis.qualifier
                    else decision_id
                )
                options_value = data.get("options") or {}
                option_data: dict[str, dict[str, Any]] = {}
                if isinstance(options_value, dict):
                    for option_id, option in options_value.items():
                        option_data[str(option_id)] = (
                            option if isinstance(option, dict) else {}
                        )
                elif isinstance(options_value, list):
                    for option in _as_records(options_value):
                        option_id = _record_id(option)
                        if option_id:
                            option_data[option_id] = option
                default = data.get("default")
                definitions.append(
                    DecisionDefinition(
                        key=key,
                        default=str(default) if default is not None else None,
                        options=list(option_data),
                        option_data=option_data,
                        when=tuple(
                            str(condition) for condition in _as_list(data.get("when"))
                        ),
                    )
                )
        return definitions

    def _named_universes(
        self, analyses: Iterable[AnalysisDocument]
    ) -> dict[str, dict[str, str]]:
        universes: dict[str, dict[str, str]] = {}
        for filename in self.snapshot.universe_files():
            data = self.snapshot.read_yaml(filename)
            universe_id = str(
                data.get("id") or posixpath.splitext(posixpath.basename(filename))[0]
            )
            universes[universe_id] = _flatten_universe(data)
        for analysis in analyses:
            value = analysis.data.get("universes")
            if not value or value == "*":
                continue
            for record in _as_records(value):
                universe_id = _record_id(record)
                if universe_id:
                    universes[universe_id] = _flatten_universe(record)
        return universes

    def _multiverse_members(
        self,
        analyses: Iterable[AnalysisDocument],
        decisions: list[DecisionDefinition],
        named_universes: dict[str, dict[str, str]],
    ) -> dict[str, list[str]]:
        definitions: list[dict[str, Any]] = []
        for analysis in analyses:
            definitions.extend(_as_records(analysis.data.get("multiverses")))
        members: dict[str, list[str]] = {}
        for record in definitions:
            multiverse_id = _record_id(record)
            if not multiverse_id:
                continue
            universe_spec = record.get("universes", "*")
            if universe_spec == "*":
                generated = self._cartesian_universes(decisions, multiverse_id)
                for universe_id, selection in generated.items():
                    if universe_id in named_universes:
                        if named_universes[universe_id] != selection:
                            self.warnings.append(
                                f"generated universe {universe_id!r} conflicts with a named universe"
                            )
                            continue
                    named_universes.setdefault(universe_id, selection)
                members[multiverse_id] = list(generated)
            elif isinstance(universe_spec, list):
                ids: list[str] = []
                for item in universe_spec:
                    if isinstance(item, str):
                        ids.append(item)
                    elif isinstance(item, dict):
                        universe_id = _record_id(item)
                        if universe_id:
                            named_universes.setdefault(
                                universe_id, _flatten_universe(item)
                            )
                            ids.append(universe_id)
                members[multiverse_id] = ids
            elif isinstance(universe_spec, str):
                members[multiverse_id] = [universe_spec]
            else:
                self.warnings.append(
                    f"multiverse {multiverse_id!r} has unsupported universes"
                )
                members[multiverse_id] = []
        return members

    def _cartesian_universes(
        self,
        decisions: list[DecisionDefinition],
        multiverse_id: str,
    ) -> dict[str, dict[str, str]]:
        if not decisions or any(
            not [
                option
                for option in decision.options
                if not decision.option_data[option].get("excluded", False)
            ]
            for decision in decisions
        ):
            return {}
        generated: dict[str, dict[str, str]] = {}
        choices = [
            [
                option
                for option in decision.options
                if not decision.option_data[option].get("excluded", False)
            ]
            for decision in decisions
        ]
        seen: set[tuple[tuple[str, str], ...]] = set()
        for values in itertools.product(*choices):
            full_selection = {
                decision.key: value
                for decision, value in zip(decisions, values, strict=True)
            }
            active_keys = {decision.key for decision in decisions if not decision.when}
            changed = True
            while changed:
                changed = False
                active_selection = {
                    key: value
                    for key, value in full_selection.items()
                    if key in active_keys
                }
                for decision in decisions:
                    if decision.key in active_keys or not decision.when:
                        continue
                    if _conditions_match(decision.when, active_selection):
                        active_keys.add(decision.key)
                        changed = True
            selection = {
                decision.key: full_selection[decision.key]
                for decision in decisions
                if decision.key in active_keys
            }
            selection_key = tuple(selection.items())
            if selection_key in seen:
                continue
            if not _valid_selection(selection, decisions):
                continue
            seen.add(selection_key)
            universe_id = f"{multiverse_id}_{len(generated) + 1:04d}"
            generated[universe_id] = selection
        return generated

    def _output_location(
        self, output: dict[str, Any]
    ) -> tuple[str, str, str | None] | None:
        # Provisional accepted forms:
        #   path: results/{universe}/{output}.json
        #   location: results/{universe}/{output}.json
        #   location: {path: ..., kind: file, context: universe}
        #   artifact: {path: ..., kind: directory}
        value: Any = None
        if "path" in output:
            value = output["path"]
        elif "location" in output:
            value = output["location"]
        elif "artifact" in output:
            value = output["artifact"]
        elif "filename" in output:
            value = output["filename"]
        if value is None:
            return None
        kind = str(output.get("artifact_kind", "file"))
        context: str | None = None
        if isinstance(value, str):
            path = value
        elif isinstance(value, dict):
            path_value = (
                value.get("path") or value.get("filename") or value.get("location")
            )
            if not path_value:
                return None
            path = str(path_value)
            kind = str(value.get("kind", value.get("type", kind)))
            context_value = value.get("context") or value.get("scope")
            context = str(context_value) if context_value else None
        else:
            return None
        kind = {
            "dir": "directory",
            "folder": "directory",
            "tree": "directory",
            "blob": "file",
        }.get(kind, kind)
        if path.endswith("/"):
            kind = "directory"
        if kind not in {"file", "directory"}:
            raise SpecError(f"unsupported artifact kind {kind!r}")
        return path, kind, context

    def _contexts_for_output(
        self,
        output: dict[str, Any],
        template: str,
        explicit_context: str | None,
        analysis: AnalysisDocument,
        universes: dict[str, Context],
        multiverses: dict[str, Context],
    ) -> list[Context]:
        context = (explicit_context or "").lower()
        if "{multiverse" in template or context == "multiverse":
            return list(multiverses.values())
        if "{universe" in template or context == "universe":
            return list(universes.values())
        referenced_multiverses = _referenced_multiverses(
            output, analysis.data.get("inputs"), multiverses
        )
        if referenced_multiverses:
            return [multiverses[name] for name in referenced_multiverses]
        if context in {"unscoped", "global", "none"}:
            return [Context.make("unscoped", "default")]
        if universes:
            return list(universes.values())
        return [Context.make("unscoped", "default")]

    def _output_decision_keys(self, output: dict[str, Any], qualifier: str) -> set[str]:
        result: set[str] = set()
        for value in output.get("decisions") or []:
            key = str(value)
            if "." not in key and qualifier:
                key = f"{qualifier}.{key}"
            result.add(key)
        return result

    def _expand_location(
        self,
        *,
        template: str,
        analysis: AnalysisDocument,
        output_id: str,
        context: Context,
    ) -> str:
        decisions = context.decision_dict()

        def replace(match: re.Match[str]) -> str:
            key = match.group(1)
            if key in {"universe", "universe.id"}:
                return context.id
            if key in {"multiverse", "multiverse.id"}:
                return context.id
            if key in {"context", "context.id"}:
                return context.id
            if key == "output":
                return output_id
            if key == "analysis":
                return analysis.qualifier or "root"
            if key.startswith("decisions."):
                decision = key.removeprefix("decisions.")
                resolved = _resolve_decision_key(decision, decisions)
                if resolved is None:
                    raise SpecError(
                        f"{analysis.filename}: location for {output_id!r} references "
                        f"unknown decision {decision!r}"
                    )
                return decisions[resolved]
            raise SpecError(
                f"{analysis.filename}: unsupported artifact location placeholder {{{key}}}"
            )

        expanded = _TEMPLATE.sub(replace, template)
        return _join_repo(analysis.directory, expanded).rstrip("/")


def _as_records(value: Any) -> list[dict[str, Any]]:
    if value is None:
        return []
    if isinstance(value, list):
        return [record for record in value if isinstance(record, dict)]
    if isinstance(value, dict):
        records: list[dict[str, Any]] = []
        for key, item in value.items():
            if isinstance(item, dict):
                record = dict(item)
            else:
                record = {"value": item}
            record.setdefault("id", str(key))
            records.append(record)
        return records
    return []


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _record_id(record: Mapping[str, Any]) -> str | None:
    value = record.get("id") or record.get("name")
    return str(value) if value is not None else None


def _normalize_repo_path(path: str) -> str:
    normalized = posixpath.normpath(path.replace("\\", "/"))
    if normalized.startswith("/") or normalized == ".." or normalized.startswith("../"):
        raise SpecError(f"artifact path escapes the repository: {path!r}")
    return normalized


def _join_repo(directory: str, path: str) -> str:
    if path.startswith("/"):
        raise SpecError(f"artifact path must be repository-relative: {path!r}")
    return _normalize_repo_path(posixpath.join(directory, path))


def _flatten_universe(data: Mapping[str, Any], prefix: str = "") -> dict[str, str]:
    result: dict[str, str] = {}
    decisions = data.get("decisions") or {}
    if isinstance(decisions, dict):
        for key, value in decisions.items():
            qualified = f"{prefix}.{key}" if prefix else str(key)
            result[qualified] = str(value)
    analyses = data.get("analyses") or {}
    if isinstance(analyses, dict):
        items = analyses.items()
    elif isinstance(analyses, list):
        items = ((_record_id(record), record) for record in _as_records(analyses))
    else:
        items = ()
    for analysis_id, analysis in items:
        if not analysis_id or not isinstance(analysis, dict):
            continue
        child_prefix = f"{prefix}.{analysis_id}" if prefix else str(analysis_id)
        result.update(_flatten_universe(analysis, child_prefix))
    return result


def _resolve_decision_key(requested: str, decisions: Mapping[str, str]) -> str | None:
    if requested in decisions:
        return requested
    candidates = [key for key in decisions if key.endswith(f".{requested}")]
    return candidates[0] if len(candidates) == 1 else None


def _constraint_pairs(value: Any) -> list[tuple[str, str]]:
    if value is None:
        return []
    values = value if isinstance(value, list) else [value]
    pairs: list[tuple[str, str]] = []
    for item in values:
        if isinstance(item, str) and "." in item:
            decision, option = item.rsplit(".", 1)
            pairs.append((decision, option))
        elif isinstance(item, dict):
            decision = item.get("decision")
            option = item.get("option")
            if decision is not None and option is not None:
                pairs.append((str(decision), str(option)))
    return pairs


def _valid_selection(
    selection: Mapping[str, str], decisions: list[DecisionDefinition]
) -> bool:
    for decision in decisions:
        chosen = selection.get(decision.key)
        if chosen is None:
            continue
        data = decision.option_data.get(chosen, {})
        for required_decision, required_option in _constraint_pairs(
            data.get("requires")
        ):
            resolved = _resolve_decision_key(required_decision, selection)
            if resolved is None or selection[resolved] != required_option:
                return False
        for incompatible_decision, incompatible_option in _constraint_pairs(
            data.get("incompatible_with")
        ):
            resolved = _resolve_decision_key(incompatible_decision, selection)
            if resolved is not None and selection[resolved] == incompatible_option:
                return False
        excluded = data.get("excluded")
        if excluded is True:
            return False
    return True


def _conditions_match(conditions: Any, selection: Mapping[str, str]) -> bool:
    for raw_condition in _as_list(conditions):
        condition = str(raw_condition)
        negated = condition.startswith("~")
        reference = condition[1:] if negated else condition
        if "." not in reference:
            return False
        requested_decision, option = reference.rsplit(".", 1)
        resolved = _resolve_decision_key(requested_decision, selection)
        selected = resolved is not None and selection[resolved] == option
        if selected == negated:
            return False
    return True


def _referenced_multiverses(
    output: Mapping[str, Any],
    analysis_inputs: Any,
    multiverses: Mapping[str, Context],
) -> list[str]:
    output_input_ids: set[str] = set()
    for value in output.get("inputs") or []:
        if isinstance(value, str):
            output_input_ids.add(value)
        elif isinstance(value, dict):
            input_id = _record_id(value)
            if input_id:
                output_input_ids.add(input_id)
    relevant_inputs = [
        record
        for record in _as_records(analysis_inputs)
        if not output_input_ids or _record_id(record) in output_input_ids
    ]
    serialized = f"{output!s} {relevant_inputs!s}"
    references = set(re.findall(r"@([a-z][a-z0-9_-]*)", serialized))
    return [name for name in multiverses if name in references]
