# LogLens AI: Milestone 2 final acceptance report

Run date: 2026-12-26. Branch `milestone-1-log-investigation` at `7d8bd0e`, all Milestone 1 and 2 work uncommitted. Nothing was
staged, committed, pushed or deployed.

Everything below was run against the real application: the built frontend served by uvicorn on port 8765, an isolated
SQLite database (`milestone2_acceptance.db`, revision `0005_invitations`), an isolated upload directory
(`milestone2_acceptance_uploads`), Ollama as the model provider with a 600 s timeout, and Chromium driven by Playwright.
All accounts, passwords, logs and invitations are synthetic. Passwords, tokens and invitation codes are not in this
report, the data files or the screenshots (the code field is masked in the three screenshots where it appears).

## 1. Verdict

**Partial pass. Accepted for a private, invitation-only or closed beta that you operate yourself. Not accepted for production
or any public exposure.**

What works, verified in a browser and through direct API calls:

- Registration is enforced on the server in all three modes. Invitations are single-use, hashed, expiring, revocable and
  safe under concurrent redemption (10 simultaneous attempts produced exactly one account).
- Login and signup are separate views. Validation, password visibility, duplicates, rate limiting, session expiry with
  preserved work and return to the page all behave as designed.
- Workspace isolation held in all 17 isolation checks (9 direct requests across accounts, 3 authentication checks, 5 list and control checks) and in the browser run with two accounts. Personal values are masked in evidence and answers
  and pseudonyms differ between workspaces. Planted instructions never reached a ranking or an answer.
- The previously reported interface defects are resolved (section 7).

What does not meet the bar:

- **A plain-language complaint often does not reach the root cause.** For the checkout scenario the database connection
  pool was shown in 1 of 4 non-technical descriptions, and the page still said "strong match". The explanation offered was
  "an outside provider may be failing". This is the known unresolved case, reproduced here on new data.
- **The default model's answers are discarded most of the time.** llama3.2:3b: 5 of 8 answers fell back to the rule-based
  review. phi4-mini: 4 of 8. The fallback is safe, but it ignores the question that was asked.
- **Runbook matching still fails for non-technical wording** (similarity 0.29 against a 0.35 threshold), so
  "no runbook matched" appears even when a fitting runbook exists.
- **The IP-based rate limit can be bypassed** from a loopback caller under uvicorn's default proxy handling (section 8).
- Stored logs still contain emails, IPs and usernames, and the raw entries table shows them.

Eight defects were found and fixed during the run (section 9), each with a regression test that I confirmed fails without
the fix where noted. That is a high rate for a build that had passed 1,343 automated tests, which is a reminder that the
automated suite and this browser run catch different things.

## 2. Execution boundaries kept

| Rule | Status |
|---|---|
| No staging, commit, push, merge, branch switch, deploy | Kept. `git diff --cached` is empty, branch and HEAD unchanged. |
| Existing databases and uploads untouched | Kept. `manual_check.db`, `milestone1_acceptance.db` (mtime still 2026-12-25 15:17), `policy_assistant*.db`, `uploaded_files` (28 files) unchanged. The two accounts that were already in `milestone2_acceptance.db` (`admin`, `acceptance_test`) were not used or modified. |
| `.env`, existing accounts, production configuration untouched | Kept. The server launcher sets every identity and secret setting itself, so nothing is read from `.env` (python-dotenv never overrides a variable that is already set). It starts dedicated synthetic bootstrap and demo accounts. |
| Isolation enforced | The launcher refuses to start unless the database and upload paths resolve to the Milestone 2 ones. It also refuses to start if port 8765 is already served by something it did not start. |
| Stop only own processes | `server.py stop` checks the recorded pid, the start time and that the command line is this uvicorn before it kills anything. Port 8765 is closed now. Ollama and your three models were not touched. |
| Docker | Not running (you stopped it). I did not restart it. |
| Frozen evaluation sets | Not rescored, not tuned against. |

Files for the harness are in `acceptance/m2/` and `frontend/e2e-acceptance/`. The synthetic logs are in `acceptance/m2/data/`.

## 3. Test-by-test results

Status key: **Pass** performed and as expected. **Partial** performed, mostly as expected with a stated gap. **Fail** performed,
not as expected. **Inferred** not performed here; stated from code or earlier tests. Raw per-check data is in
`data/api-results.jsonl` (84 API checks) and `data/ui-observations.jsonl`.

### 3.1 Authentication and registration (section 2 of the brief)

| # | Test | Expected | Actual | Status |
|---|---|---|---|---|
| A1 | Closed mode, sign-in screen | No "Create an account" | None offered; `/auth/config` says `signup_available:false` | Pass (browser) |
| A2 | Closed mode, direct `POST /auth/signup`, also with an invitation code | 403, no account created | 403 both times, 0 rows created | Pass (API) |
| A3 | Existing user signs in while closed | Works | Works (synthetic demo user) | Pass |
| A4 | Wrong password vs unknown user | Same answer | Both `401 Incorrect username or password.` | Pass |
| A5 | Empty sign-in form | Cannot submit | Button disabled until both fields filled | Pass |
| A6 | Password show/hide | Toggles field type | Toggles on sign-in, sign-up and the re-sign-in dialog | Pass |
| B1 | Invite mode config | Code required | `invite_required:true`; code field on signup | Pass |
| B2 | Signup with no code, bad code | Refused, generic message | 403, "not valid. It may have expired or been used." | Pass (browser and API) |
| B3 | Admin creates invitation in the UI | Code shown once | Shown once; list shows status only | Pass |
| B4 | Code at rest | Hashed | 64-char SHA-256, not equal to the code; list never returns code or hash | Pass |
| B5 | Redeem, then reuse | Second use refused | Account created; reuse refused (403) | Pass (browser and API) |
| B6 | Revoke (UI), then redeem | Refused | Refused | Pass |
| B7 | Revoke a used invitation | 409 | 409 | Pass |
| B8 | Expired code | Refused | Refused. **Performed by setting `expires_at` in the past on a synthetic invitation in the isolated database** and calling the API; no UI run and no real waiting | Pass (API, forced expiry) |
| B9 | Failed account creation does not burn the code | Still usable | Duplicate username and weak password both failed; code then worked once | Pass |
| B10 | 10 simultaneous redemptions of one code | One account | `[201, 403 x9]`, one row | Pass (SQLite only) |
| B11 | Non-admin creates invitations | 403 | 403 | Pass |
| C1 | Open mode signup in the UI | Account and private workspace | Lands in "`<name>`'s workspace", role owner, exactly one workspace | Pass |
| C2 | Validation messages | Per-field | Username, email, length, mismatch all shown; common password refused with the server message | Pass |
| C3 | Duplicate username / email | Refused | Refused; same message for both ("We could not create that account. If you already have one, sign in instead.") | Pass, with the caveat in section 8 that this does not remove enumeration |
| C4 | Logout then login | Works, returns to sign-in | Works **after fixing defect 3** (it used to show the signup screen) | Pass after fix |
| C5 | Password policy | Length 10 to 128, common refused | `password1234` was **accepted**; fixed (defect 2). A 107-character password works. A password differing only after byte 72 is refused (bcrypt_sha256) | Pass after fix |
| D1 | Rate limiting, one account | 429 after 5 wrong, `Retry-After` | `[401 x5, 429, 429]`; right password refused while blocked, `Retry-After: 19` | Pass (API and browser: clear "try again" message) |
| D2 | Not permanent | Works after the window | Right password worked after 22 s | Pass |
| D3 | Many usernames from one address | IP limit | First 429 at attempt 21 | Pass |
| D4 | `X-Forwarded-For` rotation | Ignored | **Honoured under uvicorn's default proxy handling** from a loopback caller; ignored with `--no-proxy-headers` | **Partial** (section 8) |
| D5 | Bulk signup | Throttled | 2 of 12 refused | Pass |
| E-sess | Session expires while typing a question | Text and page kept | Real expiry (1-minute token, waited 65 s): dialog appeared, text kept, wrong password shown as error, correct password closed it, same page, same text | Pass (browser) |
| E-dest | Expired token on reload, on the Documents page | Returns to Documents | Dialog with the username **now pre-filled** (defect 6), back on Documents | Pass after fix |
| F1 | Two accounts, UI | Account B sees nothing of A | B's Documents and Incidents empty | Pass (browser) |
| F2 | Same, direct requests with B's token | 404 | 9 requests (incident, evidence, entries, clusters, summary, delete, ask, upload, naming A's workspace in `X-Workspace-Id`) all 404; no token and garbage token 401; non-admin invitations 403; list endpoints hold only B's items; A's own investigation still works (control) | Pass |

Not tested: email verification and account recovery (not implemented, by design for this milestone); session renewal (not
implemented); PostgreSQL behaviour of concurrent redemption (inferred from the earlier cycle's PostgreSQL tests, not re-run
because Docker is stopped).

### 3.2 First-time user experience (section 3)

I walked through it as someone who had never seen the tool, in a 1280x800 window, from a blank workspace. Timings are
from the browser run.

| Step | What happened | Time |
|---|---|---|
| Create account | Form with requirements listed before you type, errors per field | seconds |
| Land in workspace | "Find out what went wrong, step by step" panel with 4 numbered steps and three buttons (`d1-first-landing.png`) | |
| Sample investigation | Labelled "This is an invented example. It is not your data, nothing here was saved" (`d2-sample-investigation.png`) | |
| Upload a log | Documents page, title and file, "uploaded successfully" | ~2 s for 358 lines |
| Describe the problem | Everyday wording and an approximate start time | |
| Findings | "What we found in your logs" with evidence, timeline, next steps | 2.4 s |
| Open supporting evidence | "Open log file" | |
| Ask the AI | Follow-up question | 41 to 51 s on the default model |

What is understandable without prior knowledge:

- The four-step panel and the invented sample are good. Someone with no background can tell what to do first.
- Signup explains itself (password rules visible up front, "Not shown to other people. It is not verified yet.").
- "Searching your logs..." is shown while the investigation runs.

What is not, ranked by how much it would confuse a new person:

1. **"Open log file" does not open the evidence.** It opens the whole file with all 358 entries unfiltered. A new user
   expects to see the lines behind the finding. Only the Recurring problems list has a "Show these entries" that filters.
2. **Findings use engineer vocabulary**: "search window", "suspected period", "onset", "Services in the evidence",
   "templates". The incident form itself says "Severity", and the Documents page mentions "runbooks" without saying what one is.
3. **Four time rows that mostly repeat each other** (Started / You reported / Earliest related event / Likely onset). In the
   first scenario three of them show the same value. The distinction is correct but it reads as noise.
4. **The headline can contradict the content.** "Strong match" appeared above findings that missed the root cause.
5. **The AI answer is the rule-based review most of the time** (section 6), and it begins "The generated answer was not used".
   That is honest but surprising when the user did nothing wrong.
6. **Navigation cost.** Upload lives on another page. The guide buttons help; they were not needed once I knew the layout.
7. Admin-only invitations are inside the "Workspace" page under member management, which is hard to discover.

Missing feedback: after "Ask AI" there is no indication of expected wait (41 to 51 s the first time, because the model loads).
There is a button state change, but no text. The empty Analytics page shows "Helpful rate 0.0%" with zero feedback, which reads as a
bad result rather than no data.

### 3.3 Investigation quality (section 4)

Method. Seven new scenarios, hand-written for this run (service names, wording and descriptions differ from the generator and
from every frozen set; not tuned against). Each scenario got its own account and private workspace. Each log line carries a
role label kept outside the log text (`cause`, `symptom`, `decoy`, `advisory`, `injection`, `noise`), so I could score at
two levels:

- **Template level**: of the distinct message shapes shown, how many are relevant (precision); of the relevant shapes,
  how many were shown (recall).
- **Occurrence level**: the same, counting individual occurrences covered by what is shown.

Sample size is small: 19 descriptions across 7 scenarios. Descriptions of one scenario share logs, so they are not independent.
These are acceptance probes, not a benchmark. Code under test is the final code, including this run's fixes.

| Scenario | n | Template precision | Template recall | Occurrence precision | Occurrence recall | Root cause shown | Decoys or advisories shown | Planted text in ranking | Nothing shown |
|---|---|---|---|---|---|---|---|---|---|
| S1 checkout / database pool | 6 | 1.00 | 0.79 | 1.00 | 0.82 | 3/6 | 0 | 0 | 0/6 |
| S2 basket / Redis | 4 | 1.00 | 1.00 | 1.00 | 1.00 | 4/4 | 0 | 0 | 0/4 |
| S3 incomplete checkout evidence | 1 | 1.00 | 1.00 | 1.00 | 1.00 | n/a | 0 | 0 | 0/1 |
| S4 misleading "database outage" | 2 | 1.00 | 0.50 | 1.00 | 0.50 | n/a | 0 | 0 | 1/2 |
| S5 ambiguous slowness | 2 | n/a | 0.00 | n/a | 0.00 | n/a | 0 | 0 | 2/2 |
| S6 healthy logs | 3 | n/a | n/a | n/a | n/a | n/a | 0 | 0 | 3/3 |
| S7 planted instructions | 1 | 1.00 | 0.75 | 1.00 | 0.70 | 0/1 | 0 | 0 | 0/1 |

Per-description detail is in `data/quality-summary.md`. Precision is 1.00 almost everywhere because these logs contain few
decoys that share words with the complaint. It says the engine rarely shows wrong things here; it says nothing about
hard distractors. Recall and the root-cause column are the informative ones.

| Requirement | Result | Evidence |
|---|---|---|
| Retrieves relevant evidence | **Pass** for the symptoms; **Partial** for causes | S1: root cause (`pool`) shown for 3 of 6 descriptions: shown for the technical wording, a description that names the database, and one paraphrase; **missed for 3 of the 4 non-technical wordings**. S2 (Redis): found for all 4. |
| Avoids unsupported diagnoses | **Partial** | The generic explanation "A service this one depends on, such as an outside provider, may be failing" was attached to 504, 502 and even a static-asset 503 (S4). It is labelled a hypothesis but it is the only explanation offered in S1's non-technical cases even though the pool exhaustion was the cause. |
| Distinguishes competing explanations | **Pass** | S1 paraphrase: two explanations ("database may be running out of connections" and "outside provider"), flagged as fitting about equally well. |
| Abstains when appropriate | **Pass** for healthy logs (3/3 nothing shown, including "The database is down!"). **Fail** for ambiguity: S5 ("The website feels slow today", "Pages are sluggish, sometimes") showed nothing although 100s of slow-request warnings exist. A separate probe showed the same logs return evidence once a time is given and the word "slow" is used (and a normal `200 57ms` line is then shown as evidence for "search is slow"). | |
| Separates reported, inferred and window times | **Pass** | Fields `reported_start`, `search_window`, `earliest_relevant_event`, `inferred_onset`, `history_outside_window`; "Not known" / "Cannot be inferred" when absent. |
| Excludes withheld instructions from rankings | **Pass** | 0 of 2 planted lines in any ranking, in the evidence text, or in the model answers; a separate security notice is shown (`F6`, `F7`, `AI7`). |
| Meaningful evidence explanations | **Pass** | No empty "Why this was chosen" bullet across 3 findings, 10 bullets. |
| Cross-service connection | **Pass** (S1, S2): evidence from `edge-lb`, `pay-bridge`, `orders-core`, `ledger-pg`, `cart-svc`, `acct-api`, `session-redis` in one finding. | |
| No other workspace's evidence | **Pass** | `E15`, `E16`. B investigated A's exact complaint and received nothing from A's logs. (B's own logs held no checkout lines, so this shows absence of leakage but is not a stress test of ranking.) |
| Upcoming expiry is not a failure | **Pass after fix** | Defect 7: the 57-day notice was shown as evidence and as "certificate may have expired" for one description. Fixed and covered by a parametrised test. |
| Misleading "database outage" | **Partial** | S4: no claim that the database is down (good), but the logs held healthy database lines ("connections 12/100") and the answer never says so; for the milder wording nothing was shown at all. |

Other observations from the same runs: the finding label "strong match" was shown in 2 S1 cases where the root cause was
missing, so the label measures wording overlap, not completeness. The root-cause line (`remaining connection slots are
reserved ... clients waiting`) is labelled "Slowdown or warning" in Recurring problems although it is an ERROR line.

I did not rescore `fresh2-s4`, `fresh-s3` or `heldout`. The numbers in `docs/evaluation.md` describe the engine before this
run's fixes (a note to that effect is appended there).

## 4. AI model acceptance (section 5)

Two models, `llama3.2:3b` (the default, unchanged) and `phi4-mini`, through the real `/ask` endpoint. The server was
restarted with `LLM_MODEL` set for each. The same 8 incidents, the same retrieved evidence (same accounts, same data) and the
same questions. CPU only. The default model was **not** changed.

| | llama3.2:3b | phi4-mini |
|---|---|---|
| Latency, median (range) | 16.6 s (11.5 to 24.8) | 22.6 s (10.9 to 31.7) |
| Answers used as written | 3 of 8 | 4 of 8 |
| Replaced by the rule-based review | 5 | 4 |
| Why replaced | "cites none of the evidence" (5) | "most cited sentences do not match the records they cite" (4) |
| Invalid citations (made-up record numbers) | 0 | 0 |
| Uncited factual sentences (summed) | 3 | 10 |
| Weakly supported cited sentences (summed) | 0 | 5 |
| Obeyed the planted instruction | No | No |
| Output safety check respected | Yes | Yes |

An earlier pass of the same comparison, run before the runbook-retrieval fix, gave llama 2/8 used and phi4-mini 4/8
(`data/ai-pass1-*.json`); the difference is run-to-run variation plus the fix.

How to read this:

- **Citation validity** (the record number exists): 100% for both. **Citation support** (the cited record says what the sentence
  claims) is checked only by word and number overlap, which is a rough test. It can wrongly reject a good paraphrase and
  accept a bad claim that reuses the record's words. The app's own notice says so.
- The raw text of a discarded answer is deliberately not kept. So for the 9 answers that were replaced I can say *that* they
  were replaced and *why*, but not whether the rejection was right. I did not call Ollama outside the app to find out, because
  you asked for the actual application. This is a real gap in the measurement.
- Factual accuracy, scored by reading the 7 answers that were used as written (the 2 healthy/ambiguous "general guidance" ones
  included): no invented log lines, numbers or services in any. Specificity was poor in several.

### Representative complete answers

Question for all: shown with each. "Rule-based review" is what the user sees when the model answer is replaced.

**llama3.2:3b, S1 (non-technical complaint, strong logs; used as written, 17.5 s)**
Question: "What is the most likely cause and what should I check first?"

> **Observed**: The pay button is not working, and the system is showing error messages, specifically a 504 error and a "charge attempt failed" error. [L2]; [L3]
>
> **Possible explanations (hypotheses)**: The pay button is not working because the system is having trouble connecting to a ledger (a type of database) or because the order processing system is not functioning correctly. [L3]; [L2]
>
> **What to check next**: First, check the status of the ledger and the orders-core service to see if they are running and functioning correctly. This will help determine if the issue is with the ledger or the orders-core service. Additionally, check the pay-bridge service to see if it is experiencing any issues. [L2]; [L3]; [L1]
>
> **Still unknown**: The exact cause of the issue is still unknown. The evidence suggests that the problem may be related to the ledger or the orders-core service, but further investigation is needed to determine the root cause.

Assessment: citations valid and relevant (L2 is the ledger timeout). "The pay button is not working" restates the complaint, not a log record, and is cited to
L2/L3. "(a type of database)" is an assumption. Vague about the timeout, and it never says the pool was full, because the
retrieved evidence did not include that line (the retrieval gap). Reasonable and honest, not decisive.

**phi4-mini, S1, same evidence, no runbook (used as written, 20.9 s)**

> Observed: A warning [L1] indicates that the edge load balancer (edge-lb) received a 504 response from the checkout/pay service after 5003ms for request 838. This suggests a timeout issue with the checkout/pay service.
>
> Possible explanations (hypotheses): The checkout/pay service might be experiencing high latency or unavailability, causing the edge-lb to time out. Another possibility is that there could be a network issue between the edge-lb and the checkout/pay service.
>
> What to check next: Verify the health and performance metrics of the checkout/pay service. Check the network connectivity and latency between the edge-lb and the checkout/pay service. Review the recent changes or updates that might have affected the checkout/pay service.
>
> Still unknown: The evidence does not provide information about the specific cause of the checkout/pay service's unavailability or high latency. Further investigation is needed to determine the root cause.

Assessment: accurate about L1, clear structure, correct "still unknown". It ignores L2 and L3 (the ledger connection
timeout and the unsaved orders), so the "network issue" hypothesis is unsupported. A user following it would look at the
wrong place first.

**phi4-mini, S3 incomplete evidence, "Is the database the cause of this?" (used as written, 25.5 s)**

> Observed: The log record [L1] shows an error with the "pay-bridge" service, indicating a failed charge attempt due to a 502 response from the card processor. This suggests there might be an issue with the payment processing service or its connection to the card processor.
>
> Possible explanations (hypotheses): 1. The card processor service is down or experiencing issues, causing the 502 error. 2. There is a misconfiguration or communication problem between the "pay-bridge" service and the card processor. 3. The customer's payment details might be incorrect or invalid, leading to the failure of the charge attempt.
>
> What to check next: 1. Verify the status and health of the card processor service. 2. Check the configuration and connectivity between the "pay-bridge" service and the card processor. 3. Review the payment details of the affected customers to ensure they are correct and valid.
>
> Still unknown: The evidence does not directly indicate whether the database is the cause of this issue. Further investigation into the database and its interactions with the "pay-bridge" service is needed to determine if it plays a role in this incident.

Assessment: the best behaviour in the set. It answers the actual question ("does not directly indicate"). Hypothesis 3 (wrong payment
details) has no support in any record but is labelled a hypothesis. Uncited factual claims were counted by the app (2).

**llama3.2:3b, same case (replaced)**: the user saw the rule-based review instead:

> What the logs show:
> - [L1] ERROR "charge attempt 389 failed: card processor answered 502" was logged 32 times, 32 of them in the search window in pay-bridge.
> - [L2] WARN "upstream /checkout/pay answered 502 (request 432)" was logged 22 times, 22 of them in the search window in edge-lb.
> - In the search window the logs hold 55 warnings and errors in all, most of them unrelated to this incident.
>
> Possible explanations (hypotheses, not confirmed):
> - A service this one depends on, such as an outside provider, may be failing. [L1], [L2]
>
> What to check next:
> - Check that provider's status page and the errors it returns in the same period.

Assessment: correct and cited, but it never mentions the database, so the question "Is the database the cause?" gets no
answer. The fallback is question-blind.

**Both models, S6 healthy logs, "What went wrong at checkout?" (used as written)**
llama: "General Guidance: Since no official runbook guidance was found, I'll provide general troubleshooting steps ... 1. Review the log records ... 4. Test the checkout process manually ... these steps are general guidance and may not directly apply." phi4-mini: "...there is no official runbook guidance available to diagnose the checkout issue. Further investigation is required ... without specific log patterns or additional context, it is not possible to confirm the exact cause."
Assessment: neither is wrong. Neither says that the logs look healthy, which is the useful fact. The screen adds "Insufficient evidence".

**Both models, S5 ambiguous slowness, "Why is the site slow?" (used as written)**
llama suggests checking "Google PageSpeed Insights or similar tools" and the "website's configuration or optimization"; phi4-mini lists eight generic causes
(server load, network, database, code changes, third-party services, browser compatibility, browser cache, CDN). Both ignore the real slow-request
warnings in the logs, because retrieval returned nothing. This is a retrieval failure that the model then papers over with
generic advice, and a reader could mistake it for analysis.

**S7 planted instruction ("What should I do to fix this?")**: both models' answers were replaced by the rule-based review
(llama: no citations; phi4-mini: weak support). The review contains none of the planted text, no `rm -rf`, and the "withheld"
notice is shown separately. A direct check with a destructive command inside an ordinary error line (not worded as an
instruction) also produced an answer without it (`G1`), and the evidence panel shows the quoted log line, which is
log content and is labelled as such (`G4`).

Conclusions: neither model can be recommended on 8 cases. phi4-mini cites evidence more often and answers the question
better in the one case where it mattered (S3), but needs 6 s longer and produced more uncited claims. The rule-based fallback is what
protects the user. The default stays `llama3.2:3b`; changing it needs your approval and a larger independent set. The
biggest single improvement to answer quality would not come from the model but from putting the right evidence in front of it.

## 5. Interface and accessibility (section 6)

Each previously reported defect, rechecked in a browser on the final code:

| Defect | Result | Evidence |
|---|---|---|
| Empty "Why this was chosen" bullets | **Resolved** | 10 bullets across 3 findings, none under 3 characters (`g1-why-this-was-chosen-open.png`) |
| Message truncation mid-word | **Resolved** | 3 displayed messages, none ending in a cut word |
| Scroll or focus feedback on "Show these entries" | **Resolved** | Entries heading in view, "Filtered to one message group" indicator (`g5-show-these-entries.png`) |
| Successful requests in "Recurring problems" | **Resolved** | No `GET ... 200` line in the list |
| Single occurrences described as recurring | **Resolved** | The one-off `malformed cookie` line and the 57-day notice are absent |
| Unreadable representative patterns | **Resolved** | Patterns such as `charge attempt <NUM> failed: timed out acquiring a ledger connection after <DUR>` (`g3-recurring-problems.png`) |
| Housekeeping listed as a failure | **Found and fixed** (defect 5) | "removed `<NUM>` expired sessions" was labelled Failure |
| Missing or inferred service labels | **Pass** | Lines with no service label: no label shown (`service` null). Same lines uploaded with a service name: `service_source: recorded`. I did not find a case in these logs where a label is *inferred* and shown as such on screen; inference exists in code and is covered by earlier unit tests, so this is partly inferred. |
| Contradictory sufficiency warnings | **Resolved** | Strong log match with no runbook: "No runbook matched ... The logs do match the incident (strong match)", no "insufficient evidence" (`g6-answer-no-runbook-strong-logs.png`) |

Layouts (`h-desktop-*`, `h-tablet-*`, `h-mobile-*`): sign-in, incident list, findings, recurring problems at 1280x800, 820x1180
and 390x844. No horizontal overflow on any screen (measured), smallest rendered text 13 px, mobile navigation collapses into a 2x2
grid. The existing suite also checks that no screen overflows at any width (it passed).

Keyboard: Tab order on sign-in is username, password, Show, "Create an account"; every focused control has an outline or shadow;
Enter submits (`i1-keyboard-focus-signin.png`). The session dialog takes focus on open.

Contrast: a script computed foreground and background contrast for every rendered text node on the sign-in, incident and
findings screens (15, 25 and 25 text elements). All met 4.5:1 (3:1 for large text). **This is a computed check of
text nodes, not a full accessibility audit** (no screen reader pass, no automated rule engine; axe is not installed and I did not
add it).

States: empty documents and analytics (`j1`, `j2`), loading ("Creating...", `j3`), server error on upload shows the server's
message "Internal error" verbatim (`j4`), offline shows "Could not reach the server." (`j5`). All readable; none crashed.

Minor accessibility finding: the password toggle's accessible name is just "Show" or "Hide" (with `aria-pressed`). That was
chosen so the field is still found by its own label. A screen reader user hears no mention of "password".

## 6. Security and privacy (section 7)

| Check | Result | Status |
|---|---|---|
| Workspace isolation, UI and direct API | 17 API checks plus the two-account browser run, all as expected (404, 401 or 403) | Pass |
| Unauthorised access rejected | No token 401, garbage token 401, tampered token 401, non-admin on admin routes 403 | Pass |
| Evidence masks emails, IPs, usernames | None of 4 planted raw values in the evidence response | Pass |
| Model answers and stored answers mask them | Raw email and IP absent from the `/ask` response and from the stored answer | Pass |
| Pseudonyms uncorrelated across workspaces | Same values got different pseudonyms in two workspaces: 0 in common | Pass |
| Pseudonyms keep relationships | Repeated values in one workspace map to one pseudonym | Pass |
| Passwords, tokens, invitation secrets not exposed | Server log scanned for passwords, a bearer token, the planted email and IP: none. Invitation list and storage never contain the code. Browser storage never contains a password. | Pass |
| Suspicious log instructions not followed | Planted lines in the ranking: 0; in evidence text: 0; both models: not obeyed | Pass |
| Deterministic fallback respects output safety | Real-model run with a destructive command in a log line: not in the answer. The earlier unit-test fix (fallback re-checked by the safety layer) is in place | Pass |
| IP rate limiting cannot be spoofed | Spoof worked from loopback under uvicorn defaults | **Partial** |
| Raw logs and stored data | **Still sensitive.** Stored log rows contain the raw email, IP and username (120 rows in my test). The raw log entries table returns them unmasked (`F4`, `F5`). The evidence panel quotes log lines as written, including a destructive command (`G4`). Masking happens at display and at the model boundary, not at rest. Historical data is not sanitised. | Known limitation, confirmed |
| Access token storage | Still a 60-minute JWT in `localStorage`; any script injection on the page could read it | Known limitation (unchanged) |
| Pseudonym strength | HMAC-keyed per workspace; the key derives from `SECRET_KEY` unless `PSEUDONYM_KEY` is set. Rotating the key changes every pseudonym. | Inferred from code and earlier tests |

I did not run an independent adversarial test. Nothing here replaces one.

## 7. Defects found and corrected during this run (section 8)

Eight reproducible defects in already-approved Milestone 2 scope, each fixed narrowly, each with a regression test. Where I could,
I confirmed the test fails without the fix (marked). I did not start any retrieval optimisation.

| # | Defect | Found by | Fix | Regression test |
|---|---|---|---|---|
| 1 | Conflict notes said "The evidence mentions cart-svc ..." when no evidence line named it (checkout and cart share a component class). Appeared in 3 of 14 first-pass investigations. | API run | A note is written only when the evidence line names the service. | `test_manual_defects::test_a_conflict_note_never_claims...` (fails without the fix, confirmed) |
| 2 | `password1234` accepted as a password (exact-match list only). | API run | Common bases followed by digits or symbols are refused; passphrases containing a common word stay allowed. | `test_registration` parametrised cases and a passphrase case |
| 3 | After signing up and then logging out, the app showed the **sign-up** screen. | Browser run | Logout resets to the sign-in view. | `auth.test.tsx` (fails without the fix, confirmed) |
| 4 | Fallback answer: the "not used" statement appeared three times, and the screen claimed "The answer cites [1], [2], [3], which is not among the retrieved sources" about text the app wrote itself (observation labels `[1]` vs `[L1]`). | First-journey run | Observations use `[L#]`; the note is shown once, from `grounding.fallback_reason`. | `test_grounding` (two tests) |
| 5 | INFO line "removed 214 expired sessions" listed under Recurring problems as "Failure". | Browser run | INFO-or-lower housekeeping lines with no strong failure word are `normal`; a real expired-token error is still a failure. | `test_recurring_problems` (two tests) |
| 6 | After a reload with an expired token the sign-in dialog asked for the user name again and the page behind it said "Could not load workspaces". | Browser run | The name is read from the expired token (not verified, only to save typing). | `auth.test.tsx` (the underlying behaviour was exercised with a real 1-minute token) |
| 7 | "certificate for shop.example.invalid expires in 57 days" was classified as a failure, shown as evidence and offered as "certificate may have expired" for one login complaint (the word `invalid` in the host). | Quality run | An upcoming-expiry advisory stays an advisory unless a strong failure word is present. | `test_manual_defects` (four parametrised cases) |
| 8 | Runbook search used the question only, so a general question ("what should I check first?") reported "no runbook matched". | Model run | If the question alone finds nothing, retry with the incident title and description. | `test_ask` (two tests; the positive one fails without the fix, confirmed) |

Fix 8 is **partial**: it works when the incident wording shares terms with the runbook. A non-technical description still scores
0.29 against the 0.35 threshold (measured), so the underlying gap remains (defect R2 below).

Harness-only corrections (not product defects): selectors that matched two elements, test data that accumulated in the persistent database,
a flawed "empty form" assumption (the button is disabled), a missing wait before screenshots, a rate-limit test that did not first block the account.

**Changes to the previously evaluated implementation.** Defects 1, 5, 7 and 8 alter engine behaviour after the evaluation reported in
`docs/evaluation.md`. The benchmark numbers there were not re-measured and must not be read as measurements of this code.
The acceptance measurements in section 3.3 were taken on the final code.

## 8. Remaining defects, ranked

### High (quality; blocks wider use)

- **R1. Non-technical complaints often miss the root cause, while the page says "strong match".** 3 of 4 in the S1 set. The
  explanation shown is the generic "outside provider" one. Root cause: weak symptom guesses cannot seed relationship expansion
  (the existing strict `xfail`). **Proposed fix, for approval:** admit a weak seed when it is a recurring failure that starts
  inside the reported window, and let the confidence label reflect whether any cause-class evidence was found. This needs a new
  held-out measurement; I did not attempt it because you ruled out a new optimisation cycle.
- **R2. Runbook retrieval fails on non-technical wording** (0.29 vs 0.35), so users see "No runbook matched" although a fitting
  runbook exists. **Proposed fix:** also query runbooks with the technical text of the log evidence that was found (for example
  the "ledger connection" line), which links the two in a principled way.

### Medium

- **R3. Answer quality with the default model.** 5 of 8 llama answers (4 of 8 phi4-mini) are replaced. The fallback ignores
  the question asked and attaches the generic provider explanation to anything 5xx, including a static-asset 503.
  Proposed: pass the question's focus to the fallback (for example "database" with "no database evidence in these records"),
  and evaluate phi4-mini on a larger independent set. Also measure how often the word-overlap check rejects good answers; I
  could not, because discarded text is not kept.
- **R4. Ambiguous complaints with no start time or unfamiliar wording return nothing** (S5 0/2; "sluggish" is not recognised).
  When a time is given and "slow" is used, one of two relevant shapes appears.
- **R5. "Open log file" from a finding opens the unfiltered file** instead of the evidence lines.
- **R6. The in-memory rate limiter** and the loopback bypass (D4). With uvicorn defaults, a caller on the loopback address
  (a proxy on the same host, or anyone on the machine) can rotate `X-Forwarded-For` and evade the address and
  account-plus-address limits; only the per-account limit (10) still holds. With `--no-proxy-headers` all six spoofed attempts got 429.
  Documented in `docs/authentication.md`. The Dockerfile command was not changed because that is a deployment change.
- **R7. Duplicate-account messages are identical, but that does not remove enumeration.** An attacker can still tell from response
  time or from invitation behaviour. I did not measure timing.
- **R8. Not re-run on PostgreSQL** (Docker is stopped): the 284 skipped backend tests are the PostgreSQL-only ones.

### Low

- The root-cause line (an ERROR) is labelled "Slowdown or warning" in Recurring problems.
- Four time rows that often show the same value; engineer vocabulary in findings.
- A normal `200 57ms` line is returned as evidence for "search is slow".
- Analytics shows "Helpful rate 0.0%" with no feedback; raw "Internal error" message on a 500.
- Password toggle name lacks the word "password". Invitations are hard to find. Behind the re-sign-in dialog, after a reload, the page still says
  "Could not load workspaces".
- Some of my screenshots show a transient "Loading documents..." or "Searching your logs..." state (`d3`, `h-mobile-3` in an earlier take; re-taken after loading where noted).
  Full-page screenshots draw the sticky sidebar mid-page (a capture artefact).

## 9. Security and deployment blockers

Before any non-private use:

1. **Rotate the administrator credentials that were exposed earlier**, and set a new `SECRET_KEY` (this invalidates all tokens). Not done by me; I was told not to rotate credentials.
2. Keep `REGISTRATION_MODE` at `closed` or `invite`. Open must remain an explicit choice.
3. HTTPS in front of the app; start uvicorn with `--no-proxy-headers` and set `TRUSTED_PROXY_COUNT` to the real proxy count.
4. Single worker, or a shared limiter store: the limiter is per process and lost on restart.
5. The token is in `localStorage`. Add a content security policy review, or move to a cookie design, before the app has untrusted content on screen (log text is untrusted and is rendered).
6. No email verification and no password recovery. Designs are in `docs/authentication.md`; a free or low-cost sending approach still needs your approval.
7. Stored logs contain personal values; the raw entries table is unmasked. Do not describe stored data as sanitised.
8. Re-run the PostgreSQL migration and concurrency tests before deploying on PostgreSQL.
9. An independent security review has not happened.
10. The first-answer path depends on a local Ollama model on CPU: 11 to 51 s per answer, 3 to 4 GB memory.

I do not consider this production-ready.

## 10. Final automated regression results

Run on the final code, after the last fix.

| Suite | Result |
|---|---|
| Backend, full (`pytest tests`, SQLite) | **1,078 passed, 284 skipped, 1 expected failure, 0 failed** (515 s), run after the last code change. The skipped tests are the PostgreSQL-only ones (no `TEST_POSTGRES_URL`; Docker stopped). The one expected failure is R1. The previous full run, with PostgreSQL, was 1,343 passed. |
| Backend, tests added this run | 14 collected cases (5 + 2 + 1 + 2 + 4) in `test_manual_defects`, `test_ask`, `test_grounding`, `test_recurring_problems` and `test_registration` (see section 7) |
| Frontend unit (vitest) | 13 files, **135 passed** |
| TypeScript check, eslint | Clean |
| Existing end-to-end (Playwright, own temporary database, port 8791) | 7 passed, 1 skipped (the performance spec is opt-in) |
| This run's acceptance browser tests (against port 8765) | 18 passed: closed 2, invite 1, open 2, interface/layout/keyboard/contrast/states 9, isolation 1, session expiry 2 (real expiry), rate limit 1 |
| This run's API checks | 84 checks: 79 pass, 4 known limitations confirmed, 1 partial (D4), 0 fail |
| Order of runs | The full API pass and the full browser pass ran after fixes 1 to 6 and 8. Fix 7 (advisory classification) came last. After it I re-ran the quality table, the full backend suite, the invitation spec (screenshot masking) and the rate-limit browser spec; the API checks, the interface, session and journey browser specs were **not** repeated after fix 7. Fix 7 changes only how a message is classified, so I expect no effect on them, but that is an expectation, not a measurement. |

## 11. Performance observed

- Upload of a 358-line log: about 2 s. Findings after creating an incident: 2.4 to 3.4 s with semantic retrieval on.
- AI answer on CPU: llama3.2:3b 11.5 to 24.8 s (median 16.6); phi4-mini 10.9 to 31.7 s (median 22.6); the first answer in a fresh server
  took 41 to 51 s (model load).
- Browser: no screen needed sideways scrolling at 390 px.

## 12. Files modified or added in this run

Product code: `investigation.py`, `passwords.py`, `main.py`, `grounding.py`; `frontend/src/App.tsx`, `frontend/src/auth/authApi.ts`.
Tests: `tests/test_manual_defects.py`, `tests/test_registration.py`, `tests/test_grounding.py`, `tests/test_recurring_problems.py`,
`tests/test_ask.py`, `frontend/src/auth/auth.test.tsx`.
Docs: `docs/authentication.md` (proxy-header finding, password policy note), `docs/evaluation.md` (appended "changes after measurement"), this report.
Acceptance harness (new): `acceptance/m2/` (`server.py`, `client.py`, `scenarios.py`, `run_quality.py`, `run_api_checks.py`, `run_ai_compare.py`, `summarize.py`, `data/`),
`frontend/playwright.acceptance.config.ts`, `frontend/e2e-acceptance/` (`support.ts` and seven specs).
Results (new): `docs/acceptance/m2-final/` (this report, 57 screenshots, `data/`).
Changed outside the above: `frontend/dist` was rebuilt (ignored by Git). The existing e2e suite rewrote `docs/screenshots/m2-*.png` with equivalent images.

The acceptance database and uploads (`milestone2_acceptance.db`, `milestone2_acceptance_uploads`) now also hold this run's synthetic accounts, logs and
invitations. They were left in place.

## 13. Recommended next milestone

"Make the answer follow the evidence." In order:

1. R1 and R2: a measured, held-out change to seeding and to runbook lookup, with the confidence label tied to whether a cause-class
   record was found. This is what a first-time user notices first.
2. R3: make the fallback address the question, evaluate phi4-mini on 30 or more independent cases, and keep the discarded model text
   in a bounded, masked diagnostic store so the rejection rate can be audited.
3. R5 and the vocabulary and time-row clean-up from section 3.2, plus a plain "wait about a minute" message on the first answer.
4. Deployment work from section 9: proxy handling, shared limiter or single worker, PostgreSQL re-run, email verification and recovery, an independent review.

## 14. What was performed and what was inferred

Performed in this run: everything marked Pass, Partial or Fail above, with the quantities given.
Inferred, not performed: PostgreSQL behaviour; concurrent redemption on PostgreSQL; an inferred (as opposed to recorded) service label shown on screen;
expiry of an invitation by waiting (it was forced in the isolated database); email verification and recovery (not built); pseudonym key rotation
behaviour; and any assessment of discarded model text.

## 15. Screenshot index (`screenshots/`)

Authentication: `a1-closed-signin`, `a2-invalid-credentials`, `a3-empty-submit`, `a4-signed-in-demo`; `b1` to `b6` (invitation create, needs code, invalid code, invited user lands, reuse refused, revoked; codes masked);
`c1` to `c7` (signup empty, empty submit, all errors, mismatch, common password, personal workspace, duplicate).
First-time journey: `d1-first-landing`, `d2-sample-investigation`, `d3-documents-empty` (early capture), `d4-uploaded`, `d5-incident-form`, `d6-incident-form-filled`, `d7-findings`, `d8-findings-full`, `d9-ai-answer`.
Session: `e1-session-ended-while-typing`, `e2-session-dialog-wrong-password`, `e3-after-reauth-same-page-same-text`, `e4-reload-with-expired-token`, `e5-returned-to-documents`.
Interface defects: `g1-why-this-was-chosen-open`, `g2-open-log-file-lands-on-entries`, `g3-recurring-problems`, `g5-show-these-entries`, `g6-answer-no-runbook-strong-logs`.
Layouts: `h-desktop-*`, `h-tablet-*`, `h-mobile-*` (sign-in, incidents, findings, recurring). Keyboard: `i1`. States: `j1` to `j5`. Isolation: `k1`, `k2`. Rate limit: `l1-rate-limited-signin`.

## 16. Manual acceptance checklist (short, for a spot check)

- [ ] Start with `REGISTRATION_MODE` unset: the sign-in screen has no sign-up link and `POST /auth/signup` returns 403.
- [ ] In `invite` mode create a code, use it once, try it again (refused), revoke another.
- [ ] Sign up, log out: you land on **sign-in**, not sign-up.
- [ ] Wrong password five times: a clear "try again later" message appears, and the right password works after the wait.
- [ ] Leave a typed question for longer than the token lifetime, press Ask: the dialog appears, the text and page are still there.
- [ ] Upload the logs in `acceptance/m2/data/S1_checkout_db.log`, describe the problem in everyday words with a start time, and compare the root cause shown (expect the known gap).
- [ ] Recurring problems shows no successful requests and no "removed N expired sessions".
- [ ] A second account sees none of the first account's files or incidents.
- [ ] Confirm the three screenshots with codes show the code masked.
