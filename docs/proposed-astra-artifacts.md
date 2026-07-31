# Draft ASTRA artifact-location proposal

Status: design notes, not an accepted ASTRA specification.

As checked against the installed ASTRA schema on 2026-07-30:

- `Output` declares scientific identity, type, inputs, decisions, activation,
  and recipe, but no on-disk output location.
- `Recipe.command` contains `{output}`, whose concrete path is selected by the
  executor.
- `Multiverse` is not yet an installed schema term.

The multiverse syntax in these notes follows the development proposal in
[ASTRA issue #52](https://github.com/LightconeResearch/astra-spec/issues/52).
The artifact-location field is an additional proposal motivated by historical
artifact queries.

## Goal

Give an ASTRA output a deterministic repository location so a scientist, agent,
or tool can find the output without executing the recipe or guessing from
filenames.

The declaration should:

- work at any Git commit;
- cover files and directories;
- distinguish universe, multiverse aggregate, and unscoped outputs;
- compose with nested analyses;
- remain human-readable;
- preserve ASTRA's asset-centric model; and
- leave recipe execution to the runner.

It is not intended to:

- prove that the declared recipe produced the committed bytes;
- store a redundant checksum in `astra.yaml`;
- prescribe a programming language or executor;
- model remote object stores in the initial version; or
- make file format a methodological decision.

Git provides the stored blob or tree identity. Trust and independent
reproduction provide assurance about how the result was computed.

## Working canonical syntax

The current recommendation is an `Output.location` mapping:

```yaml
outputs:
  - id: sigma_c
    type: metric
    description: Posterior estimate of sigma_c.
    inputs: [catalog]
    decisions: [model, exclusion_rule]
    location:
      path: results/universes/{universe}/sigma_c.json
      kind: file
      context: universe
    recipe:
      command: >-
        python src/fit.py
        --catalog {inputs.catalog}
        --model {decisions.model}
        --exclusion-rule {decisions.exclusion_rule}
        --output {output}
```

The location is a property of the output, not of the recipe. This follows
ASTRA's existing separation:

- `Output.inputs`, `Output.decisions`, and `Output.when` declare scientific
  provenance and activation.
- `Recipe` declares how to produce the output.
- `Output.location` declares where a materialized output is stored.

### Proposed fields

| Field | Required | Meaning |
| --- | --- | --- |
| `path` | Yes | Templated path to the file or directory |
| `kind` | Yes | `file` or `directory` |
| `context` | Yes | `universe`, `multiverse`, or `unscoped` |

Requiring `kind` and `context` is slightly more verbose than inference, but it
makes the declaration stable for humans and historical tools.

## Contexts and standard locations

The recommended directory layout, relative to the analysis unit containing the
declaring `astra.yaml`, is:

```text
results/
├── universes/
│   └── <universe-id>/
├── multiverses/
│   └── <multiverse-id>/
└── shared/
```

### Universe output

One materialization exists per selected universe:

```yaml
location:
  path: results/universes/{universe}/sigma_c.json
  kind: file
  context: universe
```

`{universe}` is required for a universe-context path. The decisions recorded
for the artifact are the complete universe selection; the output's own
`decisions` list identifies the subset that directly parameterizes it.

### Multiverse aggregate

An output that consumes `artifact@multiverse` inputs is materialized once per
multiverse:

```yaml
outputs:
  - id: sensitivity_figure
    type: figure
    inputs:
      - sigma_c@full_multiverse
    location:
      path: results/multiverses/{multiverse}/sensitivity.png
      kind: file
      context: multiverse
    recipe:
      command: python src/plot_sensitivity.py --inputs {inputs} --output {output}

multiverses:
  - id: full_multiverse
    description: Every valid combination of the analysis decisions.
    universes: "*"
```

`{multiverse}` is required for a multiverse-context path.

The issue #52 proposal gives `universes: "*"` the meaning “constrained
Cartesian product”: select one non-excluded option for every active decision,
then remove combinations that violate `requires` or `incompatible_with`.
Conditional decisions and outputs continue to use ASTRA's existing `when`
rules. Generated universe IDs are deterministic:

```text
full_multiverse_0001
full_multiverse_0002
...
```

### Unscoped output

Some artifacts are genuinely shared and do not vary by universe:

```yaml
location:
  path: results/shared/codebook
  kind: directory
  context: unscoped
```

An unscoped path must not contain `{universe}` or `{multiverse}`.

Use this deliberately. An output should not be marked unscoped merely because
its recipe omits decisions: it may still vary through a universe-specific
upstream input.

## File and directory outputs

A file output names exactly one Git blob:

```yaml
location:
  path: results/universes/{universe}/summary.json
  kind: file
  context: universe
```

A directory output names one Git tree and everything below it:

```yaml
location:
  path: results/universes/{universe}/diagnostics
  kind: directory
  context: universe
```

For the first version, a multi-file artifact should be represented as a
directory. Globs and arbitrary lists of paths add ordering, collision, and
partial-presence questions that are not needed for the principal scientific
uses.

## Path rules

The working rules are:

1. Paths use `/` separators and are relative to the directory containing the
   declaring `astra.yaml`.
2. Absolute paths are invalid.
3. Normalization must not escape the repository.
4. A resolved output location must be unique within an artifact context.
5. A file location must resolve to a Git blob; a directory location must
   resolve to a Git tree.
6. `when` is evaluated before resolving a conditional output.
7. A re-exported output should inherit the target output's location rather than
   declare a second physical copy.

Relative-to-declaring-analysis paths preserve ASTRA's self-similar model: an
external sub-analysis remains a coherent unit when used on its own. Inline
sub-analyses can include `{analysis}` in the path when output IDs would
otherwise collide:

```yaml
location:
  path: results/universes/{universe}/{analysis}/{output}.json
  kind: file
  context: universe
```

## Placeholders

The implementation currently recognizes:

| Placeholder | Value |
| --- | --- |
| `{universe}` or `{universe.id}` | Historical universe ID |
| `{multiverse}` or `{multiverse.id}` | Multiverse ID |
| `{context}` or `{context.id}` | Generic context ID |
| `{output}` | Local output ID |
| `{analysis}` | Qualified analysis path, or `root` |
| `{decisions.<id>}` | Selected option for one decision |

The proposed canonical format should prefer the specific `{universe}` and
`{multiverse}` placeholders. `{context}` is convenient for generic tooling but
less explicit in a human-authored specification.

Decision placeholders in locations should be rare. The universe ID already
names a complete selection, and embedding options in filenames can create
unnecessarily long paths. They remain useful for deliberately
decision-partitioned directories.

## What `astraquery` accepts today

Until the ASTRA field is settled, the parser accepts several migration shapes.
They all resolve to the same internal location model:

```yaml
# Recommended
location:
  path: results/universes/{universe}/metric.json
  kind: file
  context: universe

# Compact
location: results/universes/{universe}/metric.json

# Top-level path
path: results/universes/{universe}/metric.json

# Alternate mapping name
artifact:
  path: results/universes/{universe}/metric.json
  kind: file

# Filename
filename: results/universes/{universe}/metric.json
```

It also accepts `artifact_kind` beside the output and the synonyms `dir`,
`folder`, or `tree` for `directory`.

These aliases are implementation conveniences, not a recommendation that the
eventual ASTRA schema support every spelling. The canonical schema should have
one obvious form.

Location inheritance for re-exported outputs is part of the proposal but is
not yet implemented by `astraquery`. Today, query the qualified source output
in the child analysis.

For backward history in which an output has no location, `astraquery` skips the
output and emits a warning. It does not guess.

## Interaction with Git history

No commit SHA or content hash needs to be recorded in `astra.yaml`.
`astraquery` derives them from Git:

- `commit` identifies the complete repository state where the artifact was
  introduced or changed.
- `git_oid` identifies the stored file blob or directory tree.
- branch and tag reachability is derived from refs.
- unchanged descendant commits are derived by comparing Git object IDs.

This keeps the ASTRA declaration about scientific structure and lets Git remain
the history and content-addressing layer.

## Suggested validation rules

Once standardized, ASTRA validation should check:

- `location` is present for locally produced outputs intended to be committed;
- `path`, `kind`, and `context` use known values;
- placeholders are known and compatible with `context`;
- universe paths contain `{universe}`;
- multiverse paths contain `{multiverse}`;
- unscoped paths contain neither;
- paths are relative and normalize safely;
- two outputs cannot claim the same location in the same context;
- `artifact@multiverse` references name an output and declared multiverse; and
- a location on an aliased output is inherited, not redefined.

Whether every locally produced output must have a location is still a policy
choice. A future schema might permit explicitly transient outputs. If so, that
should be stated directly, for example with `retention: transient`, rather than
inferred from a missing field.

## Open design questions

1. **Field name:** keep `location`, or call the mapping `artifact`?
   `location` is clearer because the parent object is already an Output.
2. **Explicit path versus derived path:** should authors write the complete
   path, or only a filename while ASTRA derives the standard context prefix?
   Explicit paths are easier to inspect historically; derived paths enforce
   stronger repository uniformity.
3. **Path base:** declaring analysis directory, root analysis directory, or Git
   repository root? The working implementation uses the declaring analysis
   directory.
4. **Required context:** should `context` be mandatory or inferred from
   placeholders and `artifact@multiverse` dependencies? The recommendation
   here is to require it.
5. **Re-exports:** should the alias expose the target location verbatim or a
   logical identity that resolves to it?
6. **Transient outputs:** should ASTRA distinguish committed artifacts from
   intermediate executor-only outputs?
7. **Multiple files:** is `kind: directory` sufficient, or is a manifest-valued
   output eventually needed?
8. **Stable identity:** output paths and IDs currently define identity.
   A future output UUID could allow renames without creating a new identity,
   but it is unnecessary for the MVP.
9. **Result sidecars:** should runners write a standardized metadata JSON next
   to every output? Git plus historical `astra.yaml` is sufficient for
   `astraquery`, but sidecars may help tools outside Git.

## Current recommendation

For experimentation now:

```yaml
# Per-universe
location:
  path: results/universes/{universe}/<artifact-name>
  kind: file
  context: universe

# Multiverse aggregate
location:
  path: results/multiverses/{multiverse}/<artifact-name>
  kind: file
  context: multiverse

# Shared directory
location:
  path: results/shared/<artifact-name>
  kind: directory
  context: unscoped
```

Use the explicit standard prefixes shown above, keep multi-file outputs inside
one declared directory, and treat the syntax as provisional until ASTRA adopts
an output-location field.
