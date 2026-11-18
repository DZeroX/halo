#!/usr/bin/env python3
"""A stand-in Hugging Face Hub for the command tests, from a fixed fixture.

  fake_hub.py <port> <log-file>

Serves the API paths halo-resolve uses: model search, model info, the file
tree and a model card. Point halo at it with HF_ENDPOINT=http://127.0.0.1:<port>.
"""

import http.server
import json
import sys
import urllib.parse

PORT, LOG = int(sys.argv[1]), sys.argv[2]
GiB = 1024 ** 3

REPOS = {
    "acme/Widget-7B-GGUF": {
        "downloads": 12345, "likes": 67, "lastModified": "2026-11-01T00:00:00.000Z",
        "gguf": {"total": 7_000_000_000, "architecture": "qwen3", "context_length": 262144},
        "cardData": {"license": "apache-2.0"},
        "files": [("Widget-7B-Q4_K_M.gguf", 4 * GiB), ("Widget-7B-Q8_0.gguf", 8 * GiB),
                  ("Widget-7B-UD-Q5_K_XL.gguf", 5 * GiB), ("mmproj-F16.gguf", GiB // 2),
                  ("README.md", 100)],
        "readme": "---\nlicense: apache-2.0\n---\n# Widget 7B\n\nA small test model.\n",
    },
    "acme/Widget-70B-GGUF": {
        "downloads": 999, "likes": 5, "lastModified": "2026-10-15T00:00:00.000Z",
        "gguf": {"total": 70_000_000_000, "architecture": "qwen3", "context_length": 131072},
        "cardData": {"license": "mit"},
        "files": [("Q4_K_M/Widget-70B-Q4_K_M-00001-of-00002.gguf", 20 * GiB),
                  ("Q4_K_M/Widget-70B-Q4_K_M-00002-of-00002.gguf", 20 * GiB)],
        "readme": "# Widget 70B\n",
    },
}


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, obj, status=200, ctype="application/json"):
        body = obj.encode() if isinstance(obj, str) else json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        with open(LOG, "a") as fh:
            fh.write(self.path + "\n")
        url = urllib.parse.urlparse(self.path)
        path = urllib.parse.unquote(url.path)
        q = urllib.parse.parse_qs(url.query)
        if path == "/api/models":
            term = (q.get("search") or [""])[0].lower()
            hits = [r for r in REPOS if term in r.lower()]
            hits.sort(key=lambda r: -REPOS[r]["downloads"])
            return self.reply([{"id": r, "downloads": REPOS[r]["downloads"],
                                "lastModified": REPOS[r]["lastModified"]} for r in hits])
        for repo, d in REPOS.items():
            if path == "/api/models/" + repo:
                return self.reply({"id": repo, **{k: v for k, v in d.items() if k not in ("files", "readme")}})
            if path in ("/api/models/%s/tree/main" % repo,):
                return self.reply([{"type": "file", "path": p, "size": s, "lfs": {"size": s}} for p, s in d["files"]])
            if path == "/%s/raw/main/README.md" % repo:
                return self.reply(d["readme"], ctype="text/plain")
        return self.reply({"error": "Repository not found"}, 404)


http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
