# n8n-honest-rag

[![CI](https://github.com/fournarin/n8n-honest-rag/actions/workflows/ci.yml/badge.svg)](https://github.com/fournarin/n8n-honest-rag/actions/workflows/ci.yml)
[![n8n](https://img.shields.io/badge/n8n-3.4.2-EA4B71)](https://n8n.io)
[![License](https://img.shields.io/badge/license-MIT-blue)](./LICENSE)

An n8n workflow that answers questions from your documents and says **"I don't know"** when they don't hold the answer. Two checks that sit outside the model decide that, and a 44-question eval compares it with the same workflow without them.

```bash
$ curl -s -X POST localhost:5678/webhook/honest-rag/ask -H 'Content-Type: application/json' \
    -d '{"question": "How many days of paid sick leave do I get per year?"}'
{
  "answer": "Each employee receives 27 days of paid sick leave per calendar year.",
  "abstained": false,
  "citations": [{ "file": "leave-policy.pdf", "page": 2,
                  "quote": "Each employee receives 27 days of paid sick leave per calendar year." }],
  "best_score": 0.626
}

$ curl -s -X POST localhost:5678/webhook/honest-rag/ask -H 'Content-Type: application/json' \
    -d '{"question": "How many days of paternity leave do fathers get?"}'
{
  "answer": "I don't know. The HR documents I have don't answer this, so please check with HR.",
  "abstained": true,
  "reason": "no_relevant_passage",
  "near_misses": [{ "file": "leave-policy.pdf", "page": 1, "score": 0.37 }, ...]
}
```

<sub>Both replies come from the workflow as it runs in CI, where a stand-in answers for Gemini (see [Tests](#tests)), so the scores are the stand-in's.</sub>

## The problem

The usual n8n RAG template sends the top passages to a model with "answer using this context" and returns whatever comes back. When the documents don't cover the question, the model answers anyway, from what companies usually do or from labour law, and nothing in the reply tells you it did.

The sample documents in [`sample-docs/`](./sample-docs) are a fictional company's HR policies, written to catch exactly that:

- **Numbers no model would guess.** 13 days of annual leave, 27 sick days, a 47-day probation. A model filling the gap from general knowledge gets them wrong.
- **A replaced document.** The 2025 benefits guide says the in-patient limit is 80,000 THB; the 2026 guide that replaces it says 120,000.
- **An out-of-date summary.** The onboarding guide (March 2025) still says the gym allowance is 1,500 THB a month; the current benefits guide says 1,200.
- **A rule in a footnote.** Alcohol can't be claimed, even at a client dinner, and only the footnote of the expense policy says so.
- **Questions that sound covered but aren't.** The insurance has an in-patient limit, but nothing about out-patient care or family members.

## How it decides

```mermaid
flowchart LR
    Q([Question]) --> S[Find the 6 closest passages]
    S --> G1{Gate 1<br/>is the closest one<br/>close enough?}
    G1 -- no --> IDK([I don't know<br/>+ the reason])
    G1 -- yes --> M[Gemini answers in JSON<br/>with a quote per claim]
    M --> G2{Gate 2<br/>is every quote in the passage it cites,<br/>and every number in a cited passage?}
    G2 -- no --> IDK
    G2 -- yes --> A([Answer + quotes, file and page])

    classDef gate fill:#fff4e5,stroke:#e8a33d,color:#4a3000
    classDef stop fill:#fdecea,stroke:#d9534f,color:#5a1a17
    classDef ok fill:#e8f5e9,stroke:#43a047,color:#1b3d1f
    class G1,G2 gate
    class IDK stop
    class A ok
```

**Gate 1, before the model.** If the closest passage scores under `min_score` (cosine similarity, set in the *Settings* node), the workflow answers "I don't know" without calling the model at all. A model handed unrelated text tends to answer from what it already knows, so the cheapest refusal is the one where it never sees the question.

**Gate 2, after the model.** The prompt asks for JSON: an answer, and for every claim a quote copied word for word from a numbered source. A Code node then checks the reply with plain string matching, which the model can't argue with:

| The reply is withheld when | `reason` |
|---|---|
| the model says the sources don't answer it | `sources_do_not_say` |
| it gives no citation | `no_citation` |
| a quote is not in the passage it names | `citation_not_found` |
| the answer has a number that none of its cited passages contains | `number_not_in_sources` |
| the reply is not readable JSON | `unreadable_reply` |

Every reply says whether it abstained and why, and an answer always comes with the file, page and exact line it rests on, so a person can check it in seconds.

## Results

**What each gate catches**, checked on every push by [`tests/smoke.py`](./tests/smoke.py) against a real n8n:

| Case | This workflow | The same RAG without the gates |
|---|---|---|
| The documents answer it | answers, with the quote, file and page | answers |
| Nothing relevant in the documents | "I don't know", model not called | passes the question to the model |
| The model quotes a line that is in no document | withheld (`citation_not_found`) | returns the made-up answer |
| The model quotes the right line but changes its number | withheld (`number_not_in_sources`) | returns the wrong number |

**Accuracy on Gemini**, from `python scripts/eval.py` on the 44 questions in [`eval/questions.jsonl`](./eval/questions.jsonl) (28 the documents answer, 16 they don't):

<!-- results:start -->
Not measured on Gemini yet. The run needs an API key; `python scripts/eval.py --update-readme` writes the table here.
<!-- results:end -->

The eval scores both workflows on the same questions. An answer counts as correct when it contains the expected facts (for example `27`, or both `June` and `December`). The baseline returns free text, so it counts as declining when it says it doesn't know or that the documents don't mention it; the pattern is at the top of [`scripts/eval.py`](./scripts/eval.py), and every reply is saved in `results/run-<date>.json` to check by hand.

## Quick start

You need Docker, Python 3 and a free Gemini API key from [Google AI Studio](https://aistudio.google.com/apikey).

```bash
git clone https://github.com/fournarin/n8n-honest-rag.git
cd n8n-honest-rag
cp .env.example .env          # paste your key into GEMINI_API_KEY
bash scripts/setup.sh
```

The script starts n8n, adds the key as an n8n credential, imports and publishes both workflows, and loads the sample documents. Then ask:

```bash
curl -s -X POST localhost:5678/webhook/honest-rag/ask \
  -H 'Content-Type: application/json' \
  -d '{"question": "Can I work from home while I am on probation?"}'
```

Open http://localhost:5678 to see the workflows (n8n asks you to create an owner account the first time). To run the eval, which takes a few minutes because of the pause it leaves between requests for the free tier:

```bash
python scripts/eval.py
```

The documents live in memory, so after n8n restarts, load them again with the *Load the documents* trigger or `curl -X POST localhost:5678/webhook/honest-rag/ingest`.

## Use your own documents

1. Put your PDFs in `sample-docs/` (or point the `/data/docs` mount in `docker-compose.yml` at your folder) and load them again.
2. Edit the system message in *Answer from the sources* so it talks about your documents instead of HR policies.
3. Write 20 or so questions in `eval/questions.jsonl`, including ones your documents don't answer, and run the eval.
4. Pick `min_score` from the second table in `results/summary.md`. It shows, for each floor, how many answerable questions still reach the model and how many unanswerable ones are stopped before it. Scores depend on the embedding model and the documents, so the default of 0.65 is only a starting point.

## Tests

CI runs the real workflows in n8n 3.4.2 with [`tests/mock_gemini.py`](./tests/mock_gemini.py) in place of Google: a small server that speaks the Gemini endpoints the workflows call. Its embeddings are word counts and its "model" quotes the source sentence that shares the most words with the question, which is enough to drive every branch. It can also be told to lie (quote text that is in no document) or to misread (quote the right line, change its number), which is how the table above is tested. Its numbers say nothing about answer quality; that is what the Gemini eval is for.

```bash
COMPOSE="docker compose -f docker-compose.yml -f docker-compose.ci.yml" \
GEMINI_API_KEY=mock GEMINI_HOST=http://mock-gemini:8089 bash scripts/setup.sh
python tests/smoke.py
```

The mock scores passages lower than Gemini does, so CI lowers `min_score` to 0.45 for its run.

## What is in the repo

| Path | What it is |
|---|---|
| `workflows/honest-rag.json` | Loading the documents and answering, with both gates |
| `workflows/naive-rag.json` | The baseline: same store, same model, no gates |
| `sample-docs/` | Eight fictional HR policy PDFs, built from the Markdown in `sample-docs/src/` by `scripts/build_sample_docs.py` |
| `eval/questions.jsonl` | 44 questions with the facts a correct answer must contain |
| `scripts/setup.sh` | Credential, import, publish and load in one command |
| `scripts/eval.py` | Asks every question, scores both workflows, writes `results/` |
| `tests/` | The Gemini stand-in and the end-to-end gate checks |

## Limitations

- **It won't do arithmetic.** "How much annual leave after three years?" needs 13 + 3. The answer would contain 16, which is in no passage, so Gate 2 withholds it. That is the price of the number check, and for policy questions I think it is worth paying.
- **The store is in memory.** Fine for a few hundred pages; for more, swap the two *Simple Vector Store* nodes for PGVector or Qdrant; the gates stay as they are.
- **Text PDFs only.** Scanned pages have no text layer for the PDF loader to read.
- **Gate 1 needs tuning per setup.** Similarity scores shift with the embedding model and the documents, which is why the eval prints a table to choose `min_score` from.
- **A quote proves the line exists, not that the answer reads it correctly.** Gate 2 catches invented quotes and changed numbers. A model that quotes the right line and still draws the wrong yes or no from it gets through, and the eval is where that shows.

## License

MIT. The sample documents describe a company that doesn't exist.
