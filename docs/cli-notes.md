# `astraquery` CLI notes

Status: working notes for the implemented `0.1.x` CLI.

## Mental model

`astraquery` searches committed ASTRA output artifacts. It reconstructs the
ASTRA declaration and universe context at each commit, resolves the declared
artifact path, and compares the corresponding Git object.

A stored artifact version is identified by:

1. its fully qualified ASTRA output ID;
2. its universe, multiverse, or unscoped context;
3. its repository-relative path; and
4. its Git blob ID for a file or tree ID for a directory.

The default result is a **change event**. An artifact is listed at the commit
where its content first appears or changes. Later commits that contain the same
Git object at the same declared location are omitted.

Consequences:

- An unrelated commit does not produce another result.
- Restoring older bytes after an intervening change is a new event.
- A merge is not a new event when either parent already contains that version.
- `commit` is the commit associated with the event.
- `git_oid` is the content identity of the file or directory, not the SHA of
  `astra.yaml`.
- The commit association does not prove which code produced the artifact.
  Computational provenance remains a matter of trust and independent
  reproduction.

Use `--occurrences` when every commit containing an artifact is wanted instead
of change events.

## Installation and invocation

Install from the repository:

```sh
python -m pip install .
```

For development:

```sh
python -m pip install -e .
```

The global repository option comes before the command:

```sh
astraquery -C path/to/repository list sigma_c
```

Without `-C`, the tool discovers the repository from the current directory.

## Commands

| Command | Purpose | Output |
| --- | --- | --- |
| `list [ARTIFACT]` | List matching artifact versions | JSON Lines by default |
| `exists ARTIFACT` | Test whether a match exists | Exit status; normally silent |
| `cat ARTIFACT` | Concatenate matching file contents | Raw bytes |
| `archive ARTIFACT` | Package file or directory matches | Deterministic tar stream |
| `save ARTIFACT DEST` | Extract matches into a stable directory layout | Files plus metadata |

`list` without an artifact lists all declared artifacts found in the selected
history.

## Artifact names

At the root of an analysis, the artifact name is the output ID:

```sh
astraquery list posterior
```

Outputs in sub-analyses use the analysis path:

```sh
astraquery list inference.posterior
```

A short name is accepted only when it resolves to one fully qualified output.
If `posterior` exists in multiple sub-analyses, the query fails and reports the
available qualified names.

A context can be attached to the artifact with `@`:

```sh
astraquery list posterior@baseline
astraquery list fit_metric@full_multiverse
```

For a universe artifact, `@full_multiverse` also matches universes that belong
to that multiverse.

## Git history selection

With no history flags, every commit reachable from every local branch and tag
is scanned. Remote-tracking branches are not included.

The selectors are repeatable:

```sh
astraquery list posterior --branch main
astraquery list posterior --branch 'experiment/*'
astraquery list posterior --tag 'paper-v*'
astraquery list posterior --ref HEAD~20 --ref archived-analysis
```

Supplying any branch, tag, or explicit revision selector restricts the scan to
the selected histories.

`--current` and `--at REV` answer a different question: which version is
present at a repository state?

```sh
astraquery list posterior --current
astraquery list posterior --at paper-v2
```

The returned `commit` is still the commit that introduced the version, not
necessarily `HEAD` or `paper-v2`.

Use occurrences to name every containing commit:

```sh
astraquery list posterior --occurrences
astraquery list posterior --at paper-v2 --occurrences
```

Results are newest first. `--reverse` returns oldest first and `--limit N`
applies after filtering and ordering.

## ASTRA context selection

Historical universe names:

```sh
astraquery list posterior --universe baseline
astraquery list posterior --universe baseline,robust
```

This matches artifacts whose universe was named `baseline` at the artifact's
commit. It does not reinterpret an old artifact using the present definition
of `baseline`.

To use the decision selection of a universe as it is currently defined at
`HEAD`:

```sh
astraquery list posterior --current-universe baseline
```

Multiverse membership:

```sh
astraquery list fit_metric --multiverse full_multiverse
```

This matches both a multiverse-context aggregate and per-universe artifacts
whose generated universes belong to that multiverse.

Partial decision selection:

```sh
astraquery list posterior \
  --decision model=robust \
  --decision exclusion_rule=strict
```

Every supplied pair must match exactly. A short decision ID is accepted only
when it is unique in that universe context.

The Git and ASTRA selectors compose:

```sh
astraquery list p_value \
  --tag 'paper-v*' \
  --multiverse full_multiverse \
  --decision estimator=ols
```

## Listing and machine-readable records

JSON Lines is the default:

```sh
astraquery list posterior
```

Each line records:

- artifact identity, output type, path, and file/directory kind;
- the declaring `astra.yaml`;
- Git content ID and introduction commit;
- commit time, author, subject, and containing refs;
- context kind and ID;
- the full universe decision selection;
- multiverse memberships; and
- the subset of decisions declared on that output.

For interactive inspection:

```sh
astraquery list posterior --format table
astraquery list posterior --format table --show-decisions
```

JSON Lines composes with ordinary data tools:

```sh
astraquery list p_value |
  jq -r '[.commit, .context.id, .context.decisions.model, .path] | @tsv'
```

The CLI intentionally does not implement JSON-, CSV-, or table-specific value
queries. Retrieve the artifact and use `jq`, Python, R, DuckDB, or another
domain-appropriate tool.

## Existence checks

`exists` is designed for scripts and agents:

```sh
if astraquery exists posterior --current --decision model=robust; then
  echo "No rerun needed"
fi
```

Print the number of historical matches when useful:

```sh
astraquery exists posterior --count
```

## Reading and extracting

`cat` concatenates matching file bytes in normal query order:

```sh
astraquery cat summary --current | jq .
astraquery cat coefficient --reverse --separator $'\n'
```

It rejects directory-valued outputs. There is no separate `pipe` command;
`cat` and `archive` supply the composable streams.

For one or more files or directories:

```sh
astraquery archive figures --current | tar -tf -
astraquery archive posterior --gzip -o posterior-history.tar.gz
```

Tar entry metadata and gzip timestamps are normalized so identical queries
produce identical archives.

To materialize matches:

```sh
astraquery save posterior ./history
```

The layout is:

```text
<artifact>/<context>/<commit>/
├── .astraquery.json
└── <original file or directory name>
```

`.astraquery.json` is the same metadata record produced by `list`. Existing
files are protected unless `--force` is passed.

## Exit status and diagnostics

| Status | Meaning |
| --- | --- |
| `0` | At least one match was found and the command succeeded |
| `1` | The query was valid but found no matches |
| `2` | Invalid query, ASTRA interpretation error, Git error, or extraction error |

Warnings are written to standard error, leaving JSON and raw artifact streams
clean. `--quiet-warnings` suppresses them.

## Common scientific workflows

### Audit for specification searching

```sh
astraquery list p_value --multiverse full_multiverse > p-value-history.jsonl
astraquery cat p_value --multiverse full_multiverse --separator $'\n' |
  jq -s .
```

The first command preserves commit and decision metadata; the second retrieves
the stored values for a downstream audit.

### Sensitivity analysis

```sh
astraquery archive model_summary --multiverse full_multiverse |
  tar -xf - -C /tmp/model-summaries
```

The extracted metadata keeps every summary attached to its universe decisions.

### Avoid unnecessary recomputation

```sh
astraquery exists posterior \
  --current \
  --decision model=robust \
  --decision prior=weak
```

### Recover the record used for a publication

```sh
astraquery save figure1 ./paper-record --at paper-v1
```

## Current scope

- Ordinary local Git repositories only
- Local branches and tags
- On-demand scans; no index or database
- Committed artifacts only
- File and directory outputs
- ASTRA locations supplied by the provisional format

At the expected scale of thousands of commits and artifact versions, the MVP
prefers a transparent Git scan. An index can be added later without changing
the query or record model.

