#!/usr/bin/env python3
"""A stand-in llama-swap for the command tests. No models, no GPU.

  fake_router.py <host> <port> <state-dir>

Every request is appended to <state-dir>/requests.log as "METHOD path" (plus
the JSON body for POSTs). /running answers from <state-dir>/running.json when
it exists, so a test can say what is loaded. sd-server's native job API
(/upstream/<model>/sdcpp/v1/img_gen, vid_gen, jobs/<id>, cancel) answers
with a finished job whose media is a few fixed bytes; a prompt containing
"fail" makes the job fail, and one containing "slow" never finishes.
"""

import base64
import http.server
import json
import os
import re
import sys

HOST, PORT, STATE = sys.argv[1], int(sys.argv[2]), sys.argv[3]

JOBS = {}
LOADED = []  # models a generation request loaded, as llama-swap would
PNG = base64.b64encode(b"PNGDATA").decode()
AVI = base64.b64encode(b"AVIDATA").decode()


def job_doc(jid):
    kind, body = JOBS[jid]
    doc = {"id": jid, "kind": kind, "status": "completed", "error": None,
           "progress": {"stage": "done", "completed": 4, "total": 4, "elapsed_ms": 1500}}
    if "slow" in body.get("prompt", ""):
        doc.update(status="generating", result=None, progress={"stage": "sampling", "completed": 1, "total": 4})
    elif "fail" in body.get("prompt", ""):
        doc.update(status="failed", result=None, error={"code": "generation_failed", "message": "out of memory"})
    elif kind == "vid_gen":
        fmt = body.get("output_format", "webm")
        doc["result"] = {"output_format": fmt, "mime_type": "video/" + fmt, "fps": body.get("fps"),
                         "frame_count": body.get("video_frames"), "b64_json": AVI}
    else:
        n = int(body.get("batch_count") or 1)
        doc["result"] = {"output_format": "png", "images": [{"index": i, "b64_json": PNG} for i in range(n)]}
    return doc


def log(line):
    with open(os.path.join(STATE, "requests.log"), "a") as fh:
        fh.write(line + "\n")


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, obj, status=200, ctype="application/json"):
        body = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        log("GET " + self.path)
        path = self.path.split("?")[0]
        if path == "/running":
            f = os.path.join(STATE, "running.json")
            running = json.load(open(f)) if os.path.exists(f) else [{"model": m, "state": "ready"} for m in LOADED]
            return self.reply({"running": running})
        if path == "/api/metrics/stats":
            return self.reply({"total_requests": 3, "total_input_tokens": 120, "total_output_tokens": 45})
        if path == "/api/metrics/activity":
            tok = {"input_tokens": 100, "output_tokens": 40, "cache_tokens": 60, "draft_tokens": 30,
                   "draft_acc_tokens": 21, "tokens_per_second": 70.0}
            return self.reply({"data": [
                {"model": "qwen3.6-35b", "resp_status_code": 200, "tokens": tok},
                {"model": "qwen3.6-35b", "resp_status_code": 200, "tokens": dict(tok, tokens_per_second=80.0)},
                {"model": "qwen3.6-35b", "resp_status_code": 500, "tokens": {}}]})
        if path == "/unload":
            return self.reply(b"OK", ctype="text/plain")
        if path == "/v1/models":
            return self.reply({"data": [{"id": "coder"}, {"id": "fast"}, {"id": "reason"}]})
        m = re.fullmatch(r"/upstream/[^/]+/sdcpp/v1/jobs/([A-Za-z0-9_-]+)", path)
        if m:
            if m.group(1) not in JOBS:
                return self.reply({"error": "job not found"}, 404)
            return self.reply(job_doc(m.group(1)))
        if path.startswith("/upstream/") and path.endswith("/slots"):
            return self.reply([{"id": 0, "is_processing": False}])
        if path.startswith("/upstream/"):
            return self.reply({"status": "ok"})
        return self.reply({"error": "not found"}, 404)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        log("POST %s %s" % (self.path, raw.decode(errors="replace")))
        if self.path.startswith("/api/models/unload/"):
            return self.reply(b"OK", ctype="text/plain")
        m = re.fullmatch(r"/upstream/([^/]+)/sdcpp/v1/(img_gen|vid_gen)", self.path)
        if m:
            if m.group(1) not in LOADED:
                LOADED[:] = [m.group(1)]
            m = re.fullmatch(r"/upstream/[^/]+/sdcpp/v1/(img_gen|vid_gen)", self.path)
            body = json.loads(raw or b"{}")
            jid = "job%d" % (len(JOBS) + 1)
            JOBS[jid] = (m.group(1), body)
            return self.reply({"id": jid, "kind": m.group(1), "status": "queued",
                               "poll_url": "/sdcpp/v1/jobs/" + jid}, 202)
        if re.fullmatch(r"/upstream/[^/]+/sdcpp/v1/jobs/[A-Za-z0-9_-]+/cancel", self.path):
            return self.reply({"status": "cancelled"})
        if self.path == "/v1/chat/completions":
            body = json.loads(raw or b"{}")
            return self.reply({
                "model": body.get("model"),
                "choices": [{"message": {"role": "assistant", "content": "pong"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 7, "completion_tokens": 1},
            })
        return self.reply({"error": "not found"}, 404)


http.server.ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
