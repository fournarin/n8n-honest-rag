"""A stand-in for the Gemini API, so CI can run the real workflows without a key.

It answers the three calls the workflows make: embedContent / batchEmbedContents
(bag-of-words vectors, hashed into 512 dimensions) and generateContent /
streamGenerateContent. The "model" picks the source sentence that shares the
most words with the question and quotes it, which is enough to drive every
branch of the workflow. It is not a language model and its numbers mean nothing
about answer quality; the eval against real Gemini is in scripts/eval.py.

POST /__mode {"mode": ...} switches behaviour:
  honest   quote the best sentence and answer with it (the default)
  liar     answer with a made-up figure and a quote that is in no source
  misread  quote the right sentence but get its number wrong in the answer
The last two are what Gate 2 exists to catch.

Run: python tests/mock_gemini.py 8089
"""
import hashlib
import json
import math
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DIM = 512
STOP = set("""a an and are as at be by can do does for from get how i if in is it
its me my of on or per the to what when where which who will with you your much
many there this that than have has may must not no yes long day days""".split())
MODE = {"mode": "honest"}


def tokens(text):
    out = []
    for w in re.findall(r"[a-z0-9]+", text.lower()):
        if w in STOP or len(w) < 2:
            continue
        if len(w) > 4 and w.endswith("s"):
            w = w[:-1]
        out.append(w)
    return out


def embed(text):
    v = [0.0] * DIM
    for w in tokens(text):
        h = int(hashlib.md5(w.encode()).hexdigest(), 16)
        v[h % DIM] += 1.0 if (h >> 9) & 1 else -1.0
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def prompt_text(body):
    parts = []
    si = body.get("systemInstruction") or body.get("system_instruction")
    if si:
        parts += [p.get("text", "") for p in si.get("parts", [])]
    for c in body.get("contents", []):
        parts += [p.get("text", "") for p in c.get("parts", [])]
    return "\n".join(parts)


def parse_sources(text):
    """[S1] file, page 2 \n passage ... -> {"S1": passage}"""
    found = {}
    for m in re.finditer(r"\[(S\d+)\][^\n]*\n(.*?)(?=\n\[S\d+\]|\nQuestion:|\Z)", text, re.S):
        found[m.group(1)] = m.group(2).strip()
    return found


def best_sentence(question, sources):
    q = set(tokens(question))
    best = (0, None, None)
    for sid, passage in sources.items():
        for sent in re.split(r"(?<=[.!?])\s+|\n+", passage):
            sent = re.sub(r"^\d+(\.\d+)+\s+", "", sent.strip())  # drop a clause number like "4.1"
            if len(sent.split()) < 4:
                continue
            score = len(q & set(tokens(sent)))
            if score > best[0]:
                best = (score, sid, sent)
    return best


def generate(body):
    text = prompt_text(body)
    wants_json = '"citations"' in text
    qm = re.search(r"Question:\s*(.+)", text)
    question = qm.group(1).strip() if qm else ""
    sources = parse_sources(text)
    if not sources:  # the naive prompt: plain context block
        cm = re.search(r"Context:\s*(.*?)\nQuestion:", text, re.S)
        sources = {"S1": cm.group(1)} if cm else {}
    if MODE["mode"] == "liar":
        if wants_json:
            return json.dumps({"answer": "Employees get 30 days.",
                               "citations": [{"source": "S1", "quote": "Employees receive 30 days of paid leave."}]})
        return "Employees get 30 days."
    score, sid, sent = best_sentence(question, sources)
    if MODE["mode"] == "misread" and score >= 2:
        wrong = re.sub(r"\d[\d,]*", lambda m: str(int(m.group().replace(",", "")) + 3), sent, count=1)
        if wants_json:
            return json.dumps({"answer": wrong, "citations": [{"source": sid, "quote": sent}]})
        return wrong
    if score < 2:
        return json.dumps({"answer": None, "citations": []}) if wants_json else "I don't know."
    if wants_json:
        return json.dumps({"answer": sent, "citations": [{"source": sid, "quote": sent}]})
    return sent


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, obj, status=200):
        data = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path.startswith("/v1beta/models"):
            return self.send({"models": [{"name": "models/mock-embedding", "description": "mock"},
                                         {"name": "models/mock-chat", "description": "mock"}]})
        self.send({"ok": True})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        path = self.path.split("?")[0]
        if path == "/__mode":
            MODE["mode"] = body.get("mode", "honest")
            return self.send(MODE)
        if path.endswith(":batchEmbedContents"):
            vecs = [{"values": embed(" ".join(p.get("text", "") for p in r["content"]["parts"]))}
                    for r in body.get("requests", [])]
            return self.send({"embeddings": vecs})
        if path.endswith(":embedContent"):
            t = " ".join(p.get("text", "") for p in body["content"]["parts"])
            return self.send({"embedding": {"values": embed(t)}})
        if path.endswith(":generateContent") or path.endswith(":streamGenerateContent"):
            reply = {"candidates": [{"content": {"role": "model", "parts": [{"text": generate(body)}]},
                                     "finishReason": "STOP", "index": 0}],
                     "usageMetadata": {"promptTokenCount": 1, "candidatesTokenCount": 1, "totalTokenCount": 2}}
            if path.endswith(":streamGenerateContent"):
                data = ("data: " + json.dumps(reply) + "\r\n\r\n").encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return None
            return self.send(reply)
        self.send({"error": {"code": 404, "message": "not mocked: " + path}}, 404)


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8089
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
