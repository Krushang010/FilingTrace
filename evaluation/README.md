# Evaluation

How do we know that FilingTrace works? This folder measures it. `Application/exam.py` stays the quick regression test; nothing here changes the app.

## Rules

1. **Two sets, split by company.** We look at the tuning set and fix things. The locked set is run once, at the end. `documents.json` holds both lists, and the code refuses a locked PDF.
2. **The PDF decides, not the app.** Every answer is stored with its page and the exact words that prove it.
3. **Measure first, then fix.** Each fix is shown as before and after on the same questions.
4. **Bad numbers are published too**, with the number of questions and a 95% range.

| Set | Companies |
|---|---|
| Tuning | Subros, Tata Power, Indian Metals & Ferro Alloys, Tempsens, HDFC Bank |
| Locked | Sun Pharma, IOL Chemicals, VRL Logistics, Sambhv Steel, Senores Pharma |

## What is measured

| Part | Scores | State |
|---|---|---|
| Search | Recall, precision, MRR, nDCG, complete evidence | `search_test.py` |
| Numbers | Value, unit, period, basis and metric, each on its own | next |
| Answers | Correctness, faithfulness, citation accuracy | next |
| Refusals | Precision and recall | next |
| Router | Accuracy, confusion matrix | next |
| Summaries | Important facts covered, wrong numbers, unsupported claims | next |
| Memory | Follow-up questions, answers over several PDFs | next |
| Reliability | Chats stay apart, saved work is reused, failures are honest | next |
| Speed and cost | p50 and p95 time, tokens in and out, cost per question | next |

An AI judge scores faithfulness. A person checks a sample of its verdicts, and the agreement is reported.

## Search test

48 questions on 4 PDFs. Put the PDFs into `data/evaluation/pdfs` (any file name), then run `python evaluation/search_test.py`.

- **Recall@5:** of the facts that the answer needs, how many are in the first five pieces.
- **Precision@5** cannot reach 100% here: most questions have one or two right pieces, not five.
- A fact that is also written elsewhere in the PDF may be missing from the labels, so the scores are a little too strict.
- One PDF at a time. Choosing the right PDF, and long annual reports, are separate tests.
