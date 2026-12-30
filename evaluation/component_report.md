# FilingTrace: which part works how well?

Whole-app and component scores: 70 questions on companies the app had never seen, app `5aa4c7e6`, run once. Search ranking scores: 82 questions on 6 development PDFs, because the locked run did not save the rank.

## Every component

| Component | Question it answers | Score | 95% range |
|---|---|---|---|
| Whole app | Is the answer right? | **51/70 = 73%** | 61% to 82% |
| Whole app | Questions that ask for one figure: is it right in every way? | **13/24 = 54%** | 35% to 72% |
| 1 Reading the PDF | Questions not lost because the PDF was misread | **58/70 = 83%** | 72% to 90% |
| 2 Router | Did the question go to an expected engine? | **58/70 = 83%** | 72% to 90% |
| 3 Search | Is a right page among the pieces? (hit rate) | **38/43 = 88%** | 76% to 95% |
| 3 Search | Are all needed facts there? (recall, whole answer) | **34/41 = 83%** | 69% to 91% |
| 4 Number engine | Is a figure from the tables right? | **11/12 = 92%** | 65% to 99% |
| 5 Writing | Is each sentence proven by its page? (faithfulness) | **78/78 = 100%** | 95% to 100% |
| 5 Writing | Is a right page cited? | **43/52 = 83%** | 70% to 91% |
| 6 Checker | Questions not lost because it threw out something right | **68/70 = 97%** | 90% to 99% |
| 7 Refusing | Nothing in the PDF: does it say so? | **6/8 = 75%** | 41% to 93% |
| 7 Refusing | The PDF has it: does the app give an answer? | **51/62 = 82%** | 71% to 90% |

- **Whole app** (51/70): the published score.
- **Whole app** (13/24): value, name, unit, period and basis. All 11 misses began in PDF reading and were right when asked again after the repairs. Most of the others were not asked again.
- **1 Reading the PDF** (58/70): two photographed results PDFs and one 195-page filing.
- **2 Router** (58/70): all 12 others are on the PDFs that were misread: there was no table to send them to.
- **4 Number engine** (11/12): only questions that reached this engine, so it says nothing about figures lost earlier. The other one: 14.5% calculated, 14.4% printed.
- **5 Writing** (78/78): by an AI judge that caught 27 of 27 planted mistakes. It covers only written answers that were given.
- **5 Writing** (43/52): a figure on a second page counts as wrong here, so this is strict.
- **Hallucination:** 0 of 78 judged sentences were not proven by their page.
- Wrong answers given to the user: 2 of 70.

## Which part caused the errors?

19 of 70 questions were not fully right. The part that broke first:

| Part | Questions | Share of all errors |
|---|---|---|
| Reading the PDF | 12 | 63% |
| Search | 2 | 11% |
| Writing | 2 | 11% |
| Checker | 2 | 11% |
| Number engine | 1 | 5% |

## Search, ranked

| Search | Recall@5 | Recall@10 | Recall@20 | Precision@5 | MRR@10 | nDCG@10 |
|---|---|---|---|---|---|---|
| Words only (BM25) | 73.8% | 76.8% | 87.8% | 17.8% | 0.53 | 0.57 |
| Meaning only (embeddings) | 66.5% | 84.2% | 93.9% | 17.6% | 0.53 | 0.59 |
| Both together (the app) | 80.5% | 87.8% | 93.9% | 20.5% | 0.60 | 0.64 |

- Precision@5 cannot pass 26.8% here: most questions have only one right piece, so four of five must be wrong.
- Short PDFs: Recall@5 85.5%. The long annual report: 65.0% (20 questions, one PDF, so a rough figure).
- What the agent really reads: recall 86.6% with 8.0 pieces.

## Speed and cost

| Way | Questions | p50 | p95 | Cost each |
|---|---|---|---|---|
| all | 70 | 14.0 s | 84.0 s | $0.0095 |
| research | 50 | 18.8 s | 85.4 s | $0.0132 |
| numbers | 12 | 0.6 s | 2.5 s | $0.0000 |

## After the repairs

The failed questions and 3 related ones asked again on app `7217d671`: 19 of 22 right. These are known questions: it shows that the repairs work, it is not a new score.

## Not measured yet

- Rank scores (MRR, nDCG) on unseen companies.
- How complete the summaries are.
- Whether users are satisfied: the app now has a thumb under each answer, and the dashboard counts them.
