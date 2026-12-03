"""Build and update two local example Projects, or run one of their report generators."""
from html import escape
import json
from pathlib import Path
import subprocess
import sys


INITIAL_ROUTE = [[20, 107], [66, 95], [83, 49], [140, 41], [202, 75], [252, 37]]
UPDATED_ROUTE = [[20, 107], [66, 95], [92, 70], [120, 72], [140, 41], [202, 75], [252, 37]]


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout


def commit_route(repo, points, message):
    write_json(repo / "route.json", points)
    git(repo, "add", "route.json")
    git(repo, "-c", "user.name=Report Demo", "-c", "user.email=report-demo@example.invalid",
        "-c", "commit.gpgsign=false", "commit", "-m", message)


def setup(root):
    root.mkdir(parents=True, exist_ok=True)
    if any(root.iterdir()):
        raise SystemExit("Choose an empty demo workspace.")
    write_json(root / "projectweave.json", {"projects": {}})
    for number, (name, mode, source) in enumerate((
        ("trail-map", "render-map", {"repository": "product", "ref": "HEAD"}),
        ("graph-check", "render-cli", {"file": "product.json"}),
    ), 1):
        directory = root / "projects" / name
        directory.mkdir(parents=True)
        write_json(directory / "project.json", {"owner": "demo", "owner_type": "user", "number": number})
        (directory / "demo.py").write_bytes(Path(__file__).read_bytes())
        write_json(directory / "report.json",
                   {"graph": "report-graph.json", "sources": {"product": source}, "track": ["demo.py"]})
        write_json(directory / "report-graph.json", {
            "version": 1,
            "nodes": {"render": {"kind": "action", "action": "execute",
                                 "executor": {"type": "command", "argv": [sys.executable, "demo.py", mode]}}},
            "flow": ["render"],
        })
    repo = root / "projects" / "trail-map" / "product"
    repo.mkdir()
    git(repo, "init", "-q")
    commit_route(repo, INITIAL_ROUTE, "Plot the trail")
    write_json(root / "projects" / "graph-check" / "product.json", {
        "version": 1, "flow": ["finish"], "nodes": {
            "finish": {"kind": "action", "action": "result", "config": {
                "message": "Graph finished", "data": {}, "references": [], "usage": {},
            }},
        },
    })


def trail_svg(points):
    route = " ".join(f"{x},{y}" for x, y in points)
    markers = "".join(f'<circle cx="{x}" cy="{y}" r="5"/>' for x, y in (points[0], points[-1]))
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 276 146">
<rect width="276" height="146" rx="5" fill="#dbebd3"/>
<path d="M0 51Q80 4 141 31T276 24 M0 70Q78 23 139 50T276 40 M0 93Q86 44 145 69T276 56
M0 123Q90 75 153 95T276 83 M7 146Q95 101 163 121T276 108" fill="none" stroke="#abc5a4"/>
<polyline points="{route}" fill="none" stroke="#27604a" stroke-width="4" stroke-linejoin="round"/>
<g stroke="#27604a" stroke-width="2" fill="#f6f7e8">{markers}</g></svg>"""


def render_map(context, output):
    figures = []
    for label, observation in (("Current", context["current"]), ("Previous", context["previous"])):
        if observation is None:
            continue
        commit = observation["sources"]["product"]["commit"]
        points = json.loads(git(Path("product"), "show", f"{commit}:route.json"))
        image = f"{label.lower()}.svg"
        (output / image).write_text(trail_svg(points), encoding="utf-8")
        figures.append(f'<figure><figcaption>{label} <code>{commit[:8]}</code></figcaption>'
                       f'<img src="{image}" alt="{label} trail through {len(points)} waypoints"></figure>')
    return """<style>
* {box-sizing:border-box}
body {margin:0;padding:6%;color:#1b392b;background:#f4f5e9;font:clamp(12px,4vw,17px)/1.4 system-ui}
h1 {font:700 clamp(24px,9vw,40px)/1.05 Georgia;margin:0}
p {margin:.35em 0 1em}
figure {margin:0 0 .65em}
figcaption {display:flex;justify-content:space-between;font-size:.8em;margin-bottom:.3em}
img {width:100%;max-height:29vh;object-fit:contain;object-position:left;display:block}
</style><h1>Trail route</h1><p>Rendered from the sample project’s waypoint data.</p>""" + "".join(figures)


def render_cli(output):
    completed = subprocess.run([sys.executable, "-m", "projectweave", "validate", "--graph", "product.json"],
                               check=True, capture_output=True, text=True)
    graph = json.loads(Path("product.json").read_text(encoding="utf-8"))
    return f"""<style>
* {{box-sizing:border-box}}
body {{margin:0;padding:7%;min-height:100vh;background:#f1e9dc;color:#302519;
       font:clamp(12px,4vw,17px)/1.5 system-ui}}
h1 {{font:750 clamp(21px,8.2vw,37px)/1.06 system-ui;margin:0}}
pre {{white-space:pre-wrap;overflow-wrap:anywhere;margin:.7em 0 1em;padding:.9em;
      border-radius:6px;color:#f2dfcc;background:#302519;font-size:.79em}}
ul {{padding-left:1.4em}}
</style><h1>Graph validation</h1>
<p>A local workflow passes the CLI’s structural checks.</p>
<pre>$ projectweave validate --graph product.json

{escape(completed.stdout.rstrip())}</pre>
<h2>Flow</h2><ul>{''.join(f'<li><code>{escape(node)}</code></li>' for node in graph["flow"])}</ul>"""


def generate(mode):
    context = json.loads(json.load(sys.stdin)["input"])
    output = Path(context["output_directory"])
    html = render_map(context, output) if mode == "render-map" else render_cli(output)
    (output / "index.html").write_text(html, encoding="utf-8")
    print(json.dumps({"message": "Rendered report", "data": {}, "references": [], "usage": {}}))


if __name__ == "__main__":
    operation = sys.argv[1]
    if operation == "setup":
        setup(Path(sys.argv[2]))
    elif operation == "advance":
        commit_route(Path(sys.argv[2]) / "projects" / "trail-map" / "product",
                     UPDATED_ROUTE, "Plot the alternate trail segment")
    elif operation in ("render-map", "render-cli"):
        generate(operation)
    else:
        raise SystemExit(f"Unknown operation: {operation}")
