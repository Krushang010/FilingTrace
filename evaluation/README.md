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
| Numbers | Value, unit, period and basis, each on its own | `answer_test.py` |
| Answers | Correctness, citation accuracy (faithfulness: next) | `answer_test.py` |
| Refusals | Precision and recall | `answer_test.py` |
| Router | Accuracy, and each question that went another way | `answer_test.py` |
| Summaries | Important facts covered, wrong numbers, unsupported claims | next |
| Memory | Follow-up questions, answers over several PDFs | `answer_test.py`, 10 questions |
| Reliability | Chats stay apart, saved work is reused, failures are honest | next |
| Speed and cost | p50 and p95 time, tokens in and out, cost per question | `answer_test.py` |

An AI judge scores faithfulness. A person checks a sample of its verdicts, and the agreement is reported.

## Search test

82 questions on 6 PDFs: calls, a rating report, a presentation, and a 144-page annual report. Short and long PDFs are reported apart. Put the PDFs into `data/evaluation/pdfs` (any file name), then run `python evaluation/search_test.py`.

- **Recall@5:** of the facts that the answer needs, how many are in the first five pieces.
- **Precision@5** cannot reach 100% here: most questions have one or two right pieces, not five.
- A fact that is also written elsewhere in the PDF may be missing from the labels, so the scores are a little too strict.
- One PDF at a time. Choosing the right PDF, and long annual reports, are separate tests.

## Answer test

60 questions on 9 PDFs, asked through the app itself. `python evaluation/answer_test.py` is a paid run: the PDFs are summarised once, then the questions are asked. It stops itself above $2.

| Mark | Meaning |
|---|---|
| RIGHT | Everything that was needed, with the right unit, period and basis |
| PART | Something is right, something is missing or not said |
| SILENT | No answer, although the PDF has it |
| WRONG | Another number, or an answer where the PDF has none |

Two questions are traps made by the companies themselves: an annual report with swapped headings, and a transcript that says 19.5 billion instead of 195.
