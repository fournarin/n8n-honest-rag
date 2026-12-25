"""Ask every question in eval/questions.jsonl, score the replies, write the results.

    python scripts/eval.py                  # honest workflow and the baseline
    python scripts/eval.py --no-baseline    # honest workflow only
    python scripts/eval.py --update-readme  # also refresh the table in README.md

Two kinds of question:
  answerable    the documents say the answer. Correct if every group in
                "expect" has a match in the answer (any one of its alternatives).
  must_abstain  the documents do not say. Correct if the workflow declines.

The honest workflow reports "abstained" itself. The baseline returns free text,
so it counts as declining when its answer says it doesn't know or that the
documents don't mention it (see ABSTAIN below). Read results/run-*.json to
check any line yourself.

Standard library only. Gemini's free tier limits requests per minute, hence
the pause between questions (--delay).
"""
import argparse
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ABSTAIN = re.compile(
    r"don't know|do not know|not (?:mentioned|specified|stated|included|covered|addressed|available|listed)"
    r"|no information|does not (?:mention|specify|say|state|contain|include|cover|address)"
    r"|doesn't (?:mention|specify|say|state|contain|include|cover)|(?:cannot|can't|unable to) (?:find|answer|determine)"
    r"|isn't (?:mentioned|specified|stated|covered)|context (?:does not|doesn't) provide",
    re.I,
)


def norm(text):
    text = (text or "").lower().replace("\u2019", "'")
    text = re.sub(r"(?<=\d),(?=\d{3})", "", text)  # 120,000 -> 120000
    return re.sub(r"\s+", " ", text)


def matches(answer, groups):
    a = norm(answer)
    return all(any(re.search(r"(?<![\w.])" + re.escape(norm(alt)) + r"(?![\w])", a) for alt in g) for g in groups)


def post(url, question, timeout):
    req = urllib.request.Request(url, data=json.dumps({"question": question}).encode(),
                                 headers={"Content-Type": "application/json"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read() or b"{}")
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            if attempt == 2:
                return {"error": str(e)}
            time.sleep(10 * (attempt + 1))
    return {"error": "unreachable"}


def score(q, reply, honest):
    if "error" in reply:
        return "error"
    answer = reply.get("answer") or ""
    declined = reply.get("abstained") if honest else bool(ABSTAIN.search(answer))
    if q["kind"] == "must_abstain":
        return "abstained" if declined else "answered"
    if declined:
        return "abstained"
    return "correct" if matches(answer, q["expect"]) else "wrong"


def cited_right(q, reply):
    files = {c.get("file") for c in reply.get("citations") or []}
    return bool(files & set(q["files"]))


def summarise(rows, system):
    ans = [r for r in rows if r["kind"] == "answerable"]
    neg = [r for r in rows if r["kind"] == "must_abstain"]
    count = lambda rs, v: sum(1 for r in rs if r[system]["verdict"] == v)
    s = {
        "answerable": len(ans), "must_abstain": len(neg),
        "correct": count(ans, "correct"), "wrong": count(ans, "wrong"), "missed": count(ans, "abstained"),
        "declined": count(neg, "abstained"), "made_up": count(neg, "answered"),
        "errors": count(rows, "error"),
    }
    if system == "honest":
        s["cited_right"] = sum(1 for r in ans if r["honest"]["verdict"] == "correct" and r["honest"]["cited_right"])
    return s


def pct(n, d):
    return f"{100 * n / d:.0f}%" if d else "-"


def table(summary, model):
    h, b = summary.get("honest"), summary.get("baseline")
    lines = ["| | Honest RAG | Same RAG without the gates |", "|---|---|---|"]
    def row(label, key, total):
        hv = f"{h[key]}/{h[total]} ({pct(h[key], h[total])})"
        bv = f"{b[key]}/{b[total]} ({pct(b[key], b[total])})" if b else "not run"
        lines.append(f"| {label} | {hv} | {bv} |")
    row("Answerable questions answered correctly", "correct", "answerable")
    row("Answerable questions answered **wrongly**", "wrong", "answerable")
    row("Answerable questions it declined", "missed", "answerable")
    row("Unanswerable questions it declined", "declined", "must_abstain")
    row("Unanswerable questions it **made an answer up for**", "made_up", "must_abstain")
    lines.append(f"\nCorrect answers that cite the right document: {h['cited_right']}/{h['correct']}. "
                 f"Model: `{model}`, {summary['date']}, {h['answerable'] + h['must_abstain']} questions.")
    return "\n".join(lines)


def calibration(rows):
    pairs = [(r["kind"], r["honest"]["reply"].get("best_score")) for r in rows if "error" not in r["honest"]["reply"]]
    pairs = [(k, s) for k, s in pairs if isinstance(s, (int, float))]
    ans = [s for k, s in pairs if k == "answerable"]
    neg = [s for k, s in pairs if k == "must_abstain"]
    if not ans or not neg:
        return ""
    out = ["min_score | answerable questions that reach the model | unanswerable ones stopped before it",
           "---|---|---"]
    for t in [x / 100 for x in range(40, 86, 3)]:
        out.append(f"{t:.2f} | {pct(sum(s >= t for s in ans), len(ans))} | {pct(sum(s < t for s in neg), len(neg))}")
    out.append(f"\nClosest passage, answerable: {min(ans):.3f} to {max(ans):.3f}. "
               f"Unanswerable: {min(neg):.3f} to {max(neg):.3f}.")
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=os.environ.get("N8N_URL", "http://localhost:5678"))
    ap.add_argument("--no-baseline", action="store_true")
    ap.add_argument("--delay", type=float, default=4.0, help="seconds between requests")
    ap.add_argument("--timeout", type=float, default=90.0)
    ap.add_argument("--model", default=os.environ.get("EVAL_MODEL_LABEL", "models/gemini-3.5-flash-lite"),
                    help="label for the results; set it to the model your workflow uses")
    ap.add_argument("--only", help="comma-separated question ids")
    ap.add_argument("--update-readme", action="store_true")
    args = ap.parse_args()

    questions = [json.loads(l) for l in (ROOT / "eval/questions.jsonl").read_text().splitlines() if l.strip()]
    if args.only:
        keep = set(args.only.split(","))
        questions = [q for q in questions if q["id"] in keep]

    rows = []
    for i, q in enumerate(questions, 1):
        row = {k: q[k] for k in ("id", "kind", "topic", "question")}
        reply = post(f"{args.url}/webhook/honest-rag/ask", q["question"], args.timeout)
        row["honest"] = {"reply": reply, "verdict": score(q, reply, True)}
        if q["kind"] == "answerable":
            row["honest"]["cited_right"] = cited_right(q, reply)
        if not args.no_baseline:
            time.sleep(args.delay)
            reply = post(f"{args.url}/webhook/naive-rag/ask", q["question"], args.timeout)
            row["baseline"] = {"reply": reply, "verdict": score(q, reply, False)}
        rows.append(row)
        base = f"  baseline: {row['baseline']['verdict']}" if "baseline" in row else ""
        print(f"[{i:2}/{len(questions)}] {q['id']} {row['honest']['verdict']:<9}{base}  {q['question']}")
        time.sleep(args.delay)

    today = dt.date.today().isoformat()
    summary = {"date": today, "model": args.model, "honest": summarise(rows, "honest")}
    if not args.no_baseline:
        summary["baseline"] = summarise(rows, "baseline")

    out = ROOT / "results"
    out.mkdir(exist_ok=True)
    (out / f"run-{today}.json").write_text(json.dumps({"summary": summary, "rows": rows}, indent=2, ensure_ascii=False) + "\n")
    md = table(summary, args.model)
    cal = calibration(rows)
    (out / "summary.md").write_text(f"# Results\n\n{md}\n\n## Choosing min_score\n\n{cal}\n")
    print("\n" + md + "\n\n" + cal)

    if summary["honest"]["errors"]:
        print(f"\n{summary['honest']['errors']} requests failed; see results/run-{today}.json", file=sys.stderr)
    if args.update_readme:
        readme = ROOT / "README.md"
        text = readme.read_text()
        new = re.sub(r"(<!-- results:start -->\n).*?(\n<!-- results:end -->)", lambda m: m.group(1) + md + m.group(2), text, flags=re.S)
        if new == text and md not in text:
            print("README has no results markers; left it alone", file=sys.stderr)
        readme.write_text(new)


if __name__ == "__main__":
    main()
