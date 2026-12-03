"""Update opted-in Project reports without participating in Task coordination."""
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
from tempfile import NamedTemporaryFile, TemporaryDirectory

from .contracts import Failure, decode, keys, require, text
from .report_html import compile_report, render_gallery
from .runtime import Runtime
from .workspace import NAME, load_graph, load_project, load_root, project_dir, projects, workspace_path


CONFIG = "report.json"
OWNER = ".projectweave-reports"
VERSION = 1
SEQUENCE = re.compile(r"[0-9]{12}")
COMMIT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
DIGEST = re.compile(r"[0-9a-f]{64}")
# The subprocess pipe poller takes a signed 32-bit timeout in milliseconds.
MAX_REPORT_TIMEOUT = (2**31 - 1) // 1000


def json_text(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def valid_path(value):
    return text(value) and "\0" not in value


def validate_report(config):
    keys(config, {"graph", "sources", "track"}, {"graph", "sources"})
    require(valid_path(config["graph"]), "report.graph must name a graph")
    sources = config["sources"]
    require(isinstance(sources, dict) and sources, "report.sources must be a nonempty object")
    for name, source in sources.items():
        require(NAME.fullmatch(name) is not None, f"Invalid report source name: {name!r}")
        keys(source, {"repository", "ref", "file"})
        if "file" in source:
            require(source.keys() == {"file"} and valid_path(source["file"]),
                    f"Source {name!r} needs only a file path")
        else:
            require(source.keys() == {"repository", "ref"} and valid_path(source["repository"])
                    and valid_path(source["ref"]), f"Source {name!r} needs a repository and Git ref")
    track = config.get("track", [])
    require(isinstance(track, list) and all(valid_path(path) for path in track),
            "report.track must be a list of Project-relative file paths")
    return config


def file_digest(path):
    require(path.is_file(), "Expected a regular file", "observation")
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def git_commit(repository, ref):
    # Ignore enclosing Run Git overrides and prohibit lazy network fetches in partial clones.
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    env.update(GIT_NO_LAZY_FETCH="1", GIT_OPTIONAL_LOCKS="0", GIT_NO_REPLACE_OBJECTS="1")
    output = subprocess.run(
        ["git", "-C", str(repository), "rev-parse", "--show-prefix", "--verify", "--end-of-options",
         f"{ref}^{{commit}}"], env=env, capture_output=True, check=True, timeout=15,
    ).stdout.decode("ascii").splitlines()
    require(len(output) == 2 and output[0] == "" and COMMIT.fullmatch(output[1]),
            "Expected a Git repository root and a resolvable commit", "observation")
    return output[1]


def observe(directory, config, project, graph):
    sources = {}
    for name, spec in config["sources"].items():
        try:
            if "file" in spec:
                sources[name] = {"kind": "file", "sha256": file_digest(directory / spec["file"])}
            else:
                sources[name] = {"kind": "git", "commit": git_commit(directory / spec["repository"], spec["ref"])}
        except (Failure, OSError, UnicodeError, subprocess.SubprocessError) as exc:
            raise Failure("observation", f"Could not observe source {name!r}") from exc
    tracked = {}
    for relative in config.get("track", []):
        try:
            tracked[relative] = file_digest(workspace_path(directory, relative, "Tracked file"))
        except (Failure, OSError, RuntimeError) as exc:
            raise Failure("observation", f"Could not read tracked file {relative!r}") from exc
    inputs = {"version": VERSION, "configuration": config, "project": project, "graph": graph,
              "sources": sources, "tracked": tracked}
    return {"sources": sources, "fingerprint": hashlib.sha256(json_text(inputs).encode("utf-8")).hexdigest(),
            "observed_at": now()}


def unsafe_graph(graph):
    return any(node.get("action") in {"load", "select", "status", "complete", "writeback"}
               or "task" in node.get("inputs", {}) or node.get("executor", {}).get("type") == "gitweave"
               for node in graph["nodes"].values())


def configured_graph(directory, project):
    config = validate_report(decode((directory / CONFIG).read_text(encoding="utf-8")))
    graph = load_graph(directory, config["graph"])
    require(not unsafe_graph(graph), "Report graph must run without Task inputs or GitHub actions")
    for name, node in graph["nodes"].items():
        timeout = node.get("executor", {}).get("timeout")
        require(timeout is None or timeout <= MAX_REPORT_TIMEOUT,
                f"Report node {name!r} timeout exceeds {MAX_REPORT_TIMEOUT} seconds")
    return config, project, graph


def owned_directory(path, create=False):
    if create:
        path.mkdir(exist_ok=True)
    require(stat.S_ISDIR(path.lstat().st_mode), f"{path.name} must be a real directory", "output")
    return path


def owned_file(path):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1,
            f"{path.name} must be a regular file inside the output directory", "output")
    return path


@contextmanager
def report_output(output):
    output = Path(output).absolute()
    require(not output.is_symlink(), "Report output must be a real directory", "output")
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    owned_directory(output)
    fd = os.open(output, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Failure("output", "Another report invocation is using this output directory") from exc
        marker = output / OWNER
        if not os.path.lexists(marker):
            require(not any(output.iterdir()), "Use a new or empty report output directory", "output")
            marker.touch(exist_ok=False)
        owned_file(marker)
        yield output
    finally:
        os.close(fd)


def project_identity(project):
    return {"owner": project["owner"].lower(), "owner_type": project["owner_type"], "number": project["number"]}


def load_success(history, identity):
    sequences = sorted((path.name for path in history.iterdir() if SEQUENCE.fullmatch(path.name)), reverse=True)
    next_sequence = int(sequences[0]) + 1 if sequences else 1
    fields = {"sources", "fingerprint", "observed_at", "generated_at"}
    for sequence in sequences:
        entry = owned_directory(history / sequence)
        metadata = decode(owned_file(entry / "metadata.json").read_text(encoding="utf-8"))
        keys(metadata, fields | {"project_identity"}, fields)
        # Legacy entries have no identity, so their Project cannot be verified.
        if metadata.pop("project_identity", None) != identity:
            continue
        require(isinstance(metadata["sources"], dict) and isinstance(metadata["fingerprint"], str)
                and DIGEST.fullmatch(metadata["fingerprint"]), "Invalid stored report identity", "history")
        for field in ("observed_at", "generated_at"):
            try:
                date = datetime.fromisoformat(metadata[field])
            except (TypeError, ValueError) as exc:
                raise Failure("history", "Invalid stored report date") from exc
            require(date.tzinfo is not None, "Stored report date must include a time zone", "history")
        html = owned_file(entry / "index.html").read_text(encoding="utf-8")
        return next_sequence, metadata, html
    return next_sequence, None, None


def generate(directory, output, destination, name, settings, current, previous):
    _, project, graph = settings
    with TemporaryDirectory(prefix=".report-", dir=output) as staging:
        staging = Path(staging)
        bundle = staging / "bundle"
        bundle.mkdir()
        context = {"version": VERSION, "project": name, "previous": previous, "current": current,
                   "output_directory": str(bundle)}
        receipt = Runtime(graph, project, workspace=str(directory), operator_input=json_text(context)).run()
        if receipt["failure"]:
            # The executor may put credentials or private data in its receipt or stderr.
            kind = receipt["failure"]["kind"]
            raise Failure("generation", f"Report graph failed ({kind})")
        html = compile_report(bundle, name)
        # A generator should read the supplied immutable commits or stable file inputs.
        latest = configured_graph(directory, load_project(directory))
        require(observe(directory, *latest)["fingerprint"] == current["fingerprint"],
                "Report inputs changed during generation", "observation")
    metadata = {**current, "generated_at": now()}
    with TemporaryDirectory(prefix=".publish-", dir=output) as staging:
        publication = Path(staging) / "publication"
        publication.mkdir()
        (publication / "index.html").write_text(html, encoding="utf-8")
        stored = {**metadata, "project_identity": project_identity(project)}
        (publication / "metadata.json").write_text(json_text(stored) + "\n", encoding="utf-8")
        publication.rename(destination)
    return metadata, html


def update_project(directory, output, history, name):
    previous = html = None
    try:
        project = load_project(directory)
        project_history = owned_directory(history / name, create=True)
        sequence, previous, html = load_success(project_history, project_identity(project))
        settings = configured_graph(directory, project)
        current = observe(directory, *settings)
        if previous and previous["fingerprint"] == current["fingerprint"]:
            return {"project": name, "status": "reused", "generated_at": previous["generated_at"]}, html
        require(sequence < 10**12, "Report history is full", "output")
        metadata, html = generate(directory, output, project_history / f"{sequence:012d}", name,
                                  settings, current, previous)
        return {"project": name, "status": "generated", "generated_at": metadata["generated_at"]}, html
    except (Failure, OSError, UnicodeError, RuntimeError, ValueError) as exc:
        message = str(exc) if isinstance(exc, Failure) else "Could not read or write report files"
        return {"project": name, "status": "stale" if previous else "failed",
                "generated_at": previous["generated_at"] if previous else None, "failure": message}, html


def write_gallery(output, reports):
    # Replace the directory entry so an existing symlink or hard link is never followed.
    html = render_gallery(reports)
    handle = NamedTemporaryFile(mode="w", encoding="utf-8", dir=output, delete=False)
    try:
        path = Path(handle.name)
        with handle:
            handle.write(html)
        path.replace(output / "index.html")
    finally:
        path.unlink(missing_ok=True)


def update_reports(root, output):
    load_root(root)
    with report_output(output) as output:
        history = owned_directory(output / "history", create=True)
        reports = []
        for name in projects(root):
            directory = project_dir(root, name).resolve()
            if os.path.lexists(directory / CONFIG):
                reports.append(update_project(directory, output, history, name))
        write_gallery(output, reports)
        return {"gallery": str(output / "index.html"), "projects": [item for item, _ in reports]}
