# How to write the 70 questions of the final test

For ChatGPT, or anybody who has not built the app. Please work only from the PDFs. Do not look at answers of FilingTrace.
Two files are needed. `python evaluation/final_test.py check` reads both and names every mistake, for free.

## 1. final_documents.json

```json
{
 "tcs_results_q2": {"company": "Tata Consultancy Services Limited", "kind": "quarterly_results", "file": "name of the file.pdf",
                    "sha256": "fingerprint of the file", "period_end": "2026-09-30", "published": "2026-10-09"},
 "tcs_call_q2":    {"company": "Tata Consultancy Services Limited", "kind": "earnings_transcript", "file": "...", "sha256": "...",
                    "period_end": "2026-09-30", "held": "2026-10-09"}
}
```
- Four companies. The company is written the same way everywhere.
- published: the day the PDF came out. held: the day of the call. Give what you know. One of them may be missing, none is guessed.
- These facts are given to the app with the upload. So the test does not measure whether the app recognises a new PDF by itself.
- kind: quarterly_results, earnings_transcript, investor_presentation, annual_report, rating_update, order_notice, other.
- The dates above are only an example. sha256 in Windows: `certutil -hashfile "file.pdf" SHA256`

## 2. final_questions.json: a list, F001 to F070, in this order of groups

| group | Questions | Must have |
|---|---|---|
| figure | 18 | facts, proof |
| why | 18 | points, proof |
| calculation | 8 | facts, proof of every number that is needed |
| follow_up | 8 | after (an earlier question of the same company), facts or points, proof |
| several_pdfs | 6 | proof from two PDFs or more, facts or points |
| not_there | 8 | why: how it was checked that no PDF of this company says it |
| long_list | 4 | four points or more, proof. Long annual reports only |

At least 20 questions have **all** their proof in other PDFs than the open one.

```json
{"id": "F001", "group": "figure", "open": "tcs_call_q2", "question": "What was the consolidated profit after tax in Q2 FY27?",
 "facts": [{"metric": "pat", "values": [12345.0], "unit": "crore", "period": "Q2 FY27", "basis": "consolidated"}],
 "good": "Consolidated profit after tax in Q2 FY27 was ₹12,345 crore.",
 "bad": "Consolidated revenue in Q2 FY27 was ₹12,345 crore.",
 "proof": [{"document": "tcs_results_q2", "page": 4, "words": "Profit for the period 12,345"}],
 "why": "the answer is in another PDF than the open one"}

{"id": "F019", "group": "why", "open": "tcs_call_q2", "question": "Why did the margin change in Q2 FY27?",
 "points": [{"text": "wage increase", "words": ["wage hike", "wage increase", "salary increase", "higher wages"]},
            {"text": "currency helped", "words": ["currency", "rupee depreciation", "exchange rate"]}],
 "wrong": ["margin was unchanged"],
 "good": "The margin fell because of a wage hike, while the currency helped.",
 "bad": "The margin fell because of higher travel costs.",
 "proof": [{"document": "tcs_call_q2", "page": 6, "words": "exact words from the page"}], "why": "two causes that work against each other"}
```
All names and numbers in these examples are invented.

**facts.** metric: revenue, total_income, ebitda, ebitda_margin, pat, pat_margin, pbt, eps, nii, nim, gnpa, gross_margin. For anything else a short own name plus `"names"`: every usual way to say it, for example `"metric": "order_book", "names": ["order book", "order backlog"]`. If it is a share in %, such as an occupancy, add `"ratio": true`. values: every correct way to give it, as numbers (12345.0 and 12345.67 if both are printed). unit: crore, lakh, million, bn, tn, %, ₹ or "". period: Q2 FY27, H1 FY27, 9M FY27 or FY26. basis: consolidated, standalone, or null if the PDF gives only one or does not say it. **direction**: "up" or "down", needed for every growth in %. The value is then written without a minus.

**good and bad.** Needed for every question, except not_there. One right answer in normal words, and one wrong answer that a careless examiner could accept: the right number under a wrong name, the wrong direction, another period. `check` refuses a key that does not accept `good` or that accepts `bad`.

**points.** What a complete answer must hold. The app's words are free, so give **every** usual way to say it in `words`: capital letters and spaces do not matter, everything else must fit. A point counts as soon as one of the phrases is in the answer. Do not use words that would also be in a wrong answer.

**wrong.** Optional. Phrases that make the answer wrong, whatever else it says.

**proof.** page is the page of the PDF file, counted from 1, not the printed number. words: 3 to 15 words exactly as in the PDF. If the page is a picture without text, add `"picture": true`. Then a person must look at it.

**allowed.** Optional, for not_there: numbers that a right refusal may still name.

## Good questions

- What an investor would really ask, in normal words. Not the words of the page.
- Spread over all four companies and all kinds of PDFs, easy and hard ones.
- not_there: things that sound likely, but are in no PDF. Search all PDFs of the company first.
- If the PDF itself is unclear, leave the question out.

Claude then compares every answer, unit, period, basis and page with the PDF, and lists each correction. Krushang approves the final set.

## After the run: reading the answers

The code gives only a first look. It cannot understand every sentence, so it never gives the verdict alone.

1. `python evaluation/final_test.py sheet` writes `evaluation/results/final_sheet.md`: all 70 responses, also refusals, questions back and errors, with the key and the pages. It does not show what the code thinks.
2. ChatGPT reads all 70 against the PDF and writes `evaluation/final_marks.json`. The sheet explains how. A message such as "There is no annual report in this chat yet" is SILENT, not a right refusal.
3. `python evaluation/final_test.py report` lists every answer where the reader and the code disagree. Krushang looks at the PDF and writes his verdict into `evaluation/final_decisions.json`, in the same form, with true or false for each point. His verdict **and** his points count. `report` refuses a decision whose verdict and points do not fit together.
4. Only when nothing is open, `report` shows the score. Every disagreement is printed with it.

`sheet`, `judge` and `report` refuse to work if the app, the questions, the key, the test or the saved answers changed. So nothing in `Application`, `app` or `evaluation` is changed between the freeze and the published result. A mistake in the key that is found afterwards is not repaired in the file: the reader and Krushang mark the answer against the PDF and write it into the reason.
