from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .errors import AstraQueryError, QueryError
from .export import archive_matches, save_matches
from .git import GitRepository
from .model import Match
from .query import QueryOptions, QueryResult, QueryService


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="astraquery",
        description="Query historical ASTRA artifacts stored in Git.",
    )
    parser.add_argument(
        "-C",
        "--repo",
        default=".",
        help="path inside the Git repository (default: current directory)",
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    list_parser = subparsers.add_parser(
        "list", help="list artifact change events as JSON Lines"
    )
    _add_query_arguments(list_parser, artifact_required=False)
    list_parser.add_argument(
        "--format",
        choices=("jsonl", "table"),
        default="jsonl",
        help="output format (default: jsonl)",
    )
    list_parser.add_argument(
        "-d",
        "--show-decisions",
        action="store_true",
        help="include decisions in table output (JSONL always includes them)",
    )

    exists_parser = subparsers.add_parser(
        "exists", help="exit successfully if at least one artifact matches"
    )
    _add_query_arguments(exists_parser, artifact_required=True)
    exists_parser.add_argument(
        "--count", action="store_true", help="print the number of matches"
    )

    cat_parser = subparsers.add_parser(
        "cat", help="concatenate matching historical file artifacts"
    )
    _add_query_arguments(cat_parser, artifact_required=True)
    cat_parser.add_argument(
        "--separator",
        default="",
        help="text inserted between multiple files (default: none)",
    )

    archive_parser = subparsers.add_parser(
        "archive",
        help="write matching files or directories as a deterministic tar stream",
    )
    _add_query_arguments(archive_parser, artifact_required=True)
    archive_parser.add_argument(
        "-o",
        "--output",
        default="-",
        help="archive path, or - for stdout (default: -)",
    )
    archive_parser.add_argument(
        "--gzip", action="store_true", help="gzip-compress the tar stream"
    )
    archive_parser.add_argument(
        "--force",
        action="store_true",
        help="overwrite an existing archive file",
    )

    save_parser = subparsers.add_parser(
        "save", help="save matching artifacts and metadata into a directory"
    )
    _add_query_arguments(save_parser, artifact_required=True)
    save_parser.add_argument("destination", help="destination directory")
    save_parser.add_argument(
        "--force",
        action="store_true",
        help="overwrite files already present in the destination",
    )
    return parser


def _add_query_arguments(
    parser: argparse.ArgumentParser, *, artifact_required: bool
) -> None:
    parser.add_argument(
        "artifact",
        nargs=None if artifact_required else "?",
        help="output id, qualified output id, or output@context",
    )
    refs = parser.add_argument_group("Git history")
    refs.add_argument(
        "--branch",
        action="append",
        default=[],
        metavar="GLOB",
        help="scan matching local branch (repeatable)",
    )
    refs.add_argument(
        "--tag",
        action="append",
        default=[],
        metavar="GLOB",
        help="scan matching local tag (repeatable)",
    )
    refs.add_argument(
        "--ref",
        action="append",
        default=[],
        metavar="REV",
        help="scan an explicit Git revision (repeatable)",
    )
    target = refs.add_mutually_exclusive_group()
    target.add_argument(
        "--current",
        action="store_true",
        help="show the versions present at HEAD",
    )
    target.add_argument(
        "--at",
        metavar="REV",
        help="show the versions present at a revision",
    )
    refs.add_argument(
        "--occurrences",
        action="store_true",
        help="show every commit occurrence instead of change events",
    )

    contexts = parser.add_argument_group("ASTRA context")
    contexts.add_argument(
        "-u",
        "--universe",
        action="append",
        default=[],
        metavar="ID[,ID...]",
        help="match historical universe id (repeatable)",
    )
    contexts.add_argument(
        "--multiverse",
        action="append",
        default=[],
        metavar="ID[,ID...]",
        help="match a multiverse or one of its member universes",
    )
    contexts.add_argument(
        "--decision",
        action="append",
        default=[],
        metavar="DECISION=OPTION",
        help="require a historical decision selection (repeatable)",
    )
    contexts.add_argument(
        "--current-universe",
        metavar="ID",
        help="match the decision selection of the named universe at HEAD",
    )

    display = parser.add_argument_group("result selection")
    display.add_argument(
        "--reverse",
        action="store_true",
        help="return oldest results first (default: newest first)",
    )
    display.add_argument(
        "--limit",
        type=_positive_int,
        help="return at most this many matches",
    )
    display.add_argument(
        "--quiet-warnings",
        action="store_true",
        help="do not print ASTRA interpretation warnings",
    )


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        repository = GitRepository(args.repo)
        options = _query_options(args)
        result = QueryService(repository).search(options)
        if not args.quiet_warnings:
            _print_warnings(result)
        if not result.matches:
            return 1
        if args.command == "list":
            _list_matches(result.matches, args)
        elif args.command == "exists":
            if args.count:
                print(len(result.matches))
        elif args.command == "cat":
            _cat_matches(repository, result.matches, args.separator)
        elif args.command == "archive":
            _archive(repository, result.matches, args)
        elif args.command == "save":
            save_matches(
                repository,
                result.matches,
                Path(args.destination),
                force=args.force,
            )
        else:
            parser.error(f"unknown command: {args.command}")
        return 0
    except BrokenPipeError:
        try:
            sys.stdout.close()
        except OSError:
            pass
        return 0
    except AstraQueryError as exc:
        print(f"astraquery: {exc}", file=sys.stderr)
        return 2


def _query_options(args: argparse.Namespace) -> QueryOptions:
    decisions = [_parse_decision(value) for value in args.decision]
    at = "HEAD" if args.current else args.at
    return QueryOptions(
        artifact=args.artifact,
        branches=args.branch,
        tags=args.tag,
        refs=args.ref,
        universes=args.universe,
        multiverses=args.multiverse,
        decisions=decisions,
        current_universe=args.current_universe,
        at=at,
        occurrences=args.occurrences,
        reverse=args.reverse,
        limit=args.limit,
    )


def _parse_decision(value: str) -> tuple[str, str]:
    if "=" not in value:
        raise QueryError(f"invalid decision filter {value!r}; expected DECISION=OPTION")
    decision, option = value.split("=", 1)
    if not decision or not option:
        raise QueryError(f"invalid decision filter {value!r}; expected DECISION=OPTION")
    return decision, option


def _positive_int(value: str) -> int:
    parsed = int(value)
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return parsed


def _print_warnings(result: QueryResult) -> None:
    for warning in result.warnings:
        print(f"astraquery: warning: {warning}", file=sys.stderr)


def _list_matches(matches: list[Match], args: argparse.Namespace) -> None:
    if args.format == "jsonl":
        for match in matches:
            print(
                json.dumps(
                    match.to_dict(),
                    sort_keys=True,
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            )
        return
    rows: list[list[str]] = []
    headings = ["COMMIT", "ARTIFACT", "CONTEXT", "TYPE", "PATH"]
    if args.show_decisions:
        headings.append("DECISIONS")
    for match in matches:
        materialization = match.stored.materialization
        row = [
            match.commit[:12],
            materialization.artifact,
            f"{materialization.context.kind}:{materialization.context.id}",
            materialization.output_type,
            materialization.path,
        ]
        if args.show_decisions:
            row.append(
                ",".join(
                    f"{key}={value}" for key, value in materialization.context.decisions
                )
                or "-"
            )
        rows.append(row)
    _print_table(headings, rows)


def _print_table(headings: list[str], rows: list[list[str]]) -> None:
    widths = [
        max(len(headings[index]), *(len(row[index]) for row in rows))
        for index in range(len(headings))
    ]
    print(
        "  ".join(
            heading.ljust(widths[index]) for index, heading in enumerate(headings)
        ).rstrip()
    )
    for row in rows:
        print(
            "  ".join(
                value.ljust(widths[index]) for index, value in enumerate(row)
            ).rstrip()
        )


def _cat_matches(
    repository: GitRepository,
    matches: list[Match],
    separator: str,
) -> None:
    directories = [
        match.stored.materialization.path
        for match in matches
        if match.stored.materialization.artifact_kind != "file"
    ]
    if directories:
        raise QueryError(
            "cat accepts only file artifacts; use archive for " + ", ".join(directories)
        )
    stream = sys.stdout.buffer
    encoded_separator = separator.encode()
    for index, match in enumerate(matches):
        if index:
            stream.write(encoded_separator)
        stream.write(repository.blob(match.stored.oid))
    stream.flush()


def _archive(
    repository: GitRepository,
    matches: list[Match],
    args: argparse.Namespace,
) -> None:
    if args.output == "-":
        archive_matches(repository, matches, sys.stdout.buffer, gzip=args.gzip)
        return
    destination = Path(args.output)
    if destination.exists() and not args.force:
        raise QueryError(f"refusing to overwrite {destination}; pass --force")
    destination.parent.mkdir(parents=True, exist_ok=True)
    mode = "wb"
    with destination.open(mode) as stream:
        archive_matches(repository, matches, stream, gzip=args.gzip)


if __name__ == "__main__":
    raise SystemExit(main())
