# Final test of FilingTrace V1: the plan

31 December 2026. Design and a budget of $3.00 approved **for building and free tries only**. The paid run needs a separate yes. **Nothing has been run or paid.** The old result, 51 of 70 (73%), stays published next to the new one.

## 1. Companies

| Company | Sector | Seen before? |
|---|---|---|
| ICICI Bank | Bank | No PDF of it was used. The name appears only inside other companies' PDFs |
| TCS | IT | No trace in the app, the tests or the notes |
| Asian Paints | Consumer goods | No trace |
| Cummins India | Industrial equipment | No trace. ChatGPT's proposal instead of TD Power Systems, whose annual report stands in a file list of Notebook 10 |

This check covers the app, the tests, the notes, Notebook 10 and the files sent to Claude. It does not cover chats that exist only on Krushang's PC.
**PENDING: Krushang checks his own chats** and confirms that none of the four was ever used there. Until then nothing is frozen.
Used before and therefore out: Subros, NBCC, Indian Metals (IMFA), Tempsens, HDFC Bank, Sun Pharma, IOL Chemicals, VRL Logistics, Sambhv Steel, Senores Pharma, Infosys, Axis Bank, Tata Power, Tonbo Imaging, Zen, Shadowfax, Sudeep Pharma, Sakar.

## 2. PDFs, about 16 to 18

| For each company | |
|---|---|
| Q2 FY27 | results filing, earnings call, presentation |
| Q1 FY27 | earnings call |
| Two companies | FY26 annual report. **At most 500 pages**, the app refuses longer ones |

Downloaded by Krushang from the exchange or the company. No PDF is changed because it is hard to read.

## 3. Questions

| Group | Questions |
|---|---|
| Exact figures | 18 |
| Why and how | 18 |
| Calculations | 8 |
| Follow-up questions | 8 |
| Several PDFs together | 6 |
| Not in the PDFs, must refuse | 8 |
| Complete lists from long reports | 4 |
| **Total** | **70** |

**Finding the right PDF.** In the last test the opened PDF was usually the one with the answer. Now at least 20 of the 70 questions have their proof in another PDF of the chat, so the agent must find it. For every question the opened PDF is fixed before the run, and the result is shown apart for "proof in the opened PDF" and "proof in another PDF".

Claude built the app, so Claude should not choose the questions alone:
1. ChatGPT writes the questions and the answers from the PDFs, without seeing any answer of the app.
2. Claude checks every answer, unit, period, basis and page against the PDF, and only corrects mistakes in the key. Every change is listed.
3. Krushang approves. Then questions, key and rules go into Git, before the run.

## 4. Rules, fixed before the run

- The app is frozen: one commit, one version number. Another version is refused.
- Every question is asked once. The first answer counts.
- **Score: right out of 70, with its 95% range.** Partly right, silent, wrong and error all count as not right, and each is shown.
- A figure is right only with the right name, value, unit, period, basis and direction, all in the same statement. A second value for the same thing makes it not right.
- "Why" and list questions: the key names the points that must be there. All of them = right, some = partly. A wrong statement that matters = wrong.
- "Not in the PDFs": right only if the app says so and claims nothing else.
- **Who decides (approved on 31 December): AI-assisted evaluation with human adjudication.** The code takes a first look. ChatGPT reads all 70 responses against the PDF, also refusals, questions back and errors, without seeing that look. Where they disagree, Krushang decides with the PDF, for the verdict and for each point. Where the code is not sure, the reader decides. No score before all 70 are read. After the freeze, a change of the app, the questions, the key, the test or the saved answers stops the scoring. Every disagreement is published.
- A PDF that the app cannot read is part of the result.
- **The denominator is always 70.** No question is ever taken out.
- A question that was cut off from OpenAI (no internet, no credit, server down) has no answer yet, so it is asked again. Three times at most, then it counts as an error inside the 70. An answer that was finished always counts, also if the last call failed.
- A question that was stopped by the money limit is not counted as an answer. It is asked when the test goes on.
- Every such break is listed next to the result. No score is shown before all 70 are finished, and no verdict is printed during the run.
- If the key itself is proven wrong afterwards, both scores are published with the reason.
- **No minimum score.** The result is published, good or bad. No repair and second run. Faults go on the list for V2.

**Figures, shown apart:** how many are right, wrong, and without an answer. Figures that are only partly right are shown as a fourth group.
**Two scores for all questions:** right out of 70, and right out of the questions that got an answer. The first one is the main score.

**Not measured:** whether the app recognises company, kind and period of a new PDF by itself. They are given with the upload.

Shown apart: search, figures, faithfulness, refusals, completeness, time, cost.

**Comparing with 73%:** these are other companies and other questions. With 70 questions the range is about 10 points up and down. So a difference of a few points proves nothing.

## 5. Cost

| Part | Last time | Now, estimate |
|---|---|---|
| Reading the PDFs once | $0.86 for 25 | $0.50 to $0.80 |
| 70 answers | $0.66 | $0.70 to $1.50. Questions on long reports cost 2 to 8 cents each in the live chats |
| AI judge for faithfulness | about $0.30 | about $0.30 |
| **Total** | about $1.80 | **about $1.50 to $2.60** |

Proposed limit: **$3.00 for everything together**: reading the PDFs, answers, retries and the judge.
- One account file for the whole test. It is read again after a restart, so a break does not give new money.
- The highest possible price of a call is set aside before the call. If it does not fit, the call is not made. For text it is a real maximum at list prices: a token has at least one byte, and the longest answer is counted. For pictures it is a high guess, because OpenAI decides how many tokens a picture has. If a call ever costs more than was set aside, everything stops.
- $0.40 is kept for the judge from the beginning.
- If the money ends before question 70, the test stops and Krushang decides. He can add an amount, which is written down and shown in the result. Finished questions are never asked again.
- The amount follows token counts and list prices. It is not a limit at OpenAI, so the credit there is checked first.

## 6. Order

1. Commit Qdrant. 2. Commit the label fix. 3. Krushang confirms the companies, checks his API credit and collects the PDFs. 4. ChatGPT writes, Claude checks, Krushang approves. 5. `final_test.py check`, then `freeze`, then commit. 6. His yes to the paid run. One run, then the judge. 7. ChatGPT reads, Krushang decides the disagreements, publish. 8. README, video, resume, interviews.

## 7. State

| | |
|---|---|
| Test runner `evaluation/final_test.py` | Built. Tried without paid calls on old PDFs: cut off from OpenAI, stopped by the money limit, killed in the middle, more money, going on, judge, reading, disagreements, result |
| First look `evaluation/final_grade.py` | Built, replaces the old examiner in this test only |
| Rules test `evaluation/final_rules_test.py` | 131 of 131, free |
| Guide for writing the questions | `evaluation/final_questions_guide.md` |
| PDFs, questions, key | Missing |
| Companies confirmed | Pending |
