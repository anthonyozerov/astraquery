from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

from astraquery.git import GitRepository
from astraquery.query import QueryOptions, QueryService


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class FixtureRepository:
    def __init__(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.path = Path(self.temporary.name)
        self.git("init", "-b", "main")
        self.git("config", "user.name", "A Scientist")
        self.git("config", "user.email", "scientist@example.test")

    def close(self) -> None:
        self.temporary.cleanup()

    def git(self, *args: str) -> str:
        result = subprocess.run(
            ["git", "-C", str(self.path), *args],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
        if result.returncode:
            raise AssertionError(f"git {' '.join(args)} failed:\n{result.stderr}")
        return result.stdout.strip()

    def write(self, relative: str, content: str | bytes) -> None:
        path = self.path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content)

    def commit(self, message: str) -> str:
        self.git("add", "-A")
        self.git("commit", "-m", message)
        return self.git("rev-parse", "HEAD")


def make_history() -> tuple[FixtureRepository, dict[str, str]]:
    fixture = FixtureRepository()
    fixture.write(
        "astra.yaml",
        """\
version: "1.0"
name: Historical example
inputs: []
decisions:
  method:
    default: a
    options:
      a: {label: A}
      b: {label: B}
outputs:
  - id: metric
    type: metric
    decisions: [method]
    location:
      path: results/{universe}/metric.txt
      kind: file
  - id: bundle
    type: data
    location:
      path: results/bundle
      kind: directory
      context: unscoped
multiverses:
  - id: all_named
    universes: [baseline, alt]
""",
    )
    fixture.write(
        "universes/baseline.yaml",
        "id: baseline\ndecisions:\n  method: a\n",
    )
    fixture.write(
        "universes/alt.yaml",
        "id: alt\ndecisions:\n  method: b\n",
    )
    fixture.write("results/baseline/metric.txt", "1\n")
    fixture.write("results/alt/metric.txt", "10\n")
    fixture.write("results/bundle/a.txt", "A\n")
    fixture.write("results/bundle/nested/b.txt", "B\n")
    initial = fixture.commit("initial results")

    fixture.write("notes.md", "No artifact changed.\n")
    notes = fixture.commit("documentation only")

    fixture.write("results/baseline/metric.txt", "2\n")
    baseline_two = fixture.commit("update baseline")
    fixture.git("tag", "v1", baseline_two)

    fixture.git("switch", "-c", "experiment")
    fixture.write("results/alt/metric.txt", "30\n")
    alt_three = fixture.commit("update alternative")

    fixture.git("switch", "main")
    fixture.write("results/baseline/metric.txt", "1\n")
    baseline_revert = fixture.commit("restore baseline value")
    fixture.git("merge", "--no-ff", "experiment", "-m", "merge experiment")
    merge = fixture.git("rev-parse", "HEAD")
    return fixture, {
        "initial": initial,
        "notes": notes,
        "baseline_two": baseline_two,
        "alt_three": alt_three,
        "baseline_revert": baseline_revert,
        "merge": merge,
    }


class QueryHistoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture, self.commits = make_history()
        self.repository = GitRepository(self.fixture.path)
        self.service = QueryService(self.repository)

    def tearDown(self) -> None:
        self.fixture.close()

    def test_change_events_skip_unchanged_commits_and_merges(self) -> None:
        result = self.service.search(QueryOptions(artifact="metric"))
        self.assertEqual(len(result.matches), 5)
        commits = [match.commit for match in result.matches]
        self.assertNotIn(self.commits["notes"], commits)
        self.assertNotIn(self.commits["merge"], commits)
        self.assertIn(self.commits["baseline_revert"], commits)
        self.assertIn(self.commits["alt_three"], commits)
        initial = [
            match for match in result.matches if match.commit == self.commits["initial"]
        ]
        self.assertEqual(len(initial), 2)

    def test_revert_is_a_new_event_even_when_blob_oid_is_old(self) -> None:
        result = self.service.search(
            QueryOptions(artifact="metric", universes=["baseline"])
        )
        self.assertEqual(len(result.matches), 3)
        newest, middle, oldest = result.matches
        self.assertEqual(newest.commit, self.commits["baseline_revert"])
        self.assertEqual(middle.commit, self.commits["baseline_two"])
        self.assertEqual(oldest.commit, self.commits["initial"])
        self.assertEqual(newest.stored.oid, oldest.stored.oid)

    def test_current_returns_origins_of_versions_at_head(self) -> None:
        result = self.service.search(QueryOptions(artifact="metric", at="HEAD"))
        self.assertEqual(len(result.matches), 2)
        by_universe = {
            match.stored.materialization.context.id: match.commit
            for match in result.matches
        }
        self.assertEqual(
            by_universe,
            {
                "baseline": self.commits["baseline_revert"],
                "alt": self.commits["alt_three"],
            },
        )

    def test_ref_universe_multiverse_and_decision_filters(self) -> None:
        experiment = self.service.search(
            QueryOptions(artifact="metric", branches=["experiment"])
        )
        experiment_commits = {match.commit for match in experiment.matches}
        self.assertIn(self.commits["alt_three"], experiment_commits)
        self.assertNotIn(self.commits["baseline_revert"], experiment_commits)

        tag = self.service.search(QueryOptions(artifact="metric", tags=["v1"]))
        self.assertEqual(len(tag.matches), 3)
        self.assertNotIn(
            self.commits["baseline_revert"],
            [match.commit for match in tag.matches],
        )
        alt = self.service.search(
            QueryOptions(
                artifact="metric",
                multiverses=["all_named"],
                decisions=[("method", "b")],
            )
        )
        self.assertEqual(
            {match.stored.materialization.context.id for match in alt.matches},
            {"alt"},
        )
        current_baseline = self.service.search(
            QueryOptions(artifact="metric", current_universe="baseline")
        )
        self.assertEqual(
            {
                match.stored.materialization.context.id
                for match in current_baseline.matches
            },
            {"baseline"},
        )

    def test_occurrences_include_unchanged_commits(self) -> None:
        events = self.service.search(
            QueryOptions(artifact="metric", universes=["baseline"])
        )
        occurrences = self.service.search(
            QueryOptions(
                artifact="metric",
                universes=["baseline"],
                occurrences=True,
            )
        )
        self.assertGreater(len(occurrences.matches), len(events.matches))
        notes = [
            match
            for match in occurrences.matches
            if match.commit == self.commits["notes"]
        ]
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0].stored.origin_commit, self.commits["initial"])


class CommandTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture, self.commits = make_history()

    def tearDown(self) -> None:
        self.fixture.close()

    def run_cli(self, *args: str) -> subprocess.CompletedProcess[bytes]:
        environment = dict(os.environ)
        existing = environment.get("PYTHONPATH")
        environment["PYTHONPATH"] = (
            str(PROJECT_ROOT / "src")
            if not existing
            else f"{PROJECT_ROOT / 'src'}{os.pathsep}{existing}"
        )
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "astraquery",
                "-C",
                str(self.fixture.path),
                *args,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            env=environment,
        )

    def test_list_defaults_to_jsonl_and_empty_is_nonzero(self) -> None:
        result = self.run_cli(
            "list", "metric", "--universe", "baseline", "--limit", "1"
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        record = json.loads(result.stdout)
        self.assertEqual(record["artifact"], "metric")
        self.assertEqual(record["context"]["id"], "baseline")
        self.assertEqual(record["commit"], self.commits["baseline_revert"])
        empty = self.run_cli("list", "does_not_exist")
        self.assertEqual(empty.returncode, 1)
        self.assertEqual(empty.stdout, b"")

    def test_exists_is_quiet_and_can_count(self) -> None:
        quiet = self.run_cli("exists", "metric", "--universe", "baseline", "--current")
        self.assertEqual(quiet.returncode, 0, quiet.stderr.decode())
        self.assertEqual(quiet.stdout, b"")
        count = self.run_cli("exists", "metric", "--universe", "baseline", "--count")
        self.assertEqual(count.returncode, 0, count.stderr.decode())
        self.assertEqual(count.stdout, b"3\n")

    def test_cat_concatenates_versions_in_result_order(self) -> None:
        result = self.run_cli(
            "cat",
            "metric",
            "--universe",
            "baseline",
            "--reverse",
            "--separator",
            "|",
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual(result.stdout, b"1\n|2\n|1\n")

    def test_archive_supports_directory_outputs(self) -> None:
        result = self.run_cli("archive", "bundle", "--limit", "1")
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        with tarfile.open(fileobj=io.BytesIO(result.stdout), mode="r:") as archive:
            names = archive.getnames()
            prefix = f"bundle/default/{self.commits['initial']}"
            self.assertIn(f"{prefix}/.astraquery.json", names)
            self.assertIn(f"{prefix}/bundle/a.txt", names)
            self.assertIn(f"{prefix}/bundle/nested/b.txt", names)
            self.assertEqual(
                archive.extractfile(f"{prefix}/bundle/a.txt").read(), b"A\n"
            )

    def test_gzip_archive_is_deterministic(self) -> None:
        first = self.run_cli("archive", "metric", "--universe", "baseline", "--gzip")
        second = self.run_cli("archive", "metric", "--universe", "baseline", "--gzip")
        self.assertEqual(first.returncode, 0, first.stderr.decode())
        self.assertEqual(second.returncode, 0, second.stderr.decode())
        self.assertEqual(first.stdout, second.stdout)
        with tarfile.open(fileobj=io.BytesIO(first.stdout), mode="r:gz") as archive:
            self.assertEqual(
                len(
                    [
                        name
                        for name in archive.getnames()
                        if name.endswith("/metric.txt")
                    ]
                ),
                3,
            )

    def test_save_layout_and_refusal_to_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as destination:
            first = self.run_cli(
                "save",
                "metric",
                destination,
                "--universe",
                "baseline",
                "--limit",
                "1",
            )
            self.assertEqual(first.returncode, 0, first.stderr.decode())
            base = (
                Path(destination)
                / "metric"
                / "baseline"
                / self.commits["baseline_revert"]
            )
            self.assertEqual((base / "metric.txt").read_text(), "1\n")
            metadata = json.loads((base / ".astraquery.json").read_text())
            self.assertEqual(metadata["context"]["decisions"], {"method": "a"})
            second = self.run_cli(
                "save",
                "metric",
                destination,
                "--universe",
                "baseline",
                "--limit",
                "1",
            )
            self.assertEqual(second.returncode, 2)
            self.assertIn(b"refusing to overwrite", second.stderr)

    def test_cat_rejects_directory(self) -> None:
        result = self.run_cli("cat", "bundle")
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"cat accepts only file artifacts", result.stderr)


class SpecShapeTests(unittest.TestCase):
    def test_multiverse_respects_conditional_decisions_and_outputs(self) -> None:
        fixture = FixtureRepository()
        self.addCleanup(fixture.close)
        fixture.write(
            "astra.yaml",
            """\
version: "1.0"
inputs: []
decisions:
  correction:
    options:
      none: {}
      enabled: {}
      rejected:
        excluded: true
  prior:
    when: [correction.enabled]
    options:
      weak: {}
      strong: {}
outputs:
  - id: metric
    decisions: [correction, prior]
    path: results/{universe}/metric.txt
  - id: diagnostic
    when: [correction.enabled]
    path: results/{universe}/diagnostic.txt
multiverses:
  - id: full
    universes: "*"
""",
        )
        for universe in ("full_0001", "full_0002", "full_0003"):
            fixture.write(f"results/{universe}/metric.txt", f"{universe}\n")
        for universe in ("full_0002", "full_0003"):
            fixture.write(f"results/{universe}/diagnostic.txt", f"{universe}\n")
        fixture.commit("conditional multiverse")
        service = QueryService(GitRepository(fixture.path))
        metric = service.search(QueryOptions(artifact="metric"))
        self.assertEqual(len(metric.matches), 3)
        selections = [
            match.stored.materialization.context.decision_dict()
            for match in reversed(metric.matches)
        ]
        self.assertEqual(
            selections,
            [
                {"correction": "none"},
                {"correction": "enabled", "prior": "weak"},
                {"correction": "enabled", "prior": "strong"},
            ],
        )
        diagnostic = service.search(QueryOptions(artifact="diagnostic"))
        self.assertEqual(len(diagnostic.matches), 2)
        self.assertTrue(
            all(
                match.stored.materialization.context.decision_dict()["correction"]
                == "enabled"
                for match in diagnostic.matches
            )
        )

    def test_multiverse_star_and_aggregate_output(self) -> None:
        fixture = FixtureRepository()
        self.addCleanup(fixture.close)
        fixture.write(
            "astra.yaml",
            """\
version: "1.0"
decisions:
  model:
    options:
      linear: {}
      robust: {}
  scaling:
    options:
      raw: {}
      zscore: {}
inputs:
  - id: all_metrics
    type: analysis
    from: metric@full
outputs:
  - id: metric
    type: metric
    decisions: [model, scaling]
    path: results/universes/{universe}/metric.json
  - id: figure
    type: figure
    inputs: [all_metrics]
    path: results/figure.png
multiverses:
  - id: full
    universes: "*"
""",
        )
        for universe in (
            "full_0001",
            "full_0002",
            "full_0003",
            "full_0004",
        ):
            fixture.write(
                f"results/universes/{universe}/metric.json",
                f'{{"universe":"{universe}"}}\n',
            )
        fixture.write("results/figure.png", b"PNG")
        fixture.commit("full multiverse")
        service = QueryService(GitRepository(fixture.path))
        metrics = service.search(QueryOptions(artifact="metric", multiverses=["full"]))
        self.assertEqual(len(metrics.matches), 4)
        self.assertEqual(
            {match.stored.materialization.context.id for match in metrics.matches},
            {
                "full_0001",
                "full_0002",
                "full_0003",
                "full_0004",
            },
        )
        figure = service.search(QueryOptions(artifact="figure"))
        self.assertEqual(len(figure.matches), 1)
        self.assertEqual(
            figure.matches[0].stored.materialization.context.kind,
            "multiverse",
        )
        self.assertEqual(figure.matches[0].stored.materialization.context.id, "full")

    def test_unqualified_artifact_must_be_unique(self) -> None:
        fixture = FixtureRepository()
        self.addCleanup(fixture.close)
        fixture.write(
            "astra.yaml",
            """\
version: "1.0"
inputs: []
decisions: {}
outputs:
  - id: result
    path: results/root.txt
analyses:
  - id: child
    path: child/astra.yaml
""",
        )
        fixture.write(
            "child/astra.yaml",
            """\
version: "1.0"
inputs: []
decisions: {}
outputs:
  - id: result
    path: ../results/child.txt
""",
        )
        fixture.write("results/root.txt", "root\n")
        fixture.write("results/child.txt", "child\n")
        fixture.commit("two outputs with the same short id")
        service = QueryService(GitRepository(fixture.path))
        with self.assertRaisesRegex(Exception, "ambiguous"):
            service.search(QueryOptions(artifact="result"))
        qualified = service.search(QueryOptions(artifact="child.result"))
        self.assertEqual(len(qualified.matches), 1)
        self.assertEqual(
            qualified.matches[0].stored.materialization.path,
            "results/child.txt",
        )


if __name__ == "__main__":
    unittest.main()
