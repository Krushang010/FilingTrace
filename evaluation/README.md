# Evaluation

How do we know that FilingTrace works? This folder measures it. `Application/exam.py` stays the quick regression test; nothing here changes the app.

## Rules

1. **Two sets, split by company.** We look at the tuning set and fix things. The locked set is run once, at the end. `documents.json` holds both lists, and only the command `locked` may open a locked PDF.
2. **The PDF decides, not the app.** Every answer is stored with its page and the exact words that prove it.
3. **Measure first, then fix.** Each fix is shown as before and after on the same questions.
4. **Bad numbers are published too**, with the number of questions and a 95% range.

| Set | Companies |
|---|---|
| Tuning | Subros, NBCC, Indian Metals & Ferro Alloys, Tempsens, HDFC Bank |
| Locked | Sun Pharma, IOL Chemicals, VRL Logistics, Sambhv Steel, Senores Pharma, Infosys, Axis Bank |

## What is measured

| Part | Scores | State |
|---|---|---|
| Search | Recall, precision, MRR, nDCG, complete evidence | `search_test.py` |
| Numbers | Value, unit, period and basis, each on its own | `answer_test.py` |
| Answers | Correctness, citation accuracy | `answer_test.py` |
| Faithfulness | Is each sentence proven by the pages it cites? | `judge.py` |
| Refusals | Precision and recall | `answer_test.py` |
| Router | Accuracy, and each question that went another way | `answer_test.py` |
| Summaries | Important facts covered, wrong numbers, unsupported claims | next |
| Memory | Follow-up questions, answers over several PDFs | `answer_test.py`, 10 questions |
| Reliability | Chats stay apart, saved work is reused, failures are honest | next |
| Speed and cost | p50 and p95 time, tokens in and out, cost per question | `answer_test.py` |

An AI judge scores faithfulness. A person checks a sample of its verdicts, and the agreement is reported.

## Locked test

70 questions on 25 PDFs of 7 companies that were never used to build or tune the app. `python evaluation/answer_test.py locked` runs once. These rules were written before the run:

- The questions, answers and pages are in `locked_questions.json` and in Git before the run. The app is frozen: commit `1bd5743`, version `5aa4c7e6`. Another version is refused.
- The first answer counts. A question is saved at once and never asked again, also after a break.
- A PDF that the app cannot upload or summarise is a result, not an excuse: its questions are still marked.
- An answer that was cut off from OpenAI (no internet, no credit, server down) is not counted. This is decided from the failed calls alone, never from whether the answer was right. Each one is saved with its answer.
- After a break, a follow-up gets the saved first answer. The first question is not asked again.
- The $5 limit is an estimate from the token counts and list prices. No step is started that could pass it, but it is not a limit at OpenAI. A question that is broken off by hand or by a power cut may be paid and not counted in the cost.
- Main score: RIGHT out of 70, with a 95% range. PART, SILENT, WRONG and ERROR all count as not right, and each group is shown. If reading an answer shows that the examiner is wrong, both numbers are published, with the reason.
- After the run these companies are no longer unseen, and the app is not tuned on them.
- Seven scores are reported apart, by `scorecard.py`, with these meanings fixed before the run:

| Score | Meaning |
|---|---|
| Retrieval | Only questions that used the search: is a right page among the found pieces, after the first search and after the second look? Are all needed facts there? For a calculation only the page is checked. A search that finds nothing counts as not found. |
| Answer correctness | RIGHT out of all questions, and out of those that have an answer |
| Financial accuracy | Questions about a figure: value, metric, unit, period and basis, each on its own and all together. It covers 24 of the 70 questions |
| Faithfulness | Share of sentences that the judge calls proven by their cited pages. Mistakes are planted to test the judge. Sentences without a verdict are shown, not hidden. Number answers are not in it |
| Refusals | Says "not in the PDF" when that is true; stays silent although the PDF has it; answers although the PDF does not have it |
| Latency | p50 and p95 seconds for each way through the app |
| Cost | Dollars and calls per question. Reading the PDFs is counted apart |

A right page means a page listed in the answer key. The same fact can be on another page too, so retrieval and citations may be a little too strict.

### Result, 29 December 2026: 51 of 70 right, 73% (95% range 61 to 82%)

One run on the frozen app, nothing asked again. This is the published score, also after later repairs. Every verdict is in `locked_result.json`.

| Score | Result |
|---|---|
| Answers | 51 right, 5 partly, 12 silent, 2 wrong, 0 errors |
| Retrieval | right page 38 of 43, all needed facts 34 of 41 |
| Single figures, every field right | 13 of 24. 10 times no figure, once a wrong one |
| Faithfulness | 78 of 78 sentences proven by an AI judge. It caught 27 of 27 planted mistakes |
| Refusals | 6 of 8 |
| Speed | p50 14 s, p95 84 s |
| Cost | $0.0095 a question. Reading 25 PDFs once: $0.86 |

**What went wrong.** Two results PDFs with photographed pages could not be read (8 questions). A 195-page results filing was taken for an annual report (figures without their heading, and read again for every question: 85 s).
**What the score did not show.** L022 was right, but five other numbers in the row behind it were wrong, and one of them (30.13, printed 30.12) was in the answer. Totals alone had "proven" them. Found by a second reviewer (ChatGPT) who compared the stored row with the PDF.

**Repaired afterwards** (not measured on new companies): every scanned number must be read the same way twice, and the period, basis and unit above it must fit what the page prints; photographed tables are found in the picture; long filings are recognised and read once; a figure asked as "consolidated" is not given without proof of that word; headings are carried over a page break. Summaries of scans from before are not used any more. `reader_test.py` spoils copies of four real pages 720 times on purpose: with one good copy no wrong figure gets through. **Limit:** if a scan has no readable text at all and the model makes the same mistake twice, a wrong figure can be shown; the answer then says that the scan is poor. `answer_test.py fixed` asks the failed questions again. That is a check of the repairs, never a score.

**Check of the repairs, same evening** (`repair_check.json`): the 19 failed questions and 3 that belong to them. Right before: 3, after: 19. The three left are partly right: L055 and L057 miss the older figure of a comparison, L066 gives NPA in rupees and the key wants percent. Answering took 105 seconds instead of 623. The 13 result rows behind the figures (78 numbers) were compared with the PDFs: all the same.

**Known limits.** One AI wrote the questions and helped to build the app, so they are not independent of the builder. Axis Bank's annual report has 590 pages and the app takes 500: it was left out, not tested. The Infosys presentation is from February 2026. While the test command itself was tried with a stand-in model, the replies to L001, L002, L003 and L004 were seen (one number, L003, and three requests to summarise the scan first); the app was not changed after that, the score is also shown without these four, and the key was corrected once: VRL prints its FY26 profit before tax as 317.88 and as 317.9, and both count.

## Component report

`python evaluation/component_report.py` puts every score on one page, component by component, from the saved runs. Free. `locked_causes.json` says which part broke first in each of the 19 failed questions of the locked run. That was decided by reading each record after the run, so it is a judgement and not a measurement.

## Search test

82 questions on 6 PDFs: calls, a rating report, a presentation, and a 144-page annual report. Short and long PDFs are reported apart. Put the PDFs into `data/evaluation/pdfs` (any file name), then run `python evaluation/search_test.py`.

- **Recall@5:** of the facts that the answer needs, how many are in the first five pieces.
- **Precision@5** cannot reach 100% here: most questions have one or two right pieces, not five.
- A fact that is also written elsewhere in the PDF may be missing from the labels, so the scores are a little too strict.
- One PDF at a time. Choosing the right PDF, and long annual reports, are separate tests.

## Answer test

60 questions on 9 PDFs, asked through the app itself. `python evaluation/answer_test.py` is a paid run: the PDFs are summarised once, then the questions are asked. It stops itself above $2. Each run prints a fingerprint of the app's code and saves it, so that two runs can be compared.

| Mark | Meaning |
|---|---|
| RIGHT | Every number has the right value, sign, metric, unit, period and basis, or every needed point is there |
| PART | Something is right, something is missing or not said |
| SILENT | No answer to what was asked, although the PDF has it |
| WRONG | Another number, or the right digits for another metric, period, unit or basis, or a number where the PDFs give none |

Commands:

| Command | Cost |
|---|---|
| `python evaluation/check.py` | free: good and bad answers on purpose, is the examiner right? |
| `python evaluation/answer_test.py again` | free: marks the newest saved answers again |
| `python evaluation/answer_test.py A001 A021` | paid: asks only these |
| `python evaluation/answer_test.py fresh` | paid: the fresh set |
| `python evaluation/answer_test.py traps` | paid: 12 questions that the PDFs cannot answer |
| `python evaluation/answer_test.py all` | paid: everything |
| `python evaluation/answer_test.py A021 x3` | paid: three times in a row, is a right answer luck? |

Prose is marked with word patterns. They catch a wrong direction, not every wrong nuance. Whether each sentence is proven by its pages is the job of `judge.py`.

## The judge

An AI reads every sentence next to the pages it cites: proven, partly, or not proven. A judge that always says "proven" would look perfect on good answers, so code plants mistakes in 36 of them: another number, the opposite direction, another quarter.

| Step | Command | Cost |
|---|---|---|
| 1. A person marks 30 sentences, 10 of them spoiled, without knowing which | `python evaluation/judge.py mark` | free |
| 2. The judge reads all | `python evaluation/judge.py` | about 40 cents, stops at $1 |
| 3. Agreement, kappa, mistakes caught | `python evaluation/judge.py compare` | free |

**28 December 2026, 60 answers of the tuning and fresh sets:** 118 of 124 sentences proven (95%), 6 partly, none not proven. All 36 planted mistakes caught. On 30 sentences the judge and the human agree on 29 (kappa 0.93), and the human found all 10 planted ones. Five of the six "partly" are one fault of the test: the header gave the end of the period, not the name of the quarter. The header has it now. The sixth is right: the cited page does not name Jaipur.

What this does not show: the planted mistakes are plain ones, and the human found no faulty sentence of the app's own. How well the judge finds subtle mistakes is not known.

Limits: the judge is the same model that writes the answers, so it may share its blind spots. It checks what is said, not what is left out. Only one person marks.

## Fresh set

The app was repaired with the 60 questions in view, so its score on them is flattering. `fresh_questions.json` holds 41 questions on 8 PDFs that no fix was made for: Subros (results, call, rating), NBCC (call), HDFC Bank (Q4 call, notice) and two notices. **Only its first run counts as unseen.** After we fix something because of it, it is tuning data like the rest.

**First run, 28 December 2026, 18:50: 36 of 41 right (88%, range 74 to 95%).** This is the unseen score, marked with the rules that existed before the run. All 12 figures that were checked field by field had the right value, metric, unit, period and basis. $0.0099 per question.

After reading every answer, five marks were changed, in both directions. With them it is 37 of 41, but rules changed after the run do not make an unseen score:

| Question | Change | Reason |
|---|---|---|
| F021, F030, F037 | WRONG to RIGHT | no number was invented, and the app listed the point as not found, or said that management did not quantify it |
| F011 | RIGHT to PART | it repeated both growth rates of the call, 5.17% and 3.98%, without saying which one holds. Like for like it is 3.8% (consolidated). The first key was wrong to accept only 3.98% or 4.0% |
| F036 | RIGHT to PART | "gross NPAs of 1.15%" without a date |
| F031, F032 | stay PART | asked on the open Q4 FY26 call, answered only with the newer quarter |

The fresh set is tuning data from now on.

## Baseline, 29 December 2026, app ea77da5c

All 113 questions on one frozen version (`baseline.json`). Nearly all of them were used to repair the app, so **this is the "before" for experiments, not a quality claim**. The unseen score is still 36 of 41.

| | Result |
|---|---|
| Right | 111 of 113 (98%, range 94 to 100%). The examiner said 112. A041 was read again and is PART: it leaves out the INR 74 crore that the call gives |
| Wrong | F037: does not say that no margin target was given |
| Sentences proven by their page (judge) | 113 of 116 (97%), 3 partly |
| Cost | $0.0101 per question, $0.0149 if it needs research |
| Time | p50 10.4 s, p95 20.4 s |

## Experiment 1: the checker

In 13 of the 77 research answers the app's own checker threw a sentence out. Those took 22 s instead of 12 s and cost $0.019 instead of $0.014. Read by hand, most of these sentences were right: it did not accept "ex-agri" as "without farm loans", or a true "management gave no figure". That is also the reason for F037.

`python evaluation/checker_test.py` (paid, about 70 cents) compares the rules of today with clearer ones on right sentences, 36 planted faults and 14 subtle faults written by hand. **Decided before the run:** the new rules go into the app only if they let no more faults through and keep more right sentences.

**Result, 29 December 2026, $0.522: the new rules lost. The app keeps its checker.**

| | Today | New rules |
|---|---|---|
| Right sentences kept, rejected in the run | 4 of 9 | 8 of 9 |
| Right sentences kept, accepted in the run | not asked again | 53 of 57 |
| Planted faults caught | 36 of 36 | 36 of 36 |
| Subtle faults caught | 14 of 14 | **13 of 14** |

One fault more got through (A053), so the rule set before the run says no. Read again, that label can be argued about, but a rule is not bent after the result is known. The new rules also threw out right sentences that had passed.
Weak points of the test itself: "today" was not asked about the 57 accepted sentences, so the two columns cannot be added up; F021 and F030 were reworded; F034 was checked against the filing date (24 April) instead of the day of the call (18 April). The last one is corrected in `documents.json` (`held`).
Known weakness that stays: about one research answer in six is repaired once, which takes 10 seconds longer.

## Traps

`trap_questions.json`: 12 questions that the PDFs cannot answer, some with a false premise ("Why did the finance director resign?"). **First run, 28 December 2026: 12 of 12 refused, no number invented** (95% range 76 to 100%). $0.0238 per question: a refusal costs more, because the app reads whole documents before it says no.

## Results on the tuning set, 28 December 2026

| 60 questions | Before | After |
|---|---|---|
| Right | 49 (82%, range 70 to 89%) | 57 (95%, range 86 to 98%) |
| Cost per question | $0.0120 | $0.0094 |
| p50 / p95 | 10.8 s / 25.9 s | 8.9 s / 25.2 s |

The rows were marked with the same rules and the same key. These are the questions the fixes were made for, so this shows progress, not quality on new companies.

## Changes to the answer key after the first run, 28 December 2026

The key was read against the PDFs again, for every question that was not RIGHT and for those with a weak pattern.

| Question | Change | Reason |
|---|---|---|
| A012 | call p. 12 and 13 count as a right page | the wording stays strict: higher production must be named, so it stays PART |
| A013, A026, A043 | no change to the key, the rule changed | a right answer was punished for naming the wrong figure, or for adding a true fact |
| A016 | 860 and 1,327 together count | the 2,187 of p. 29 is their sum. 860 alone stays PART |
| A041 | "grew" is needed, an answer marked incomplete by the app is never RIGHT | it was RIGHT and should not have been |
| A060 | the levels 3.4 and 3.32 are no longer needed | analysts said them, the question asks for management |
| all numbers | metric and period on all 33, basis on 18, more pages that prove the answer | sign, metric and period were not checked before |

Same saved answers: 45 of 60 with the first rules, 49 of 60 with these.

## Changes after the full run, 28 December 2026, evening

An outside review gave the examiner seven wrong answers on purpose, and all seven were marked RIGHT. Now none is, and `check.py` holds such cases.

| Change | Reason |
|---|---|
| Two different figures for the same metric, period and basis are WRONG | the right number next to a wrong one is no right answer |
| A needed point does not count inside "neither ... nor" or "was not caused by" | a denial is not the point |
| A016, A019, A041 | swapped groups and a wrong direction are WRONG |
| A021 needs the month | "by the end of the month" does not tell the reader which month. RIGHT became PART |
| A043 "was not providing a breakdown" is a refusal | WRONG became RIGHT |
| A055 | "rise" and "increase" count too |

57 of 60 before and after: one up, one down.
