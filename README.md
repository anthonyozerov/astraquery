# astraquery

`astraquery` is an experimental CLI trying to implement one part of the system
sketched in [AAI4ScienceDeveloperSummit issue
#16](https://github.com/LightconeResearch/AAI4ScienceDeveloperSummit/issues/16):
**“make queries over a git repo.”**

The experiment asks whether a repository containing ASTRA-described analyses
can also act as a queryable store of versioned scientific artifacts.
`astraquery` scans Git history, reconstructs the ASTRA context at each commit,
and exposes declared output versions as structured records. It can then list,
test for, read, archive, or save the matching artifacts. Its default output is
JSON Lines so that it composes with shell tools, programs, and agents.

## Where it fits

`astraquery` is one small component of a broader proposed workflow:

1. [ASTRA](https://github.com/LightconeResearch/astra-spec) describes an
   analysis's inputs, outputs, and consequential methodological decisions.
2. [ASTRA RFC
   #52](https://github.com/LightconeResearch/astra-spec/issues/52) proposes
   addressable universes and multiverses, allowing an analysis to aggregate and
   compare the same artifact across different decision configurations.
3. Git repositories hold the evolving analysis specification, code, and
   materialized artifacts. `astraquery` experiments with the local query and
   retrieval primitive over that history.
4. [ASTRA RFC
   #55](https://github.com/LightconeResearch/astra-spec/issues/55) proposes
   references to ASTRA artifacts in other repositories and at specific Git
   revisions. A broader system could fetch or resolve those repositories and
   use a query primitive like this one to find and retrieve the referenced
   artifacts.

This CLI focuses on the third piece and prototypes enough of the proposed ASTRA
semantics to query multiverse artifacts. It does not currently clone or fetch
remote repositories, resolve the cross-repository references proposed in RFC
#55, or execute ASTRA recipes.

## Experimental status

This is an MVP and a design probe, not a stable ASTRA interface:

- It scans local Git history on demand and keeps no index or database.
- Its multiverse behavior follows the proposal in RFC #52.
- ASTRA does not yet standardize output locations, so the CLI uses the
  provisional location field described below.
- A commit association shows where declared bytes appeared or changed; it does
  not prove which recipe produced them.

## Design notes

- [CLI usage and query semantics](docs/cli-notes.md)
- [Proposed ASTRA artifact-location format](docs/proposed-astra-artifacts.md)

The first document is a practical command reference. The second separates the
syntax this experiment implements today from the parts that still need to be
settled in the ASTRA specification.

## Questions this experiment explores

Scientific questions are often questions about the history of an artifact, not
only its current value:

- Have we already computed this result under these decisions?
- How sensitive was the result to a methodological choice?
- Did the result cross a threshold only after trying several specifications?
- Which earlier results disagree with the current one?
- Is an apparently new request already represented in another branch or tag?

The goal is to discover whether making artifact versions, their ASTRA decision
contexts, and the commits that introduced them available as structured data is
a useful foundation for answering these questions.

## Installation

From this repository:

```sh
python -m pip install .
```

For development:

```sh
python -m pip install -e .
```

Python 3.11 or newer and PyYAML 6 or newer are required.

## The provisional ASTRA location field

The current ASTRA schema does not declare where an executor materializes an
output. `astraquery` therefore assumes the planned output-location extension.
The adapter for this field is isolated in `astraquery.spec`; its spelling can be
changed when the ASTRA field is standardized.

The recommended provisional form is:

```yaml
outputs:
  - id: sigma_c
    type: metric
    decisions: [model, exclusion_rule]
    location:
      path: results/universes/{universe}/sigma_c.json
      kind: file

  - id: figures
    type: data
    location:
      path: results/universes/{universe}/figures
      kind: directory
```

Aggregate outputs can use a multiverse location:

```yaml
inputs:
  - id: all_metrics
    type: analysis
    from: sigma_c@full_multiverse

outputs:
  - id: sensitivity_figure
    type: figure
    inputs: [all_metrics]
    location:
      path: results/multiverses/{multiverse}/sensitivity.png
      kind: file

multiverses:
  - id: full_multiverse
    universes: "*"
```

An output that has neither a universe nor a multiverse context can say so
explicitly:

```yaml
location:
  path: results/shared/codebook
  kind: directory
  context: unscoped
```

Paths are relative to the `astra.yaml` that declares the output. Supported
placeholders are `{universe}`, `{multiverse}`, `{context}`, `{output}`,
`{analysis}`, and `{decisions.<id>}`. The shorter forms `path: ...`,
`location: ...`, `filename: ...`, and `artifact: {path: ...}` are also accepted
for ease of migration.

Without a declared location, an output is skipped and a warning is written to
standard error. This is deliberate: guessing from filenames would make
historical queries unreliable.

## Querying

By default, `astraquery` scans every commit reachable from every local branch
and tag. It emits one result when a declared artifact first appears or its Git
content identity changes:

```sh
astraquery list sigma_c
astraquery list fig1 --format table
astraquery list sigma_c --format table --show-decisions
```

Unchanged descendant commits are omitted. If old bytes are restored after an
intervening change, the restoration is a new event. A merge does not create a
duplicate event when either parent already contains that artifact version.

An output ID can be qualified by its sub-analysis path. A short ID works only
when it is unique:

```sh
astraquery list inference.posterior
```

An ASTRA context can be attached to the identity or supplied as a filter:

```sh
astraquery list sigma_c@baseline
astraquery list sigma_c --universe baseline
astraquery list sigma_c --universe baseline,robust
astraquery list sigma_c --multiverse full_multiverse
astraquery list sigma_c --decision model=linear --decision exclusion_rule=strict
```

`--universe baseline` matches artifacts historically named `baseline`, even if
that universe's decisions changed later. To use the decisions of the universe
currently named `baseline` as the search selection:

```sh
astraquery list sigma_c --current-universe baseline
```

Decision filters are exact for every supplied `DECISION=OPTION` pair. A short
decision ID is accepted only when it identifies one decision in that context.

Restrict the Git history with repeatable branch, tag, or revision filters:

```sh
astraquery list sigma_c --branch main
astraquery list sigma_c --branch 'experiment/*'
astraquery list sigma_c --tag 'paper-v*'
astraquery list sigma_c --ref HEAD~20
```

Show only the versions present at a particular point:

```sh
astraquery list sigma_c --current
astraquery list sigma_c --at paper-v2
```

These still report the commit that introduced the version. To enumerate the
artifact at every commit, including unchanged occurrences:

```sh
astraquery list sigma_c --occurrences
```

Results are newest first. Use `--reverse` or `--limit N` to change result
selection.

## Programmatic output

`list` defaults to one compact JSON object per line. A record includes:

```json
{
  "artifact": "sigma_c",
  "output_type": "metric",
  "artifact_kind": "file",
  "path": "results/universes/baseline/sigma_c.json",
  "analysis_file": "astra.yaml",
  "git_oid": "Git blob or tree object id",
  "commit": "commit that introduced this version",
  "committed_at": "ISO-8601 timestamp",
  "author": {"name": "A Scientist", "email": "scientist@example.org"},
  "message": "commit subject",
  "refs": ["refs/heads/main", "refs/tags/paper-v2"],
  "context": {
    "kind": "universe",
    "id": "baseline",
    "decisions": {"model": "linear"},
    "multiverses": ["full_multiverse"]
  },
  "parameter_decisions": {"model": "linear"}
}
```

`git_oid` identifies the file blob or directory tree. It is not the SHA of
`astra.yaml`; `commit` identifies the complete repository state.

For example, inspect prior numeric results with `jq`:

```sh
astraquery list sigma_c |
  jq -r 'select(.context.decisions.model == "linear") | [.commit, .path] | @tsv'
```

`exists` is quiet and uses its exit status, with an optional count:

```sh
astraquery exists sigma_c --decision model=robust
astraquery exists sigma_c --current
astraquery exists sigma_c --count
```

## Reading and extracting artifacts

`cat` writes matching file bytes in query order, like Unix `cat`. It never
accepts a directory-valued output:

```sh
astraquery cat summary --current | jq .
astraquery cat coefficient --reverse --separator $'\n'
```

For multiple files or a directory, use a deterministic tar stream:

```sh
astraquery archive figures --current | tar -xOf -
astraquery archive sigma_c --gzip --output sigma-history.tar.gz
```

Or save artifacts into a stable directory structure:

```sh
astraquery save sigma_c ./history
```

The layout is:

```text
<artifact>/<context>/<commit>/
├── .astraquery.json
└── <original file or directory name>
```

The metadata file contains the same record emitted by `list`, including the
decisions. Existing files are not overwritten unless `--force` is supplied.

## Exit status

- `0`: at least one artifact matched and the command succeeded
- `1`: the query was valid but found no artifacts
- `2`: invalid arguments, ASTRA interpretation errors, Git errors, or unsafe
  extraction

Warnings go to standard error and can be suppressed with `--quiet-warnings`.

## Multiverse behavior

The MVP understands the proposed ASTRA multiverse model:

- `multiverses: [{id: ..., universes: "*"}]`
- constrained Cartesian expansion
- excluded options
- `requires` and `incompatible_with`
- conditional decisions and outputs via `when`
- aggregate `artifact@multiverse` inputs

Generated universe IDs follow the current proposal:
`<multiverse_id>_0001`, `<multiverse_id>_0002`, and so on.

## Development

Run the test suite without installing the package:

```sh
PYTHONPATH=src python -m unittest discover -s tests -v
```

The tests create ordinary temporary Git repositories and cover branches, tags,
merges, reverts, occurrences, named universes, multiverses, conditional
decisions, ambiguous nested outputs, raw reads, archives, and saved metadata.
