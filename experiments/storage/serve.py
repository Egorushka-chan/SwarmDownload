"""Loopback source for the storage experiment (Python 3.11+)."""
import argparse
import hashlib
import json
import re
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit


EXPECTED = "85431041f13b3167716ccea69903346b00864ee0e77d01337d0cef52f213dc12"
ASSETS = {"/": ("index.html", "text/html"), "/worker.js": ("worker.js", "text/javascript")}


class Handler(BaseHTTPRequestHandler):
    def __init__(self, *args, source, manifest, **kwargs):
        self.source = source
        self.manifest = manifest
        super().__init__(*args, **kwargs)

    def do_GET(self):
        path = urlsplit(self.path).path
        headers = {}
        if path in ASSETS:
            name, mime = ASSETS[path]
            body = Path(__file__).with_name(name).read_bytes()
        elif path == "/manifest":
            mime, body = "application/json", json.dumps(self.manifest).encode()
        elif path == "/source":
            match = re.fullmatch(r"bytes=(\d+)-(\d+)", self.headers.get("Range", ""))
            if not match:
                return self.send_error(416)
            start, end = map(int, match.groups())
            size = self.manifest["size"]
            if not 0 <= start <= end < size or end-start+1 > self.manifest["blockSize"]:
                return self.send_error(416)
            with self.source.open("rb") as file:
                file.seek(start)
                body = file.read(end-start+1)
            mime = "application/octet-stream"
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
            self.log_message("range %s-%s", start, end)
        else:
            return self.send_error(404)
        self.send_response(206 if headers else 200)
        for key, value in headers.items():
            self.send_header(key, value)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--block-mib", choices=(1, 2, 4, 8), type=int, required=True)
    parser.add_argument("--port", type=int, default=18734)
    args = parser.parse_args()
    block_size = args.block_mib * 1024**2
    hashes = []
    digest = hashlib.sha256()
    with args.source.open("rb") as source:
        while data := source.read(block_size):
            hashes.append(hashlib.sha256(data).hexdigest())
            digest.update(data)
    if digest.hexdigest() != EXPECTED:
        raise SystemExit("Incorrect source SHA-256")
    manifest = dict(size=args.source.stat().st_size, blockSize=block_size, hashes=hashes, sha256=EXPECTED)
    handler = partial(Handler, source=args.source, manifest=manifest)
    ThreadingHTTPServer(("127.0.0.1", args.port), handler).serve_forever()
