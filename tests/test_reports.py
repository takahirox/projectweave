from html import unescape
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from projectweave.contracts import Failure
from projectweave.report_html import compile_report, render_gallery
from projectweave.reports import report_output, validate_report


REPO = Path(__file__).resolve().parents[1]
WORKER = """\
from html import escape
import json
from pathlib import Path
import sys

request = json.loads(json.load(sys.stdin)["input"])
with open("calls", "a") as log:
    log.write("called\\n")
if Path("fail").exists():
    print("private executor log", file=sys.stderr)
    sys.exit(1)
output = Path(request["output_directory"])
(output / "index.html").write_text("<h1>Report</h1><pre>" + escape(json.dumps(request)) + "</pre>")
print(json.dumps({"message": "Ready", "data": {}, "references": [], "usage": {}}))
"""


def write_json(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")


class ReportTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.output = self.root / "reports"
        write_json(self.root / "projectweave.json", {"projects": {}})
        self.alpha = self.project("alpha", {"product": {"repository": "source", "ref": "HEAD"},
                                            "policy": {"file": "source.txt"}})
        self.other = self.project("other", {"product": {"file": "source.txt"}})
        self.disabled = self.project("disabled", None)
        self.repo = self.alpha / "source"
        self.repo.mkdir()
        self.git("init", "-q")
        self.first_commit = self.commit("first")

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), *args], text=True, capture_output=True, check=True).stdout

    def commit(self, value):
        (self.repo / "product").write_text(value)
        self.git("add", "product")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false",
                 "commit", "-m", value)
        return self.git("rev-parse", "HEAD").strip()

    def project(self, name, sources):
        directory = self.root / "projects" / name
        directory.mkdir(parents=True)
        write_json(directory / "project.json", {"owner": "example", "owner_type": "user", "number": 1})
        if sources is not None:
            write_json(directory / "report.json", {"graph": "report-graph.json", "sources": sources, "track": ["work.py"]})
            write_json(directory / "report-graph.json", {
                "version": 1, "nodes": {"render": {"kind": "action", "action": "execute",
                                                  "executor": {"type": "command", "argv": [sys.executable, "work.py"]}}},
                "flow": ["render"],
            })
            (directory / "work.py").write_text(WORKER)
            (directory / "source.txt").write_text("input")
        return directory

    def run_reports(self, code=0, output=None):
        completed = subprocess.run([sys.executable, "-m", "projectweave", "report", "--output",
                                    str(output if output is not None else self.output)], cwd=self.root,
                                   env={**os.environ, "PYTHONPATH": str(REPO)}, capture_output=True, text=True)
        self.assertEqual(completed.returncode, code, completed.stdout + completed.stderr)
        return json.loads(completed.stdout)

    def statuses(self, code=0):
        summary = self.run_reports(code)
        return {item["project"]: item["status"] for item in summary["projects"]}

    def history(self, project, number=1):
        return self.output / "history" / project / f"{number:012d}"

    def test_first_reuse_and_selective_update_across_cli_processes(self):
        self.assertEqual(self.statuses(), {"alpha": "generated", "other": "generated"})
        first = self.history("alpha")
        original = (first / "index.html").read_bytes()
        original_mtime = (first / "index.html").stat().st_mtime_ns
        metadata_path = first / "metadata.json"
        metadata = json.loads(metadata_path.read_text())
        prior_date = "2025-01-01T08:00:00+00:00"
        write_json(metadata_path, {**metadata, "observed_at": prior_date, "generated_at": prior_date})
        first_metadata = metadata_path.read_bytes()
        reused = self.run_reports()["projects"]
        self.assertEqual([item["status"] for item in reused], ["reused", "reused"])
        self.assertEqual(reused[0]["generated_at"], prior_date)
        self.assertEqual((self.alpha / "calls").read_text().splitlines(), ["called"])

        current_commit = self.commit("second")
        self.assertEqual(self.statuses(), {"alpha": "generated", "other": "reused"})
        current_report = (self.history("alpha", 2) / "index.html").read_text()
        self.assertIn(self.first_commit, current_report)
        self.assertIn(current_commit, current_report)
        self.assertEqual(json.loads((self.history("alpha", 2) / "metadata.json").read_text())
                         ["sources"]["product"]["commit"], current_commit)
        self.assertEqual((first / "index.html").read_bytes(), original)
        self.assertEqual((first / "index.html").stat().st_mtime_ns, original_mtime)
        self.assertEqual((first / "metadata.json").read_bytes(), first_metadata)
        self.assertEqual((self.other / "calls").read_text().splitlines(), ["called"])
        self.assertFalse((self.disabled / "calls").exists())

    def test_config_graph_and_tracked_dependencies_invalidate(self):
        self.statuses()
        with (self.alpha / "work.py").open("a") as script:
            script.write("\n# Generator changed\n")
        self.assertEqual(self.statuses(), {"alpha": "generated", "other": "reused"})
        graph = self.other / "report-graph.json"
        graph.write_text(graph.read_text().replace('"version": 1', '"version": 1, "max_steps": 2'))
        self.assertEqual(self.statuses(), {"alpha": "reused", "other": "generated"})
        config = self.alpha / "report.json"
        config.write_text(config.read_text().replace('"ref": "HEAD"', f'"ref": "{self.first_commit}"'))
        self.assertEqual(self.statuses(), {"alpha": "generated", "other": "reused"})
        (self.alpha / "source.txt").write_text("new policy")
        self.assertEqual(self.statuses(), {"alpha": "generated", "other": "reused"})

    def test_failed_updates_preserve_success_and_retry(self):
        self.statuses()
        first = self.history("alpha")
        before = (first / "metadata.json").read_text()
        (self.alpha / "fail").touch()
        failed_commit = self.commit("failed build")
        (self.other / "source.txt").write_text("changed")
        self.assertEqual(self.statuses(1), {"alpha": "stale", "other": "generated"})
        html = (self.output / "index.html").read_text()
        self.assertIn("Update failed · stale", html)
        self.assertIn(json.loads(before)["generated_at"], html)
        self.assertNotIn("private executor log", html)
        self.assertFalse(self.history("alpha", 2).exists())

        moved = self.repo.with_name("moved")
        self.repo.rename(moved)
        summary = self.run_reports(1)
        self.assertEqual(summary["projects"][0]["failure"], "Could not observe source 'product'")
        self.assertEqual((self.alpha / "calls").read_text().splitlines(), ["called", "called"])
        self.assertEqual((first / "metadata.json").read_text(), before)

        moved.rename(self.repo)
        (self.alpha / "fail").unlink()
        final_commit = self.commit("fixed build")
        self.assertEqual(self.statuses(), {"alpha": "generated", "other": "reused"})
        report = (self.history("alpha", 2) / "index.html").read_text()
        self.assertIn(self.first_commit, report)
        self.assertIn(final_commit, report)
        self.assertNotIn(failed_commit, report)

    def test_reused_directory_name_keeps_project_histories_separate(self):
        self.assertEqual(self.statuses(), {"alpha": "generated", "other": "generated"})
        original = self.history("alpha") / "index.html"
        original_html = original.read_bytes()
        project_path = self.alpha / "project.json"
        config_path = self.alpha / "report.json"
        project = json.loads(project_path.read_text())
        config = json.loads(config_path.read_text())
        write_json(project_path, {**project, "number": 2})
        write_json(config_path, {**config, "sources": {"product": {"file": "replacement.txt"}}})

        summary = self.run_reports(1)
        alpha, other = summary["projects"]
        self.assertEqual((alpha["status"], alpha["generated_at"]), ("failed", None))
        self.assertEqual(alpha["failure"], "Could not observe source 'product'")
        self.assertEqual(other["status"], "reused")
        self.assertNotIn('<iframe title="alpha report"', Path(summary["gallery"]).read_text())

        (self.alpha / "replacement.txt").write_text("different Project")
        self.assertEqual(self.statuses(), {"alpha": "generated", "other": "reused"})
        replacement = (self.history("alpha", 2) / "index.html").read_text()
        self.assertIn('"previous": null', unescape(replacement))
        self.assertNotIn(self.first_commit, replacement)
        self.assertEqual(original.read_bytes(), original_html)

        write_json(project_path, project)
        write_json(config_path, config)
        self.assertEqual(self.statuses(), {"alpha": "reused", "other": "reused"})
        self.assertIn(self.first_commit, (self.output / "index.html").read_text())

    def test_history_without_project_identity_is_kept_but_regenerated(self):
        self.statuses()
        legacy_path = self.history("alpha") / "metadata.json"
        legacy = json.loads(legacy_path.read_text())
        legacy.pop("project_identity", None)
        write_json(legacy_path, legacy)
        original = legacy_path.read_bytes()

        self.assertEqual(self.statuses(), {"alpha": "generated", "other": "reused"})
        report = (self.history("alpha", 2) / "index.html").read_text()
        self.assertIn('"previous": null', unescape(report))
        self.assertEqual(legacy_path.read_bytes(), original)

    def test_invalid_config_and_task_graph_are_per_project_failures(self):
        graph = self.alpha / "report-graph.json"
        graph.write_text(graph.read_text().replace('"action": "execute"', '"inputs": {"task": "/task"}, "action": "execute"'))
        config = self.other / "report.json"
        config.write_text(config.read_text().replace('"report-graph.json"', '"../alpha/report-graph.json"'))
        self.assertEqual(self.statuses(1), {"alpha": "failed", "other": "failed"})
        self.assertFalse((self.alpha / "calls").exists())
        self.assertFalse((self.other / "calls").exists())
        html = (self.output / "index.html").read_text()
        self.assertIn("Not yet generated", html)
        self.assertNotIn("<iframe ", html)

    def test_out_of_range_timeout_skips_generator_and_publishes_other_report(self):
        graph_path = self.alpha / "report-graph.json"
        graph = json.loads(graph_path.read_text())
        graph["nodes"]["render"]["executor"]["timeout"] = 10**40
        write_json(graph_path, graph)

        summary = self.run_reports(1)
        alpha, other = summary["projects"]
        self.assertEqual((alpha["project"], alpha["status"]), ("alpha", "failed"))
        self.assertIn("timeout exceeds", alpha["failure"])
        self.assertFalse((self.alpha / "calls").exists())
        self.assertFalse(self.history("alpha").exists())
        self.assertEqual((other["project"], other["status"]), ("other", "generated"))
        self.assertTrue((self.history("other") / "metadata.json").is_file())
        gallery = Path(summary["gallery"]).read_text()
        self.assertIn("Update failed", gallery)
        self.assertIn('<iframe title="other report"', gallery)

    def test_output_ownership_and_advisory_lock(self):
        self.output.mkdir()
        private = self.output / "index.html"
        private.write_text("Existing page")
        self.run_reports(2)
        self.assertEqual(private.read_text(), "Existing page")
        alias = self.root / "alias"
        alias.symlink_to(self.output, target_is_directory=True)
        self.run_reports(2, alias)
        private.unlink()
        with report_output(self.output):
            self.assertIn("Another report invocation", self.run_reports(2)["failure"]["message"])
        self.assertEqual(self.statuses(), {"alpha": "generated", "other": "generated"})


class ReportBundleTests(unittest.TestCase):
    def test_source_config_validation(self):
        for sources in ({}, {"name": {"file": "a", "ref": "HEAD"}},
                        {"bad/name": {"file": "a"}}, {"name": {"repository": ".", "ref": ""}}):
            with self.subTest(sources=sources), self.assertRaises(Failure):
                validate_report({"graph": "report-graph.json", "sources": sources})

    def test_only_passive_markup_and_bundle_assets_reach_gallery(self):
        with TemporaryDirectory() as temp:
            bundle = Path(temp)
            (bundle / "local.css").write_text('h1 { color: red } /* </style> */')
            (bundle / "image.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
            (bundle / "index.html").write_text("""
                <link rel="stylesheet" href="local.css">
                <link rel="preconnect" href="https://example.invalid/">
                <meta http-equiv="refresh" content="0;url=https://example.invalid/">
                <body class="report" onload="alert(1)">
                <base href="https://example.invalid/"><script>alert(2)</script>
                <h1>Evidence &amp; context</h1><iframe src="file:///private.txt"></iframe>
                <img src="https://example.invalid/remote.png"><img src="file:///private.txt">
                <a href="https://example.invalid/" ping="https://example.invalid/">Text</a>
                <img src="image.svg" alt="Bundled visual" srcset="https://example.invalid/other.png">
            """)
            result = compile_report(bundle, '<example "report">')
            self.assertIn('data:image/svg+xml;base64,', result)
            self.assertIn('h1 { color: red }', result)
            self.assertNotIn('</style> */', result)
            self.assertIn('<body class="report">', result)
            self.assertIn("Evidence &amp; context", result)
            for unwanted in ("example.invalid", "private.txt", "<script>", "<iframe", "onload", "srcset"):
                self.assertNotIn(unwanted, result)
            gallery = render_gallery([({"project": '<example "report">', "status": "generated",
                                        "generated_at": "2026-12-03T00:00:00+00:00"}, result)])
            self.assertIn("sandbox srcdoc=", gallery)
            self.assertIn("&lt;example &quot;report&quot;&gt;", gallery)
            self.assertNotIn('<example "report">', gallery)

    def test_embeds_css_images_relative_to_the_stylesheet_or_html(self):
        with TemporaryDirectory() as temp:
            bundle = Path(temp)
            (bundle / "styles").mkdir()
            (bundle / "art work.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
            css = bundle / "styles" / "report.css"
            css.write_text(r"""
                /* url(never-read.svg) */
                .art {background-image: URL(../art\ work.svg)}
                .label::after {content: "url(also-never-read.svg)"}
            """)
            (bundle / "index.html").write_text("""
                <link rel="stylesheet" href="styles/report.css">
                <style>body {background-image: url("art%20work.svg")}</style>
                <div class="art" style="background-image: url('art work.svg')"></div>
            """)
            result = compile_report(bundle, "test")
            self.assertEqual(result.count("data:image/svg+xml;base64,"), 3)
            self.assertIn('content: "url(also-never-read.svg)"', result)

            css.write_text(".art {background-image: url(../%2e%2e/secret.svg)}")
            with self.assertRaisesRegex(Failure, "escapes"):
                compile_report(bundle, "test")

    def test_imported_stylesheets_use_bundle_path_checks(self):
        with TemporaryDirectory() as temp:
            bundle = Path(temp)
            styles = bundle / "styles"
            styles.mkdir()
            (bundle / "index.html").write_text('<link rel="stylesheet" href="styles/report.css"><p>Report</p>')
            css = styles / "report.css"
            css.write_text('@import "../%2e%2e/private.css";')
            with self.assertRaisesRegex(Failure, "escapes"):
                compile_report(bundle, "test")
            css.write_text('@import url(missing.css);')
            with self.assertRaisesRegex(Failure, "Missing local report asset"):
                compile_report(bundle, "test")

    def test_rejects_bundle_traversal_links_and_special_files(self):
        with TemporaryDirectory() as temp:
            outside = Path(temp) / "secret.png"
            outside.write_text("private file")
            bundle = Path(temp) / "bundle"
            bundle.mkdir()
            index = bundle / "index.html"
            index.write_text('<img src="%2e%2e/secret.png">')
            with self.assertRaisesRegex(Failure, "escapes"):
                compile_report(bundle, "test")
            index.write_text('<img src="missing.png">')
            with self.assertRaisesRegex(Failure, "Missing local report asset"):
                compile_report(bundle, "test")
            index.write_text("<h1>Report</h1>")
            linked = bundle / "linked.png"
            for link in (lambda: linked.symlink_to(outside), lambda: os.link(outside, linked),
                         lambda: os.mkfifo(linked)):
                link()
                with self.assertRaisesRegex(Failure, "links or special files"):
                    compile_report(bundle, "test")
                linked.unlink()
