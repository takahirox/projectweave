"""Compile report bundles to passive HTML and embed them in the offline gallery."""
from base64 import b64encode
from html import escape
from html.parser import HTMLParser
from pathlib import PurePosixPath
from posixpath import normpath
import re
import stat
from urllib.parse import quote, unquote, urlsplit

from .contracts import require


# Re-emit only layout and text elements. URL-bearing elements are handled separately.
ELEMENTS = frozenset("""
a abbr address article aside b bdi bdo blockquote br caption cite code col colgroup dd del details
dfn div dl dt em figcaption figure footer h1 h2 h3 h4 h5 h6 header hgroup hr i ins kbd li main mark
meter ol p picture pre progress q rp rt ruby s samp section small span strong sub summary sup table
tbody td tfoot th thead time tr u ul var wbr
""".split())
VOID = {"br", "col", "hr", "wbr"}
ATTRIBUTES = frozenset("""
alt class colspan datetime dir height hidden id lang max min open role rowspan scope start style title
value width
""".split())
IMAGE_TYPES = {
    ".avif": "image/avif", ".gif": "image/gif", ".jpeg": "image/jpeg", ".jpg": "image/jpeg",
    ".png": "image/png", ".svg": "image/svg+xml", ".webp": "image/webp",
}
IMAGE_MIME_TYPES = frozenset(IMAGE_TYPES.values())
CSS_STRING = r""" "(?:\\.|[^"\\])*" | '(?:\\.|[^'\\])*' """
CSS_ESCAPE = r"\\(?:([0-9a-f]{1,6})(?:\r\n|[ \t\r\n\f])?|\r\n|[^0-9a-f])"
# Skip comments and ordinary strings so only asset references can cause bundle reads.
# Keep escapes and unquoted URLs atomic so malformed CSS cannot force backtracking through them.
CSS_TOKEN = re.compile(rf"""
    /\*.*?(?:\*/|$)
    | (?P<import>(?<!\\)@import(?:[ \t\r\n\f]|/\*.*?\*/)*+)?
      (?:
          (?<![\w#@\\-])url\([ \t\r\n\f]*
            (?P<url>{CSS_STRING}|(?:(?>{CSS_ESCAPE})|[^"'()\\\x00-\x20\x7f])++)
            [ \t\r\n\f]*\)
          | (?P<string>{CSS_STRING})
      )
""", re.IGNORECASE | re.DOTALL | re.VERBOSE)
# Embedded stylesheet imports, images, and fonts can load without file or network access.
REPORT_POLICY = ("default-src 'none'; style-src 'unsafe-inline' data:; img-src data:; font-src data:; "
                 "base-uri 'none'; form-action 'none'")
GALLERY_POLICY = REPORT_POLICY + "; frame-src about:"


def document(title, policy, body, style="", html_attrs=' lang="en"', body_attrs=""):
    return (f'<!doctype html><html{html_attrs}><head><meta charset="utf-8">'
            f'<meta http-equiv="Content-Security-Policy" content="{escape(policy, quote=True)}">'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>{escape(title)}</title>{style}</head><body{body_attrs}>{body}</body></html>\n')


def bundle_files(directory):
    """Accept only owned regular files and directories before opening any report asset."""
    require(stat.S_ISDIR(directory.lstat().st_mode), "Report output must be a directory", "bundle")
    files = {}
    pending = [directory]
    while pending:
        for path in pending.pop().iterdir():
            info = path.lstat()
            if stat.S_ISDIR(info.st_mode):
                pending.append(path)
            else:
                require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1,
                        "Report output cannot contain links or special files", "bundle")
                files[path.relative_to(directory).as_posix()] = path
    require("index.html" in files, "Generator did not produce index.html", "bundle")
    return files


def style_element(css, media):
    media_attr = "" if media is None else f' media="{escape(media, quote=True)}"'
    # Stylesheets are emitted as raw text in a newly created style element.
    css = re.sub(r"</style", lambda _: r"\3c /style", css, flags=re.IGNORECASE)
    return f"<style{media_attr}>{css}</style>"


def css_unescape(match):
    if match[1] is not None:
        codepoint = int(match[1], 16)
        return chr(codepoint) if 0 < codepoint <= 0x10ffff and not 0xd800 <= codepoint <= 0xdfff else "\ufffd"
    char = match[0][1:]
    return "" if char in {"\r\n", "\r", "\n", "\f"} else char


def css_url(value):
    if value.startswith(('"', "'")):
        value = value[1:-1]
    return re.sub(CSS_ESCAPE, css_unescape, value, flags=re.IGNORECASE | re.DOTALL)


def serialize(attrs):
    return "".join(f' {name}="{escape(value, quote=True)}"' for name, value in attrs.items())


class PassiveReport(HTMLParser):
    def __init__(self, files):
        super().__init__(convert_charrefs=True)
        self.files = files
        self.body = []
        self.styles = []
        self.images = {}
        self.raw = None
        self.style_media = None
        self.html_attrs = {"lang": "en"}
        self.body_attrs = {}

    def asset(self, src, base=None, suffixes=None):
        try:
            url = urlsplit(src)
        except ValueError:
            return None
        path = PurePosixPath(unquote(url.path))
        if url.scheme or url.netloc or not url.path or path.is_absolute():
            return None
        if suffixes is not None and path.suffix.lower() not in suffixes:
            return None
        safe = "\\" not in str(path) and "\0" not in str(path)
        if base is not None:
            path = PurePosixPath(normpath(base / path))
        require(safe and ".." not in path.parts, "Report asset path escapes the bundle", "bundle")
        require(path.as_posix() in self.files, "Missing local report asset", "bundle")
        return path, url.fragment

    def image(self, src, base=None):
        src = src.lstrip(" \t\r\n\f")
        if base is None and src[:5].lower() == "data:":
            header, comma, _ = src[5:].partition(",")
            mime = header.partition(";")[0].strip().lower()
            return src if comma and mime in IMAGE_MIME_TYPES else None
        asset = self.asset(src, base, IMAGE_TYPES if base is not None else None)
        if asset is None:
            return None
        path, fragment = asset
        mime = IMAGE_TYPES.get(path.suffix.lower())
        require(mime is not None, "Unsupported report image format", "bundle")
        if path not in self.images:
            content = self.files[path.as_posix()].read_bytes()
            self.images[path] = f"data:{mime};base64,{b64encode(content).decode('ascii')}"
        if not fragment:
            return self.images[path]
        # Preserve existing URL escapes and SVG view syntax inside a quoted CSS URL.
        encoded_fragment = quote(fragment, safe="%!$&'()*+,;=:/?@#")
        return f"{self.images[path]}#{encoded_fragment}"

    def stylesheet(self, path, importing=()):
        css = self.files[path.as_posix()].read_text(encoding="utf-8-sig")
        return self.css(css, path.parent, (*importing, path))

    def css(self, css, base=PurePosixPath("."), importing=None):
        def embed(match):
            directive = match["import"]
            url = match["url"]
            if directive is not None and importing is not None:
                asset = self.asset(css_url(url or match["string"]), base)
                if asset is None:
                    return match[0]
                path, _ = asset
                # Keep the browser's import conditions and cascade. Drop cycle edges.
                imported = "" if path in importing else self.stylesheet(path, importing)
                return f'{directive}url("data:text/css;charset=utf-8,{quote(imported, safe="")}")'
            if url is None:
                return match[0]
            image = self.image(css_url(url), base)
            return f'url("{image}")' if image else match[0]

        return CSS_TOKEN.sub(embed, css)

    def attributes(self, attrs):
        allowed = {name: value for name, value in attrs.items()
                   if name in ATTRIBUTES or re.fullmatch(r"(?:aria|data)-[a-z0-9_-]+", name)}
        if "style" in allowed:
            allowed["style"] = self.css(allowed["style"])
        return allowed

    def handle_starttag(self, tag, attrs):
        if self.raw:
            return
        attrs = {name: value or "" for name, value in attrs}
        if tag in {"script", "style", "title"}:
            self.raw = tag
            if tag == "style":
                self.style_media = attrs.get("media")
        elif tag == "link" and attrs.get("rel", "").lower() == "stylesheet":
            asset = self.asset(attrs.get("href", ""))
            if asset is not None:
                path, _ = asset
                self.styles.append(style_element(self.stylesheet(path), attrs.get("media")))
        elif tag == "html":
            self.html_attrs.update(self.attributes(attrs))
        elif tag == "body":
            self.body_attrs.update(self.attributes(attrs))
        elif tag == "img" or tag in ELEMENTS:
            allowed = self.attributes(attrs)
            if tag == "img":
                src = self.image(attrs.get("src", ""))
                if src is None:
                    return
                allowed["src"] = src
            self.body.append(f"<{tag}{serialize(allowed)}>")

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if self.raw == tag:
            self.raw = None
        elif self.raw is None and tag in ELEMENTS - VOID:
            self.body.append(f"</{tag}>")

    def handle_data(self, data):
        if self.raw == "style":
            self.styles.append(style_element(self.css(data, importing=()), self.style_media))
        elif self.raw is None:
            self.body.append(escape(data))


def compile_report(directory, title):
    files = bundle_files(directory)
    parser = PassiveReport(files)
    parser.feed(files["index.html"].read_text(encoding="utf-8"))
    parser.close()
    body = "".join(parser.body)
    require(body.strip(), "Report index.html is empty", "bundle")
    return document(title, REPORT_POLICY, body, "".join(parser.styles),
                    serialize(parser.html_attrs), serialize(parser.body_attrs))


GALLERY_STYLE = """<style>
:root { color-scheme: dark; font: 15px/1.4 system-ui, sans-serif; color: #ecf0f3; background: #20262c }
* { box-sizing: border-box }
body { max-width: 1440px; margin: 0 auto; padding: 16px clamp(12px, 2vw, 24px) 24px }
h1 { font-size: 1rem; font-weight: 630; margin: 0 0 12px }
.gallery { display: grid; gap: 16px; align-items: start }
article { min-width: 0 }
iframe, .empty { width: 100%; aspect-ratio: 210 / 297; display: block; border: 0; background: #fff; border-radius: 3px }
.empty { display: grid; place-items: center; padding: 16px; text-align: center; color: #c4cbd0;
         background: #2a323a; border: 1px solid #47515b }
.caption { display: flex; justify-content: space-between; flex-wrap: wrap; align-items: baseline;
           gap: 2px 8px; padding: 6px 0 0 }
h2 { margin: 0; font-size: .88rem; font-weight: 620; overflow-wrap: anywhere }
.meta { font-size: .73rem; color: #bfc9d0; font-variant-numeric: tabular-nums }
.generated .status { color: #b8e3c3 }
.stale .status, .failed .status { color: #ffd18f }
@media (min-width: 600px) { .gallery { grid-template-columns: repeat(2, minmax(0, 1fr)) } }
@media (min-width: 980px) { .gallery { grid-template-columns: repeat(3, minmax(0, 1fr)) } }
@media (min-width: 1280px) { .gallery { grid-template-columns: repeat(4, minmax(0, 1fr)) } }
</style>"""
STATUS_LABELS = {
    "generated": "New", "reused": "Reused", "stale": "Update failed · stale",
    "failed": "Update failed",
}


def render_gallery(reports):
    cards = []
    for item, report in reports:
        name = escape(item["project"], quote=True)
        status = item["status"]
        label = STATUS_LABELS[status]
        if report is None:
            artwork = '<div class="empty">Not yet generated</div>'
            date = ""
        else:
            artwork = f'<iframe title="{name} report" sandbox srcdoc="{escape(report, quote=True)}"></iframe>'
            generated = escape(item["generated_at"], quote=True)
            date = f'<time datetime="{generated}" title="{generated}">{generated[:10]} UTC</time> · '
        cards.append(f'<article class="{status}">{artwork}<div class="caption"><h2>{name}</h2>'
                     f'<div class="meta">{date}<span class="status">{label}</span></div></div></article>')
    body = '<h1>Project reports</h1><main class="gallery">' + "".join(cards) + "</main>"
    if not cards:
        body += "<p>No Projects have enabled reporting.</p>"
    return document("Project reports", GALLERY_POLICY, body, GALLERY_STYLE)
