# Project progress reports

Run the report command from an initialized root workspace.

```sh
projectweave report --output ./reports
```

Open `reports/index.html` in a browser. Each card is a Project's own visual
report, with the generation date in UTC and its status for this invocation.
The command runs independently of the Coordinator and needs no GitHub access
of its own. Use it manually or invoke it from a scheduler. For example, with
an installed ProjectWeave executable and the needed generator programs on PATH,
this cron entry runs the report every morning at 8.

```cron
0 8 * * * cd /srv/projectweave-workspace && /srv/projectweave-venv/bin/projectweave report --output /srv/project-reports
```

The command prints a JSON summary and the gallery path. Exit 0 means all
configured reports were generated or reused, including an empty gallery when
no Projects opted in. Exit 1 means at least one Project failed. Its prior
successful report stays visible with a stale label, or its card says it has
yet to generate. Exit 2 indicates a command or workspace/output setup error.

## Opt a Project in

Create `projects/NAME/report.json` alongside its existing `project.json`.
This example observes three sources for one report.

```json
{
  "graph": "report-graph.json",
  "sources": {
    "app": { "repository": "/srv/checkouts/app", "ref": "refs/heads/main" },
    "design": { "repository": "/srv/checkouts/design", "ref": "refs/tags/v2" },
    "fixture": { "file": "observations/fixture-version.json" }
  },
  "track": ["render-report.py", "report-layout.css"]
}
```

- `graph` names a Project-relative taskless graph. The normal Task graph
  stays separate. A report graph cannot use Task inputs, built-in GitHub
  actions, or the GitWeave Issue executor. A command wrapper can call an
  external tool using that tool's own interface.
- `sources` is a nonempty map of named inputs. A Git source resolves the ref
  or revision to a full commit ID in an existing working-tree root or bare
  repository. A file source uses the SHA-256 of the file's bytes. Use a file
  source for ordinary assets or for a project-defined fingerprint or stable
  version manifest produced by an external observer. Source paths can be
  absolute or relative to the Project workspace. Source observation reads
  local state. To track a remote branch, refresh a local clone or mirror
  separately and configure the corresponding local ref.
- Optional `track` lists Project-relative files whose bytes affect generation,
  such as the generator, styles, prompt templates, and dependency lockfiles.
  List them explicitly if they are outside the observed revisions. Graph and
  tracked-file paths must resolve inside the Project workspace.

The cache key includes the named source identities, parsed `report.json`,
selected graph and `project.json`, the bytes of tracked files, and the report
contract version. Git working-tree edits, file modification times, dates,
ambient environment or tool versions, and dependencies outside those inputs
do not affect the key. Record any additional input in a tracked file or source
manifest.

The first run generates a report. Subsequent runs compare against the latest
**successful** report, even if it is several days old. Matching inputs reuse that
report and its original timestamps and artwork. A source or generation failure
leaves the successful fingerprint where it was and can be retried on the next
run. ProjectWeave checks the fingerprint again after generation before committing
a successful report.

## Write a generator

A regular `execute` or `agent` node with a `command` executor receives the
[taskless command request](usage.md#running-a-project-graph-without-a-task).
Its `input` string contains a versioned JSON object.

```json
{
  "version": 1,
  "project": "app",
  "previous": null,
  "current": {
    "observed_at": "2026-12-03T08:00:00+00:00",
    "fingerprint": "<sha256>",
    "sources": {
      "app": { "kind": "git", "commit": "<full Git commit ID>" },
      "fixture": { "kind": "file", "sha256": "<sha256>" }
    }
  },
  "output_directory": "/absolute/path/to/temporary/bundle"
}
```

On later runs, `previous` has the same fields as `current` plus
`generated_at` for the last successful report. The two `observed_at` values
bound the comparison period. Read the supplied Git commits to produce
before/after evidence. For file inputs, the generator is responsible for
reading stable input bytes and keeping any source snapshots it needs across
runs. Report metadata retains file digests.

Write a UTF-8 `index.html` and its local assets under the supplied
`output_directory`. Finish with a successful command Result. Signal a failed
generation with a nonzero exit so ProjectWeave keeps the earlier report.
Use relative references such as `images/current.png` in `<img src>`.
Link local UTF-8 stylesheets with `<link rel="stylesheet" href="report.css">`
or use inline styles. Images can use PNG, JPEG, GIF, WebP, AVIF or SVG.
Use SVG through an image element or as a CSS image. The exporter embeds local
images referenced by CSS `url(...)` relative to the stylesheet, or relative to
`index.html` for inline CSS. For fonts, supply data URLs within the CSS.
Compose the report to fit an A4-like iframe around 300–450 CSS pixels wide.
Make the primary evidence visible without scrolling inside the report.

With an AI-driven graph, use an `agent` node with a Project-owned
`instruction` and a command wrapper that launches the chosen agent. Give the
agent the decoded report context, the Project's evidence and goals, and the
bundle contract. Have the wrapper write or check the requested files, then
return the standard Result. Provider, model, credentials, and any evidence
collection belong to that Project's wrapper.

## Output and portability

Use a dedicated output directory. ProjectWeave initializes a new or empty
directory with an ownership marker and uses a local advisory lock to prevent
overlapping invocations against that destination.

- `index.html` holds the complete gallery, including the embedded report
  documents and their referenced images. It can be copied and opened by
  itself. To keep update detection and history on another machine, copy the
  entire output directory, including the marker.
- `history/NAME/NNNNNNNNNNNN/` holds each successful standalone `index.html`
  and `metadata.json` in publication order. A whole history entry is published
  at once. Each entry records the GitHub Project's owner type, lowercased
  owner login, and Project number. Comparisons and the gallery use the latest
  success matching that identity under `NAME`. Earlier entries remain
  available, including entries without a recorded identity. The next run
  generates a fresh report for any Project whose history lacks a matching entry.
- Temporary generator bundles are cleaned up after the run. The published HTML
  retains embedded artwork. Unreferenced source files and raw generator
  outputs stay out of the gallery and history.

The gallery escapes its metadata and opens each compiled report in a separate
sandboxed iframe. The compiler preserves passive layout, text, styles, and
bundled images. It strips active elements, navigation, remote image and
stylesheet references, and event handlers. A content security policy blocks
external requests, scripts, and frames inside reports. Links, special files,
and path traversal are rejected when collecting the bundle. JavaScript
widgets, remote resources, and linked HTML pages have no portable rendering
path in this gallery.

Install and run trusted report generators. Command executors are local
programs running with your permissions in the Project workspace. The display
sandbox applies to the generated documents. Keep generator writes in the
provided bundle directory and keep secrets out of report contents and visuals.

## Run the deterministic demo

Run these commands from the ProjectWeave checkout with ProjectWeave installed.

```sh
demo_dir=$(mktemp -d)
python3 examples/reports/demo.py setup "$demo_dir"
(cd "$demo_dir" && projectweave report --output reports)
(cd "$demo_dir" && projectweave report --output reports)
python3 examples/reports/demo.py advance "$demo_dir"
(cd "$demo_dir" && projectweave report --output reports)
```

Open `$demo_dir/reports/index.html`. The first run shows a trail rendered
from sample waypoint data and a separate report showing actual
`projectweave validate` output. The second run reuses both reports. The last
run shows current and previous trail renderings and reuses the CLI report.
Both Projects use deterministic command executors with Python and local Git.
