# FilingTrace: decision log

Rule: Claude explains, Krushang decides, then it is built. No silent replacement, deletion or change of the architecture.
Every change gets a line here before it is built. Status: **Approved**, **Waiting**, **Refused**, or **Not confirmed** (built earlier, no clear yes on record).

## Log

| Date | Decision | Status | Proof |
|---|---|---|---|
| 31 Dec 2026 | Qdrant is accepted after a live question: all five search steps used it. **The search is frozen**: no change without a new decision | Approved | record of the question, section 2 |
| 31 Dec 2026 | A PDF is read as an earnings call only if it is one. A rating report that was saved as a call, or without a kind, gets its real kind in old chats too, also on the screen. The saved chat is not changed | Approved, built | `evaluation/kind_test.py` |
| 31 Dec 2026 | Known limit, not repaired: a list that is cut between two pieces of 1,800 characters can lose its end (Subros annual report p. 80, the sensitivity analysis). The answer still says "answered" | Recorded | |
| 31 Dec 2026 | Final test on four unseen companies, 70 questions | Design, rules and $3.00 for everything approved **for building and free tries**. **The first runner was refused**: its examiner accepted wrong answers. Corrected, waits for review. The companies are pending, and the paid run needs its own yes | `evaluation/FINAL_TEST_PLAN.md`, `evaluation/final_rules_test.py` |
| 31 Dec 2026 | Final test: code takes only a first look, ChatGPT reads all 70 responses without seeing it, Krushang decides where they disagree. Name: AI-assisted evaluation with human adjudication | Approved, built | same |
| 31 Dec 2026 | Code never changes a checked figure or its unit. An unclear percent gets a note | Approved, built | `evaluation/safety_test.py` |
| 31 Dec 2026 | A missing company name matches nobody. "India" and "Private" are part of the name. PDFs left out for this reason are named under the answer | Approved, built | same |
| 31 Dec 2026 | After the check, code may only touch dates. The rest must stay word for word: figures, signs, currency, units, names. A number after a month counts as a year only when it reads like one | Approved, built | same, cases from ChatGPT's second review |
| 31 Dec 2026 | Summaries and the promise check use the same company rule as the search. The app's own record of the company decides, not the model's spelling | Approved, built | same, and a run through the whole app with a stand-in model |
| 31 Dec 2026 | EBITDA is never shown as profit, total income never as revenue. Profit after tax and before tax keep their names, also in old saved summaries | Approved, built | same |
| 31 Dec 2026 | A number that the cited page prints is never taken out as a "year". If it may be a year, the reader gets a note | Approved, built | same, cases from ChatGPT's third review |
| 31 Dec 2026 | Old saved summaries: revenue and profit get their name only from a saved figure of the same quarter and basis with exactly that growth. Otherwise the figure is left out and the screen says so | Approved, built | same |
| 31 Dec 2026 | Last year's figure given in two ways = no growth, whatever the order, and the reader sees both. The results PDF or annual report may settle it. Figures that differ only by rounding (46.7 and 46.72) are one figure, and the longer one counts. One function, `one_figure`, decides this for summaries, tables and the number engine | Approved, built | `evaluation/safety_test.py` |
| 31 Dec 2026 | A number that the page prints in another form (2,025.00) is kept too | Approved, built | same |
| 31 Dec 2026 | Unknown basis (consolidated or standalone) = "Not assessed" | Approved, built | same |
| 31 Dec 2026 | Management: counts only, no grade | Approved, built | same |
| 31 Dec 2026 | Result words Strong / Mixed / Weak | Words approved. **Rules deferred by Krushang**, so no grade is shown | section 1 |
| 31 Dec 2026 | Bring Qdrant back, and the test for about 1 cent | Approved, built, **test passed on his PC on 31 December**. Accepted by Krushang with the commit that holds this line | `evaluation/qdrant_test.py`, section 2 |
| 31 Dec 2026 | Milvus test | Deferred until after deployment and resume | |
| 30 Dec 2026 | Online: Streamlit test, then S3, then AWS only if needed | Approved. Deploying waits | |
| 30 Dec 2026 | Tailscale | Refused | |
| Dec 2026 | Search agent stopped using Qdrant | **Made by Claude without asking.** Reversed on 31 December | section 2 |
| Dec 2026 | Scanned tables read as pictures, number engine, code router, new LangGraph agent, heading search, summaries for more documents | Not confirmed | locked and repair runs; summaries have no old against new test |

## 1. Deferred: rules for the result rating

**The old limits** (revenue 10%, profit 15%, margin -0.5 points, profit fall 5%) were Claude's own choice. No study or data stands behind them.

**Proposal: compare the company only with its own last year.** No fixed growth target, so no industry is judged by the target of another.

| Measure, this quarter against the same quarter last year | Improved | About the same | Worse |
|---|---|---|---|
| Revenue | above +2% | -2% to +2% | below -2% |
| Profit after tax | above +2% | -2% to +2% | below -2% |
| EBITDA margin | above +0.25 points | -0.25 to +0.25 | below -0.25 points |

| Rating | Rule |
|---|---|
| Strong | all three improved |
| Weak | profit is worse, and revenue or margin is worse too |
| Mixed | everything else |
| Not assessed | one of the three is missing, the basis is unknown, there was a loss last year, or it is a bank or insurer |

- The 2% and 0.25 points only separate a real move from a rounding move. They are a judgement too.
- **One-off income or cost:** profit before the one-off item is used when the PDF prints it. If it does not, the result cannot be Strong and the item is named.
- **Banks and insurers:** EBITDA has no meaning there. They need their own rules (net interest income, bad loans), later.
- To discuss later (ChatGPT): operating cash flow, guidance against the actual result, measures for each sector.
- Weak point: +3% and +60% growth both count as improved. So the figures always stand next to the word.
- Example, Subros Q2 FY27: revenue +36.3%, profit +9.6%, margin -2.4 points = **Mixed**, once the margin is proven on the same consolidated basis. Until then Not assessed.

## 2. Built and tested: Qdrant, local mode

**What changes**

    Question -> embedding (saved ones are reused)
             -> Qdrant: order by meaning      -> joined with RRF -> agent
             -> BM25:   order by words        /

Only the "order by meaning" step moves from NumPy to Qdrant. Embeddings, BM25, RRF, chats and figures stay.
The existing class `app/storage/session_vector_store_v2.py` is used. One index for each PDF in each chat, as before.

| Place | Qdrant |
|---|---|
| At home | a folder next to the chat, free |
| Online | Qdrant Cloud, decided in the online phase |

**How it is built** (`Application/research/vector_search.py`)
- `QdrantIndex` opens the index of one PDF, adds only what is missing, asks Qdrant for the 20 nearest pieces, and is closed after each question.
- `HybridSearch` joins this order with BM25 by the same RRF as before. It holds no vectors, so NumPy cannot answer in its place.
- The record of each question and the dashboard name the engine: `qdrant` or `numpy`.

**Good to know:** in its folder mode Qdrant also compares every vector, like NumPy. It is a little slower. There is no HNSW index in this mode: that comes with a Qdrant server or Qdrant Cloud. The folder can be open in one program at a time.

**Recovery**
1. Vectors are also kept in the saved embeddings of each chat. Qdrant is filled again from there without paying.
2. If Qdrant cannot be used, NumPy answers. The record says so, and so does a note under the answer. It does not switch silently.
3. Way back: `VECTOR_SEARCH=numpy` in `.env` and a new start, or the Git commit before the change.

**Result on his PC, 31 December 2026, real embeddings, 82 questions, 6 PDFs**

| | Recall@5 | Recall@10 | Precision@5 | MRR@10 | nDCG@10 | Whole search, middle | Memory, longest PDF |
|---|---|---|---|---|---|---|---|
| NumPy + BM25 + RRF | 80.5% | 87.8% | 20.5% | 0.595 | 0.645 | 2.43 ms | 10 MB |
| Qdrant + BM25 + RRF | 80.5% | 87.8% | 20.5% | 0.595 | 0.645 | 4.14 ms | 15 MB |

All 82 orders and all pieces the agent reads are the same. Restart, delete, isolation and the proof that Qdrant answers passed. Three embedding calls, under $0.00001.
Opening an index took 0.15 to 4.75 s. This includes filling it for the first time. The time of a later opening on his PC was not measured alone.

**Tests before it is accepted**

| Test | Passes when | Cost |
|---|---|---|
| 82 search questions, real documents, Qdrant against NumPy | exactly the 82 known questions; NumPy as on 28 December (80.5%, 87.8%, 20.5%, 0.595, 0.645); Qdrant not below it in any of the five; every difference is a proven tie. **If the agent would read other pieces, a person decides**, also after a tie | at most 1 cent: missing embeddings are counted before the first call, and no call is sent that could pass it |
| Rules of the older search | wrong page limits, vectors and k are refused as before (`evaluation/qdrant_rules_test.py`) | 0 |
| Real use | the record of each question names Qdrant as the engine | 0 |
| Restart | same results, 0 new embeddings | 0 |
| New PDF added | only its pieces are added | 0 |
| Chat deleted (one PDF alone cannot be deleted in the app) | its vectors are gone | 0 |
| Company and chat kept apart | no piece of another company, PDF or chat | 0 |
| Speed and memory | measured on the long annual report, before and after | 0 |
| All free regression tests | no answer changes without a reason | 0 |

## 3. Old files removed from `app/`

48 files: 39 older versions and 7 copies on 28 December (`clean_app.py`), and 2 more in the next clean-up.
The 41 originals are all in the code ZIP of 24 December. The 7 copies live on in `Application/`. Chats, PDFs and vectors were not touched by it.

| Qdrant file | Purpose | Needed now? |
|---|---|---|
| `storage/session_vector_store.py` | first version of the Qdrant index for a chat | no, version 2 is still in the app |
| `session_vector_backend_v2.py` | joined that index with the old search | no, a later version (`session_vector_backend_recovery.py`) is still in the app |
| `storage/qdrant_store.py` | read-only Qdrant copy of the notebook data | no |
| `storage/qdrant_index.py`, `storage/index_journal.py` | test area for new documents, and its journal | no |

The other 36 originals, all older versions or parts that nothing used any more:

- **Screens (15):** `frontend_v2.py` to `frontend_v11.py`, `frontend_recovery.py`, `frontend_reports.py`, `frontend_reports_v2.py`, `frontend_reports_source_v3.py`, `frontend_research_quality_v1.py`
- **Backends (11):** `document_backend.py`, `document_context_backend.py`, `calculation_backend_v2.py`, `financial_summary_backend.py`, `financial_synthesis_backend.py`, `persistent_backend.py`, `persistent_backend_v2.py`, `persistent_backend_v3.py`, `readable_backend.py`, `research_report_backend.py`, `local_release.py`
- **Reports and monitoring (5):** `report_presentation.py`, `report_presentation_v2.py`, `monitoring.py`, `monitoring_recovery.py`, `monitoring_v2.py`
- **Others (5):** `financial/document_calculation.py`, `storage/activation_ledger.py`, `storage/review_contract.py`, `retrieval/multi_company.py`, `context/scoped_context.py`

To get one back: the code ZIP of 24 December, the old lab folder, or the history of the old repository (today's repository was started after the clean-up).
