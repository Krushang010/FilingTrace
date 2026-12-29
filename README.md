# FilingTrace

**Agentic RAG for Indian equity research** · Python · LangGraph · FastAPI · Streamlit

Upload a company’s filings, compare quarters and open the PDF page behind an answer. FilingTrace uses Python for financial calculations and a retrieval agent for questions about what management said and why.

**Project status** — A single-user application that runs locally and uses the OpenAI API for model calls. A fresh clone starts with only an API key. The [worked example](#a-comparison-that-looks-right) and [evaluation](#evaluation) can be reviewed without an API key.

## A comparison that looks right

> How much did Subros Limited’s profit after tax grow in Q2 FY27?

On page 2 of the earnings call, management compared ₹44.64 crore with ₹40.59 crore. Both figures appear in the quarterly results. The catch is that they come from different accounting statements. Dividing them gives roughly 10% growth but mixes consolidated and standalone profit.

FilingTrace flagged the mismatch and calculated each comparison using the same accounting basis.

| Profit after tax | Q2 FY27 | Q2 FY26 | YoY change | Quarterly results |
|---|---:|---:|---:|---|
| Consolidated | ₹44.64 cr | ₹40.74 cr | **+9.6%** | PDF p. 9 |
| Standalone | ₹44.62 cr | ₹40.59 cr | **+9.9%** | PDF p. 3 |

For consolidated profit, `(44.64 ÷ 40.74 − 1) × 100 = 9.57%`. The number engine can calculate this from saved figures with zero additional model calls. Preparing the documents can incur a separate cost.

## What you can ask

| Question | What FilingTrace does |
|---|---|
| “Compare Q1 and Q2 revenue, EBITDA and PAT.” | Matches the metric, period, unit and accounting basis. Shows the arithmetic for derived values. |
| “Why did margins fall?” | Searches the relevant filings for management’s explanation and links the supporting passages. |
| “What’s new across these documents?” | Combines updates on orders, products, capacity and management. Flags conflicting disclosures. |
| “Did management keep its promises?” | Compares a commitment, deadline and conditions with later disclosures. A missing update leaves the outcome unresolved. |

The summary agent handles earnings calls, results, investor presentations, annual reports, credit rating reports and order notices. A rating report focuses on liquidity and rating triggers. An order notice focuses on confirmed value, delivery terms and optional quantities.

## How it works

```mermaid
flowchart TD
    PDF["Company PDFs"] --> K{"Is the results table a scan?"}
    K -->|No| X["Read text and tables"]
    K -->|Yes| O["Read the picture.<br/>Every number needs two readings"]
    O --> C["Code checks totals, periods,<br/>basis and unit against the page"]
    C -->|Agrees| F[("Checked figures")]
    C -->|Does not agree| U["Shown as ?"]
    X --> F
    X --> I[("Search index:<br/>BM25 + embeddings")]

    Q["Question + chat context"] --> R{"Router"}
    R -->|A figure| N["Number engine<br/>code only, no model call"]
    R -->|Why, how, what was said| G["LangGraph agent:<br/>search, write, look again"]
    R -->|Summary| D["Summary agent"]
    F --> N
    I --> G
    N -->|Not in the tables| G
    G --> V["Checker: is each claim<br/>proven by its cited page?"]
    V -->|Yes| A["Answer with page links"]
    V -->|No, repair once| G
    V -->|Still no| P["Says what it could not find"]
    N --> A
    D --> A
```

**Retrieval.** Clear questions can skip the model planner. For ambiguous follow-ups, the planner uses chat context to identify what to search for. Reciprocal Rank Fusion combines BM25 keyword matches and embedding-based search results.

**Verification.** The research agent checks individual citations and the combined evidence for each claim. It can search again once for missing evidence and repair failed claims once before rechecking them. Unsupported claims are withheld.

**State and cost.** SQLite stores local chat history. The app scopes evidence to the active chat, reuses saved work and tracks provider calls against a user-approved allowance.

## Evaluation

**51 of 70 questions right (73%, 95% range 61 to 82%)** on seven companies that were never used to build the app.

The questions, answers and rules were committed before the run (`locked-questions-final`), the app was frozen (`locked-test-v1`), and it was run once. This stays the published score, also after later repairs.

| Measured on its own | Locked run, 29 December 2026 |
|---|---|
| Answers | 51 right, 5 partly right, 12 silent, 2 wrong |
| Retrieval | Right page found for 38 of 43 questions |
| Single figures | 13 of 24 right, 10 not answered, 1 wrong |
| Faithfulness | 78 of 78 sentences supported, says an AI judge that caught 27 of 27 planted mistakes |
| Refusals | 6 of 8 |
| Speed | p50 14 s, p95 84 s |
| Cost | $0.0095 a question, $0.86 to read 25 PDFs once |

On the companies used during development it was 112 of 113 (111 when read by hand). The gap between the two is why the locked test exists.

### What the test found

| Problem | Repair |
|---|---|
| A right answer hid wrong data. Five of six profits in a scanned row were wrong, and simple totals had "proven" them | A scanned number needs two readings that agree, and its period, basis and unit must match the page |
| Two scanned filings were not readable (8 questions) | The table is now found in the picture |
| A 195-page results filing was taken for an annual report and read again for every question | It is recognised and read once |
| "Consolidated" was dropped, the number stayed | Without proof of that word, the number is withheld |

Asked again after the repairs, 19 of those 22 known questions are right (3 before), and all 78 figures behind the answers match the PDFs. **That shows the repairs work. It is not an accuracy score.**

Method, answer keys and every verdict: [evaluation/README.md](evaluation/README.md).

**Separate financial statement check.** An earlier table filter skipped 15 rows in the Subros FY26 annual report, including entries with wrapped labels and dashes. After correction, all 121 consolidated statement rows matched PDF pages 158, 159 and 161 across both years (242 cells). This check covers the tables in one report. The narrative summary was outside its scope.

## Code guide

| Start here | Responsibility |
|---|---|
| `Application/main.py`, `Application/screen.py` | Startup and Streamlit chat |
| `Application/router.py` | Route a request to the appropriate engine |
| `Application/reading/`, `Application/figures/` | PDF processing, metric lookup and calculations |
| `Application/research/research_graph.py` | Retrieval, drafting, evidence recovery and repair |
| `Application/summaries/`, `Application/shared/checks.py` | Document summaries and evidence checks |
| `Application/start/`, `app/` | FastAPI integration, sessions, uploads and search |
| `evaluation/` | Locked test, answer keys, judge, scorecard and fault tests |
| `Application/exam.py` | Quick regression questions |

The data layer uses SQLite, PyMuPDF and NumPy. The research workflow uses LangGraph, BM25, embeddings and the OpenAI API.

## Run it

1. Use Python 3.11 or newer in a virtual environment. From the project root, run `python -m pip install -r requirements.txt`.
2. Copy `.env.example` to `.env` and set `OPENAI_API_KEY`.
3. Run `python Application/main.py --check` for a free rehearsal. It builds the whole app in a temporary folder, uploads a small PDF and makes no paid calls.
4. Run `python Application/main.py`. Set the provider-call allowance in the terminal, then open the displayed Streamlit address and upload a company PDF.

Keep API keys, private PDFs, chat databases and local caches out of Git. Run `python git_check.py` after `git add`: it stops if a staged file looks like a key, a PDF or a database.

## Limits

- Scanned pages are read only in quarterly results. If a scan has no readable text behind it, two readings by the same model could share a mistake. The answer then carries a warning.
- PDFs over 500 pages are refused.
- Questions that compare a figure with its earlier value can miss the earlier one.
- The locked questions were written by an AI assistant that also helped to build the app.
- For long annual reports, the model reads selected pages. The summary reports which pages it used.
- The application is designed for one user on one computer. Paid workflows can send document content to the model provider.

Built by **Krushang Patel** for financial research. This project does not provide investment advice.
