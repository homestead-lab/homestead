"""The app shell's files (#705): how they are cached and sent.

A script or stylesheet asked for with ?v= naming the running release (the page
versions every one) never changes under that name, so the browser keeps it for
good. The page itself never is: it is what says which release is running.
Everything else is revalidated: it carries an ETag and a browser that already
has it gets a 304 with no body. Text is sent gzipped when the browser accepts it, compressed once
and kept in memory with the file until the file changes on disk.

demo.js and its demo-<area>.js parts are made-up data for the screenshots and the
live demo; a plain visit is served the page without them, so a real install neither
downloads nor parses them.

A vendored file named by its content (Name.<first 10 hex of its sha256>.woff2,
as scripts/subset_fonts.py names the fonts) is kept for good too, but only
while the bytes on disk still hash to that name (#982).

A build that is not a release (CI's "ci", a plain docker build's "dev") would name
every build the same, so a kept file could outlive a change. Its files are named by
a hash of the web folder instead (asset_version), and the page is served with that
name in place of the source version, so these builds are kept for good too. A
vendored library file asked for as /vendor/@<version>/... is kept for good while
<version> is the one the page names (noVNC and Monaco load many files by relative path
that no ?v= can reach). Such a build answers with that name too (header_version), so a
page compares like with like and offers a reload only when the build really changed.

A source checkout started without HOMESTEAD_VERSION (CONTRIBUTING.md) runs under the
release string it was cut from, but its files change with every edit: they are named
by the web folder's hash as well, while it still says it is that release.

The page's big per-tick reads (COMPRESSED_ANSWERS) are gzipped as well (#982).
Nothing else from /api is: compressing an answer that holds a secret next to
text the requester chose lets the answer's size give the secret away (BREACH),
so the list holds only summary and list reads any role may see.
"""
import gzip
import hashlib
import json
import os
import re
import threading
import urllib.parse

KEEP = "public, max-age=31536000, immutable"
REVALIDATE = "no-cache"
# Smaller than this is not worth a gzip header and a second copy in memory.
MIN_GZIP = 1024
COMPRESSIBLE = ("text/", "application/javascript", "application/json",
                "application/manifest+json", "image/svg+xml")
# The demo's tags: demo.js and its demo-<area>.js parts (#1335), the same shape as
# isDemoFile in tests/helpers/demo-source.js.
DEMO_SCRIPT = re.compile(rb'<script src="/js/demo(-[a-z-]+)?\.js')
FINGERPRINT = re.compile(r"\.([0-9a-f]{10})\.[a-z0-9]+$")
# The reads a page repeats on every tick and that grow with the cluster. Each is a
# GET any role may read (tests/test_api_compression.py checks); add one only if no
# answer it gives can hold a secret, a log line or a value masked for some roles.
# /api/alerts is left out (each person's own acknowledgements and push devices: a value that differs by
# who asks), and /api/gitops (Flux's message can name repositories and Secrets) (#1211).
COMPRESSED_ANSWERS = frozenset((
    "/api/overview", "/api/nodes", "/api/nodes/uptime", "/api/history/long", "/api/uptime",
    "/api/workloads", "/api/volumes", "/api/storage", "/api/lh/overview", "/api/operations",
    "/api/image-updates", "/api/storage/forecast", "/api/history", "/api/longhorn/capacity"))
# Below about one packet gzip saves nothing a user would notice.
MIN_ANSWER_GZIP = 1400
ANSWER_LEVEL = 5

RELEASE = re.compile(r"\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.]+)?")
PAGE_VERSION = re.compile(rb"\?v=[0-9A-Za-z._+-]+")
# Read as the server starts: every image sets HOMESTEAD_VERSION (the Dockerfile).
SOURCE_CHECKOUT = not os.environ.get("HOMESTEAD_VERSION")

_files = {}
_tree = {}
_lock = threading.Lock()


def forget():
    """Drop every file kept in memory (tests, and a page that changed under us)."""
    with _lock:
        _files.clear()
        _tree.clear()


def _signature(webroot):
    """(path, size, mtime) of every file under the web folder: cheap to read, changes
    whenever any file does."""
    found = []
    for folder, _, names in os.walk(webroot):
        for name in sorted(names):
            path = os.path.join(folder, name)
            try:
                stat = os.stat(path)
            except OSError:
                continue
            found.append((path, stat.st_size, stat.st_mtime_ns))
    return tuple(sorted(found))


def asset_version(version, webroot, refresh=False):
    """The name the page gives its files. A release image names itself; any other build
    ("ci", "dev", a source checkout) is named by a hash of the web folder's bytes, so two
    builds never share a name. The hash is kept and read again only when refresh is set
    (the page is asked for) and a file changed on disk."""
    if not webroot or (RELEASE.fullmatch(version or "") and not SOURCE_CHECKOUT):
        return version or ""
    with _lock:
        kept = _tree.get(webroot)
    if kept and not refresh:
        return kept["token"]
    signature = _signature(webroot)
    if kept and kept["signature"] == signature:
        return kept["token"]
    digest = hashlib.sha256()
    for path, _, _ in signature:
        digest.update(os.path.relpath(path, webroot).encode() + b"\0")
        try:
            with open(path, "rb") as handle:
                digest.update(hashlib.sha256(handle.read()).digest())
        except OSError:
            continue  # gone or unreadable since the walk (an editor's temp file)
    token = "c" + digest.hexdigest()[:12]
    with _lock:
        _tree[webroot] = {"signature": signature, "token": token}
    return token


def header_version(version, webroot):
    """What X-Homestead-Version says: a release (a source checkout's too) names itself,
    which linked clusters and the update checks read; any other build names the hash
    its page names its files by, so auth.js compares it with the page's own name."""
    return version if RELEASE.fullmatch(version or "") else asset_version(version, webroot)


def _without_demo(page):
    return b"".join(line for line in page.splitlines(keepends=True) if not DEMO_SCRIPT.search(line))


def _changed(path, plain_page):
    """The file differs on disk from the copy kept (so the build's name may have moved on)."""
    try:
        stat = os.stat(path)
    except OSError:
        return False
    with _lock:
        kept = _files.get((path, plain_page))
    return bool(kept) and kept["stamp"][:2] != (stat.st_mtime_ns, stat.st_size)


def _entry(path, plain_page, token=""):
    """The file's bytes, ETag and gzip copy, read again only when it changed on disk."""
    stat = os.stat(path)
    key, stamp = (path, plain_page), (stat.st_mtime_ns, stat.st_size, token)
    with _lock:
        kept = _files.get(key)
    if kept and kept["stamp"] == stamp:
        return kept
    with open(path, "rb") as handle:
        body = handle.read()
    if plain_page:
        body = _without_demo(body)
    if token and path.endswith(".html"):
        # The page names its files by the running build, whatever version was written in.
        body = PAGE_VERSION.sub(b"?v=" + token.encode(), body)
    entry = {"stamp": stamp, "body": body, "gzip": None,
             "etag": '"' + hashlib.sha256(body).hexdigest()[:24] + '"'}
    with _lock:
        _files[key] = entry
    return entry


def _vendor_version(request_path):
    """The version a /vendor/@<version>/... path names ("" for any other path)."""
    match = re.fullmatch(r"/vendor/@([A-Za-z0-9][A-Za-z0-9.+-]*)/.+", request_path or "")
    return match.group(1) if match else ""


def _wants_gzip(handler):
    """Accept-Encoding names gzip, and not with q=0."""
    for part in (handler.headers.get("Accept-Encoding", "") or "").split(","):
        coding, *params = [piece.strip() for piece in part.split(";")]
        if coding.lower() != "gzip":
            continue
        for param in params:
            name, _, value = param.partition("=")
            if name.strip().lower() == "q":
                try:
                    return float(value) > 0
                except ValueError:
                    return False
        return True
    return False


def _fingerprinted(path, entry):
    """The file is named by its content and the bytes still match the name."""
    match = FINGERPRINT.search(os.path.basename(path))
    return bool(match) and entry["etag"][1:].startswith(match.group(1))


def answer(handler, code, body, ctype):
    """The bytes _send writes for body, gzipped when it is one of the page's big
    listed reads and the browser accepts gzip; the headers that go with it are
    added to the handler's own."""
    if isinstance(body, (dict, list)):
        body = json.dumps(body).encode()
    elif isinstance(body, str):
        body = body.encode()
    extra = handler._extra_headers or []
    if (code != 200 or getattr(handler, "command", "") != "GET" or not ctype.startswith("application/json")
            or urllib.parse.urlsplit(handler.path or "").path not in COMPRESSED_ANSWERS
            or any(name.lower() in ("content-encoding", "content-disposition") for name, _ in extra)):
        return body
    headers = [("Vary", "Accept-Encoding")]
    if len(body) >= MIN_ANSWER_GZIP and _wants_gzip(handler):
        body = gzip.compress(body, compresslevel=ANSWER_LEVEL, mtime=0)
        headers.append(("Content-Encoding", "gzip"))
    handler._extra_headers = list(extra) + headers
    return body


def _matches(entry, wanted):
    """If-None-Match: weak tags match too (a proxy that re-encodes weakens them), and *."""
    tags = [tag.strip() for tag in wanted.split(",") if tag.strip()]
    return "*" in tags or entry["etag"] in [tag[2:] if tag.startswith("W/") else tag for tag in tags]


def serve(handler, path, ctype, cache="", version="", webroot=""):
    """Send one static file. cache overrides the policy for files that set their own
    (icons, the service worker); a file asked for with ?v= naming the running
    version is kept for good either way."""
    query = urllib.parse.parse_qs(urllib.parse.urlparse(handler.path).query)
    page = ctype.startswith("text/html")
    plain_page = page and (query.get("demo") or [""])[0] != "1"
    try:
        token = asset_version(version, webroot, refresh=page or _changed(path, plain_page))
        entry = _entry(path, plain_page, token)
    except (FileNotFoundError, NotADirectoryError):
        return handler._send(404, {"error": "not found"})
    named = urllib.parse.urlsplit(handler.path).path
    versioned = token and token in ((query.get("v") or [""])[0], _vendor_version(named))
    policy = KEEP if not page and (versioned or _fingerprinted(path, entry)) else (cache or REVALIDATE)
    compressible = ctype.startswith(COMPRESSIBLE) and len(entry["body"]) >= MIN_GZIP
    headers = [("Cache-Control", policy), ("ETag", entry["etag"])]
    if compressible:
        headers.append(("Vary", "Accept-Encoding"))
    if _matches(entry, handler.headers.get("If-None-Match", "")):
        handler.send_response(304)
        for name, value in list(getattr(handler, "_extra_headers", None) or []) + headers:
            handler.send_header(name, value)
        handler._security_headers()
        handler.end_headers()
        return None
    body = entry["body"]
    if compressible and _wants_gzip(handler):
        if entry["gzip"] is None:
            entry["gzip"] = gzip.compress(body, compresslevel=6, mtime=0)
        body = entry["gzip"]
        headers.append(("Content-Encoding", "gzip"))
    handler._extra_headers = list(getattr(handler, "_extra_headers", None) or []) + headers
    return handler._send(200, body, ctype)
