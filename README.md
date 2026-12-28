# FilingTrace

**Agentic RAG for Indian equity research** · Python · LangGraph · FastAPI · Streamlit

Upload a company’s filings, compare quarters and open the PDF page behind an answer. FilingTrace uses Python for financial calculations and a retrieval agent for questions about what management said and why.

**Project status** — A single-user application that runs locally and uses the OpenAI API for model calls. The public checkout still needs additional setup files to run. The [worked example](#a-comparison-that-looks-right) and [evaluation](#evaluation) can be reviewed without an API key.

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
    Q["Question and chat context"] --> S["Select allowed company PDFs"]
    S --> R{"What does the user need?"}
    R -->|Figures| N["Match verified financial rows"]
    R -->|Explanation| G["LangGraph hybrid search"]
    R -->|Report| D["Document or company summary"]
    N -->|Comparable inputs| M["Calculate and show the formula"]
    N -->|Missing evidence| G
    G --> V["Check claims against source passages"]
    D --> V
    V -->|Supported| A["Answer with page links"]
    M --> A
    V -->|Unresolved| P["Partial answer or explicit gap"]
```

**Retrieval.** Clear questions can skip the model planner. For ambiguous follow-ups, the planner uses chat context to identify what to search for. Reciprocal Rank Fusion combines BM25 keyword matches and embedding-based search results.

**Verification.** The research agent checks individual citations and the combined evidence for each claim. It can search again once for missing evidence and repair failed claims once before rechecking them. Unsupported claims are withheld.

**State and cost.** SQLite stores local chat history. The app scopes evidence to the active chat, reuses saved work and tracks provider calls against a user-approved allowance.

## Evaluation

On 27 December 2026, a 28-question run using `gpt-6.1-terra` produced **27 automated passes and one case for human review**. The questions focused on Tata Power, with additional financial lookups for Zen and Shadowfax.

| Route | Questions | Automated passes | Zero-call questions | Provider calls |
|---|---:|---:|---:|---:|
| Financial numbers | 11 | 11 | 11 | 0 |
| LangGraph research | 16 | 16 | 0 | 65 |
| Management commitments | 1 | 0 | 1 | 0 |
| **Total** | **28** | **27** | **12** | **65** |

**Estimated cost for this run was $0.23.** The run used previously prepared documents. A fresh upload and indexing can change the cost.

The checks look for expected figures or phrases, prohibited substitutions, relevant page references and appropriate abstention. One passing answer reported that the requested order book could not be found. The commitments case went to human review because the scorer leaves that judgment to a person.

These questions were also used while building the app, so this is a regression suite and not an independent benchmark. It does not establish a general accuracy rate. A matching phrase and page can still miss a mistake in the explanation. A larger evaluation on companies the app has never seen is the next step.

<details>
<summary>Inspect all 28 questions, timings and costs</summary>

The table uses the per-question values recorded by the application. Questions 16 and 25 follow questions 15 and 17 respectively. Costs are estimates in USD.

| # | Question | Route | Verdict | Calls | Seconds | USD |
|---:|---|---|---|---:|---:|---:|
| 1 | What was the profit after tax in Q2 FY27 and how much did it grow? | Numbers | Pass | 0 | 0.5 | 0.0000 |
| 2 | What was the revenue in Q2 FY27 compared with the same quarter last year? | Numbers | Pass | 0 | 0.5 | 0.0000 |
| 3 | Why did profit change this quarter? | Research | Pass | 3 | 12.8 | 0.0067 |
| 4 | Why were the renewable capacity addition targets missed, and what is expected for the year? | Research | Pass | 3 | 8.7 | 0.0109 |
| 5 | How much will the Shirwata pumped storage project cost and how will it be funded? | Research | Pass | 3 | 7.8 | 0.0069 |
| 6 | When will the Bhivpuri and Shirwata projects start operating? | Research | Pass | 3 | 6.5 | 0.0047 |
| 7 | What is the status of the Mundra power agreement with the states? | Research | Pass | 3 | 15.4 | 0.0127 |
| 8 | What did management say about coal joint venture profit for the next two quarters? | Research | Pass | 5 | 13.9 | 0.0089 |
| 9 | How much of the generation EBITDA increase came from DSM? | Research | Pass | 6 | 17.6 | 0.0165 |
| 10 | What was the order book at the end of the quarter? | Research | Pass | 3 | 8.8 | 0.0160 |
| 11 | How much EBITDA did the renewable business make in H1 FY27? | Research | Pass | 3 | 7.0 | 0.0066 |
| 12 | What were the revenue, EBITDA and profit after tax in H1 FY27? | Numbers | Pass | 0 | 0.5 | 0.0000 |
| 13 | What was the EBITDA margin in H1 FY27? | Numbers | Pass | 0 | 0.6 | 0.0000 |
| 14 | Compare Q1 and Q2 revenue | Numbers | Pass | 0 | 0.5 | 0.0000 |
| 15 | How did profit after tax change from Q1 to Q2? | Numbers | Pass | 0 | 0.5 | 0.0000 |
| 16 | What about EBITDA? | Numbers | Pass | 0 | 0.5 | 0.0000 |
| 17 | How did renewable curtailment change from Q1 to Q2? | Research | Pass | 3 | 11.6 | 0.0158 |
| 18 | Tell me about the Singapore case | Research | Pass | 3 | 11.5 | 0.0155 |
| 19 | Summarise what management said about the rooftop business | Research | Pass | 3 | 13.6 | 0.0128 |
| 20 | What are the top 3 risks management talked about? | Research | Pass | 6 | 19.2 | 0.0226 |
| 21 | Compare Q1 and Q2 margins | Numbers | Pass | 0 | 0.6 | 0.0000 |
| 22 | Compare Q1 FY27 and Q2 FY27 consolidated sales and operational EBITDA in a table. | Numbers | Pass | 0 | 0.2 | 0.0000 |
| 23 | What was the Q2 FY27 adjusted EBITDA and its margin? | Numbers | Pass | 0 | 0.3 | 0.0000 |
| 24 | What was the renewable curtailment in Q1 FY27? | Research | Pass | 3 | 9.7 | 0.0099 |
| 25 | Why did it rise? | Research | Pass | 10 | 37.3 | 0.0495 |
| 26 | Q2 me profit kitna badha? | Numbers | Pass | 0 | 0.6 | 0.0000 |
| 27 | mundra ka kya status hai? | Research | Pass | 5 | 18.7 | 0.0133 |
| 28 | Did management keep its promises? | Commitments | Review | 0 | 2.0 | 0.0000 |

</details>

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
| `Application/exam.py` | Evaluation questions and expected answers |

The data layer uses SQLite, PyMuPDF and NumPy. The research workflow uses LangGraph, BM25, embeddings and the OpenAI API.

## Running the configured workspace

These commands assume the local setup files are already present. A fresh clone alone cannot start the application yet.

1. Use Python 3.11 or newer in a virtual environment. From the project root, run `python -m pip install -r requirements.txt`.
2. If you have no local configuration yet, copy `.env.example` to `.env`. Set `OPENAI_API_KEY` locally for live requests.
3. Run `python Application/main.py --check` to rehearse on a copy of the local data with paid calls disabled.
4. Run `python Application/main.py`. Set the provider-call allowance in the terminal, then open the displayed Streamlit address and upload a company PDF.

Keep API keys, private PDFs, chat databases and local caches out of Git. Run `python git_check.py` after `git add`: it stops if a staged file looks like a key, a PDF or a database.

## Limits

- Scanned-page processing is limited to quarterly results. Check unreadable pages in the original PDF.
- For long annual reports, the model reads selected pages. The summary reports which pages it used.
- The application is designed for one user on one computer. Paid workflows can send document content to the model provider.

Built by **Krushang Patel** for financial research. This project does not provide investment advice.
