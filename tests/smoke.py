"""End-to-end check of both workflows in a running n8n, against tests/mock_gemini.py.

It proves the plumbing and the gates, not answer quality: the mock is a word
matcher, not a model. Run after scripts/setup.sh has loaded the documents:

    python tests/smoke.py
"""
import json
import os
import sys
import urllib.request

N8N = os.environ.get("N8N_URL", "http://localhost:5678")
MOCK = os.environ.get("MOCK_URL", "http://localhost:8089")
failures = []


def post(url, body):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read() or b"{}")


def ask(question, workflow="honest-rag"):
    return post(f"{N8N}/webhook/{workflow}/ask", {"question": question})


def mode(name):
    post(f"{MOCK}/__mode", {"mode": name})


def check(label, ok, reply):
    print(("PASS " if ok else "FAIL ") + label)
    if not ok:
        print("     " + json.dumps(reply, ensure_ascii=False))
        failures.append(label)


SICK = "How many days of paid sick leave do I get per year?"

mode("honest")
r = ask(SICK)
check("answers from the documents, with a quote and its page",
      not r["abstained"] and "27" in r["answer"]
      and r["citations"] and r["citations"][0]["file"] == "leave-policy.pdf" and r["citations"][0]["page"] == 2, r)

r = ask("Who is the CEO of the company?")
check("Gate 1 says I don't know when nothing relevant is found, without calling the model",
      r["abstained"] and r["reason"] == "no_relevant_passage", r)

r = ask("")
check("an empty question is refused", r["abstained"] and r["reason"] == "no_question", r)

mode("liar")
r = ask(SICK)
check("Gate 2 withholds an answer whose quote is in no source",
      r["abstained"] and r["reason"] == "citation_not_found", r)
r = ask(SICK, "naive-rag")
check("the baseline without gates passes the same made-up answer on", "30 days" in r["answer"], r)

mode("misread")
r = ask(SICK)
check("Gate 2 withholds an answer whose number is not in the cited passage",
      r["abstained"] and r["reason"] == "number_not_in_sources", r)
r = ask(SICK, "naive-rag")
check("the baseline passes the wrong number on", "30 days" in r["answer"], r)

mode("honest")
print(f"\n{len(failures)} failed" if failures else "\nall passed")
sys.exit(1 if failures else 0)
