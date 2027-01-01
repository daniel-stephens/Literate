# Progress

Newest run summary first. The Lead appends a line after every merged PR (AGENTS.md §2, step 7) and writes
an end-of-run summary before stopping (AGENTS.md §9).

## Run summary, session 15 (2026-12-26 to 2026-12-29: head-to-head eval, query help, connectors out, the AWS pilot)

**Merged (44 PRs since #917; the progress PRs #918 and #922 are left out).**
- **The head-to-head eval** (#930 #932 #935 #937 #942 #943 #945 #949 #952 #955): answer keys for three published reviews, the screen and extract modes, repeated runs with each measure's mean and range, and an independent judge with blind rubrics.
- **Query help and Search queries** (#959 #962 #969 #972 #1002 #1006): the agent drafts one query per picked database in that database's syntax; the person runs it, edits it by hand if they want, and imports the export.
- **Connectors out** (#976 #979 #1001 #1007): the search, citation-searching and connector code, its evals and its config are gone from the server and the pages.
- **Own-model server** (#993 #996 #1000): with `LITERATE_SERVER_MODELS=off` a run uses only the review's own model connection, runs are held when there is none, and the pages say who pays.
- **Review progress** (#967 #971): the gates expose their lists, and `GET /projects/{slug}/flow` gives each count from library to report with its ids.
- **The server and the pilot:** a folder-store review imports into Postgres (#982), each feedback note is emailed to the admin (#991), people change their own password (#997), and a phone layout (#983).
- **Fixes, tech debt and smaller features** (#919 #920 #921 #923 #928 #929 #933 #934 #946 #947 #951 #954 #970 #985 #998): among them the chat knows the paper on screen (H5-12, H5-12b), screening agents judge what a study measures (#699), and scoping's corrections that let a draft pass (#559).

**The AWS pilot (2026-12-29).**
- One Lightsail small_3_0 instance; its address is kept with the deploy kit, not in this repository.
- `LITERATE_SERVER_MODELS=off`, so each review runs on its own model connection.
- The feedback email is on.
- NIST testers use it from 2026-12-29.
- Two reviews were imported from the folder store.
- The deploy kit is on the `aws_deployment` branch.

**Open.**
- #978's PlanView clean-up is #1008 (UI lane).
- #1003, the reason a query draft failed (quality lane).
- #1009, tech debt.
- #987, a flaky Synthesis test.

**Eval results.** No `make eval` ran in this period. The head-to-head eval's runs and scores stay in `.run/h2h/`, outside the repository; this record has no figures from them.

**needs-human.** Two-person blind screening between real accounts (#562), which still blocks H12-3. Tester feedback from the NIST pilot, as the orchestrator relays it.

**Next.** The web half of #1003, once #1008 lands; #1009's last item (`LibraryPanel`); then tester feedback first, ahead of the queue.

**Cost.** About **$30.05** of the $100 cap, from the orchestrator's running total. It rose from $21.60 after #922 to $30.05 by #933, in live runs (mostly the head-to-head eval's) whose run-by-run costs were not recorded here, so the rows show the later total from #923 on. No live run since #933.

## The demo rehearsal (2026-12-26, after the freeze)

One live `make eval` on `main` (49a700d2), the owner's rehearsal run: it reached **done** on the nine benchmark papers with every metric at 1.0 (quotes checked, filter agreement and kappa, answers filled), no unfound quote and no unquoted claim, in 352 s for **$0.10**. This is one run on nine papers, against provisional labels and a provisional fixed protocol (as the result file says), so it shows the pipeline runs end to end on real model output, not the agents' accuracy: the run of 2026-12-25 on the same papers had agreement 0.78 and kappa 0.44. Result: `eval/results/2026-12-26-rehearsal-2026-12-26.json`. Run-wide spend is about **$21.60** of the $100 cap. Before it, #919 (a message right after Start scoping reaches the interview), #921 (the paper list in one query) and #920 (the finished interview folded in the chat) merged; #514 was already fixed by #774. `main` is frozen: fixes only until the demo.

## Run summary, session 14g (2026-12-26, morning)

**Merged (13 PRs since #896). H14 is done.**
- **H14-2, a folder per feature:** gather, review with appraisal, and scoping (#892, #894, #913); every feature has its folder.
- **H14-3c, quiet live updates** (#897): a burst of events reloads each page once. With #889's load order (#898, #917), a run's events can no longer leave a page on old data.
- **H14-4, wording and the demo walk:** the facts band in words (#901), fixes from a walk of both journeys at two window sizes and the README's quick start (#905), and the chat after scoping (#908).
- **Focus:** closing a panel whose row left the filtered table focuses the cell shown last (#899).
- **Tests:** #910, #911, #915.

**Learned.** Two PRs that are each green can still break `main` together when one's test reads text the other changes (#897 and #901). Rebase-then-land does not catch it unless the second PR reruns CI on the new base.

**Open.** The quality lane checks and fixes #514, #468 and #548 today. The UI lane walks both journeys once more. Then the freeze, and the rehearsal run on `main`. After the demo: #907 (fold the finished interview), #716, #559, #703, #699, #562.

**needs-human.** Approve what the pages and eval lanes are waiting on. Two-person blind screening between real accounts (#562). The five gaps left out of the mock-up work, still open.

**Cost.** About **$21.50** of the $100 cap. No live call in this period.

## Run summary, session 14f (2026-12-26, night, four lanes and an orchestrator)

**Merged (36 PRs since #838; #840, #800 and #846 merged just before the last summary was written and are recorded here).**
- **H14-3b is done:** long lists draw only the rows near the view (#857, #884). H14-3a was #808.
- **H14-2, the folder moves:** synthesis, project, filter and chat are in (#868, #871, #880, #874); gather and review with appraisal are approved; scoping is last.
- **H14-4, wording and keyboard:** #851, #856, #859, #849 (the chat panel starts hidden on Filter and Review), #843, #854, #872.
- **The mock-up's agent panel** (#839).
- **A bug the demo's journey found:** the Filter header stayed "not started" after the agent screened, when events arrived faster than a status load took (#887, #889). The test was flaky, the bug was real.
- **The pages lane's open PRs and items went to the quality lane** while it waited for approval: #799, #800 (merged), #802, #796 (#886), and #772 with #801 (one PR, #888).
- **Tech debt:** #840, #841, #842, #844, #850, #860, #862 (2,000 verdicts in 0.2 s), #863, #865, #867, #876, #877, #881, #882, #885.

**Learned.** A flaky browser test can be a real bug under load: the trace showed the server was right and the page threw its answers away. Folder moves go one feature at a time, each once no open PR touches its files.

**Open.** UI: #892 and #894 (moves, approved), the status pill in words, then the scoping move. Quality: H14-3c (bursts of events coalesced into one reload) and #890. Pages and eval lanes: waiting for the owner's approval in their windows; the eval lane has #703's repeat runs, #716 and #559.

**needs-human.** Approve what the pages and eval lanes are waiting on. Two-person blind screening (#562). The five gaps left out of the mock-up work.

**Cost.** About **$21.50** of the $100 cap. No live call in this period. The rehearsal run on `main` (about $1 to $2) comes after the last merge.

## Run summary, session 14e (2026-12-25 evening, a new orchestrator)

**The owner made this session the orchestrator.** It gives the lanes their work and reports to the owner. "Upcoming changes backlog" handed over.

**The owner's decisions.**
- Every backlog item is finished before the demo on 2026-12-27; nothing is added after it. The folder moves (H14-2) and H14-3b are in.
- The chat panel starts hidden on Filter and Review.
- One live run on `main` on 2026-12-26, after the freeze, to rehearse the demo (about $1 to $2).
- AGENTS.md §5 says that the cost tracker enforces only a run's own budget (#805 R1-1).

**Merged (16 PRs since #798).**
- **The Ink mock-up:** Scoping with a draft to check (#835).
- **Page code on demand:** each stage's code is fetched the first time the stage is opened (#808, H14-3a).
- **#395 and #415 are done:** MMAT end to end (#806), the earlier judgement beside a new draft (#812, #821), a study with no page text named with what to do (#814), the full-text blind record (#810), and a verdict written after the blind decision logged as shown (#809).
- **Tech debt:** #811, #820, #827, #831, #833, #837, #838.
- **Progress:** #825.

**Moved.** The pages lane is paused by the owner. Its #799, #800 and #802 went to the quality lane, and #772 and #796 follow once #799 lands.

**Open.** Eval (resumed by the owner): the repeat runs that settle #703, approved; then #716 and #559. UI: #839 (the mock-up's agent panel), #842, #843, #793, the chat panel default, H14-4, #807, H14-3b, the folder moves, H14-3c. Quality: #799, #800, #802, #840, #841, #844.

**needs-human.**
- Settled since the last summary: the Claude sign-in that reviews use was renewed and is good to 2027-01-22; the owner does the AWS set-up (region, domain, SSH address) after the backlog, so it is not asked.
- Two-person blind screening (#562).
- The five gaps left out of the mock-up work.

**Cost.** About **$21.50** of the cap, which the owner raised to **$100** on 2026-12-26. No live call in this period. The owner approved the repeat runs that settle #703 (about $15 to $20).

## Run summary, session 14d (2026-12-25 afternoon, four lanes and an orchestrator)

**Merged (25 PRs since the last table row, #748).**
- **H14-1 is done:** the Scoping page's parts are tabs (#777).
- **H14-2:** the last dialogs use Dialog (#757), and the Filter, Full text, Appraisal, Review and Gather pages load with useLoad (#765, #783, #786, #788, #794). `StageView`'s own load of the stage and its draft does not use it yet. The folder moves remain.
- **Log-in limits** are counted per username and address, with a total per username (#709, on the owner's yes). It supersedes the 2026-12-23 decision on a single limit per username. A new setting: `LITERATE_LOGIN_MAX_FAILURES_PER_USERNAME` (default 20).
- **Demo walk-through fixes:** #771, #774, #778, #779, and #792, which fixed `main` after #769.
- **Tech debt:** #754, #752, #759, #764, #767, #769, #782, #785, #789, #797, #798.
- **The run-wide cap for live LLM calls is $50** (#805), raised from $25 by the owner.

**Corrected.** The decision on plain-word queries (#704) and the decision on a person's own queries (#595) were dated 2026-12-26; both are 2026-12-25.

**Open.**
- UI: #808 (page code on demand, H14-3a), #811 (#572), #820, #821 (#395 R1-5, which needs #812). Then H14-2's folder moves, H14-4 and H14-3.
- Pages (paused by the owner): #799 and #800 have changes requested; #802 is in review.
- Quality: #806, #812 and #814 (#395); #809 and #810 (#415). #756 needs a Semantic Scholar API key.
- Head-to-head (paused by the owner): the harness is not yet in the repository (#716).

**needs-human.**
- #703: the screening rule's gain is no larger than the run-to-run spread. Repeats cost about $15 to $20.
- The Claude sign-in that reviews use ends between 2026-12-26 and 2026-12-29 (`claude auth login`).
- Should the chat panel start hidden on Filter and Review?
- Two-person blind screening (#562).
- The AWS region, domain and SSH address.

**Cost.** About **$21.50** of the $50 cap. No lane made a live call in this period. The cost tracker enforces only each run's `LITERATE_BUDGET_USD`; the run-wide total is kept by hand in this file.

## Run summary, session 14c (2026-12-25 day, four lanes in parallel)

**Merged (42 PRs; #682, #690 and #698 also merged after session 14b).**
- **H13 is done**, every item:
  - the progress bar (#682, #706);
  - the protocol page (#702, #731);
  - the metadata view (#717);
  - the evals (H13-13, earlier).
- **H9-1c and H9-1d are done:**
  - Gather leads on to Filter, and the Review table can fill the window (#723);
  - the scoping interview starts itself, restates and asks for a yes, quotes the person, explains its questions and takes edits (#687, #710, #725, #734, #749).
- **H14:**
  - the chat is a right-hand panel on every stage (#693);
  - a data-loading hook (#701, #718);
  - a shared Dialog (#730);
  - component stylesheets (#745).
- **Quality:**
  - the recall-first query agent finds 70% to 99% of a published review's studies, against 9% to 17% before (#683);
  - queries keep to the database's syntax and length (#708, #748);
  - 14 tech-debt items (the pages and UI sessions closed 8 more).
- **Head-to-head session:** synthesis findings with counts (#713).

**Learned.** Shared tables and files are where parallel PRs collide (the routes table in `docs/architecture.md`, the end of `index.css`). A new row goes beside the related row, and a component's CSS goes beside the component. A decision relayed between sessions is not the owner's answer: a security trade-off (#709) waits for the owner.

**Open.**
- UI: #757 (the last dialogs), #765 (Filter on useLoad), H14-1d (#763, the Scoping tabs), the 1280px Send-button fix, then the folder moves, H14-4 and H14-3.
- Pages: #754, the relink count bug, #747, then a demo walk-through.
- Quality: #752, #759, #767, #415, #395.

**Next.** H14-1d, then H14-2's folder moves, H14-4 (wording, including #572), and H14-3.

**needs-human.**
- #709: log-in limits counted per username and address, with a cap per username.
- The Claude sign-in that reviews use ends between 2026-12-26 and 2026-12-29 (`claude auth login`).
- Should the chat panel start hidden on Filter and Review?
- Two-person blind screening (#562).
- The AWS region, domain and SSH address.

**Cost.** About **$21.50** of the $25 cap: the head-to-head session's $21.30, plus about $0.20 for the quality session's query-agent runs. Every lane is told to make no live call without asking. **The next row starts from $21.50**; the rows before #748 keep $21.30 because the quality session's runs were not split by PR.

## Run summary, head-to-head session (2026-12-25, with the owner, beside the four lanes)

**What the owner asked.** Run the app against published reviews in different fields, score it with an
independent judge, and improve it until the scores are high.

**Live spend: about $10.05 in this session, not counted in the figures below. With the project's
running total of $11.24 recorded at the end of session 14b, the total is about $21.30 of the $25 cap:
about $3.70 is left for every session together. The next row of the Merged PRs table starts from
$21.30, not from the $11.24 its last row shows.**

**Findings (5 to 57 papers per review; a first reading, not a measurement).** The headline figures
are one run each on `main` as it was on 2026-12-25 (screening at `db91818`, extraction after #665).
- Three published reviews as answer keys: computing (Mohamed et al., arXiv:2507.03156), health (Mu et al.
  2026) and economics (Croak et al. 2025). `gpt-4.1-mini`, no human help.
- Screening, both stages: 25 of 26 included studies kept; kappa against the review 0.51 (computing) and
  0.55 (economics), where two human screeners reach about 0.77 at full text (Hanegraaf et al. 2024, BMJ
  Open). No kappa for health: only its included papers could be downloaded. The full-text agent alone
  drops only 13 to 21 of 40 excluded papers, over three runs with different prompts.
- Extraction: 60% (computing) and 71% (health) of data elements match the review's table; human
  extractors are at about 85 to 89% (Gartlehner et al., AI-assisted against human-only extraction; a
  single extractor errs on about 15 to 18% of elements). Not run on economics, to keep within the cap.
- Synthesis: an independent judge (a fresh `claude -p`, no tools, both orders, not told which is which)
  preferred the published review's findings on every dimension.
- Two runs of #703's rule, in its first and its reworded form, gave kappa 0.70 and 0.57 on the same
  papers: single runs cannot show a gain of that size.

**Open.**
- #713 (#712): the synthesis states findings with counts and detail, and can make a call per question
  (a switch, off by default). The judge preferred it to the old version on two reviews. In review.
- #703 (#699), `needs-human`: a screening rule (judge what a study measures) whose gain did not hold in
  repeats and which cost recall on the economics review. It needs repeated runs, so more budget.

**Needs the owner.** The spending cap (repeats cost $15 to $20); PDFs of the papers publishers would not
serve to a script; a person's blind ratings of about 30 judged answers; whether to try a stronger model
for full-text screening.

**Next.** #713 through review; the harness into the repository (#716); the lanes' own next items are in
session 14b's summary below.

**Where it is.** The harness, answer keys and results are in `.run/h2h/` of the main checkout
(git-ignored, not yet in the repository); the write-up for the owner is a shared doc.

## Run summary, session 14b (2026-12-25 morning, four sessions in parallel lanes)

**Merged (12 PRs, 10 from the other sessions).**
- **H13-13 is done** (H13-3, H13-7 and H13-8 remain, in the pages session). The replication eval runs on two SYNERGY software-engineering reviews (#671, #688).
- **Quality session:**
  - unfound quotes fell from 26% to 6% (#665);
  - the review cost estimate now matches real runs (#670);
  - tech debt #577, #631, #638 and #649, and the flaky PDF fixture (#674, #676, #684, #686).
- **UI session:** the router is wired in (#664), and the layout frame is in place (#680).
- **Pages session:** the scoping chat starts itself, and the agent checks it understood before asking on (#662, #673).

**Eval findings, for the owner.**
- Replication: on the old query prompt, the drafted queries matched 17% and 9% of the reviews' included studies (#671), and 2% and 7% in #688's run. Screening kept 98% and 89% of them, with 0 papers unjudged.
- The recall-first query prompt (#683, in review) finds 70% to 99% across seeds, at the cost of broader plans. The Lead chose recall over narrowness (issue #678, in #683); the owner can reverse it.

**Learned.** Four sessions on one machine overload it: local e2e times out about one run in two, and Docker ran out of network address pools. CI is the clean run, and each session removes only its own unused networks. A failure must never be counted as a decision: unjudged papers are now reported apart from the papers screening dropped.

**Open.**
- Quality session: #683 (query agent), then over-long queries and older tech debt.
- UI session: #693 (the chat as a right-hand panel), then H14-2.
- Pages session: #687 and #672 (the rest of H9-1d), #682 and #679 (H13-3), #689 (H13-7a).

**Next.** H13-3 (the progress bar), H14-1c2 (the chat panel), H14-2 (the data layer).

**needs-human.**
- The Claude sign-in that reviews use ends between 2026-12-26 and 2026-12-29 (`claude auth login`).
- Should the chat panel start hidden on Filter and Review?
- Two-person blind screening (#562).
- The AWS region, domain and SSH address.

**Cost.** **$11.24** of the $25 cap.

## Run summary, session 14 (2026-12-25, early, with three other sessions)

**Merged (7 PRs, one from the UI session).** H13-13's evals, all but replication:
- `make eval-features`: planted instructions, the model check, the cost estimate (#641, #643).
- `make eval-search`: query help and gap analysis (#646, #648).
- The unsupported-claims rates in `make eval`, and `make eval-pdfs` for scans, two-column pages and tables (#652).

Also a mypy-breaking dependency pinned (#637). From the UI session: H14-1a, the router (#650).

**Eval findings, for the owner.**
- 26% of extraction quotes (12 of 46) were not found in their source, against a 10% mark, so the benchmark run stops at review.
- The review cost estimate is about 3× below the real spend.
- The query agent did not name a perspective that was left out on purpose.
- The model-check eval needs a balanced labelled set.
- The difficult PDFs all read back exactly, with OCR.

**Learned.** A section that can fail should not hide the other sections' results: each eval section now records its own failure. Evals measure what a run reaches, and an unmeasured rate is null, never a pass.

**Open.**
- H13-13d, the replication eval on SYNERGY reviews (#657), in build.
- Four sessions now run in parallel lanes:
  - UI structure: H14-1b on, H14-2, H14-4, H14-3.
  - Pages: H9-1d in three parts (#655), then H13-3, H13-7, H13-8 after H14-1.
  - Quality: the unfound quotes, the review estimate, server tech debt.
  - This one: H13-13, progress, backlog.

**Next.** H13-13d (#657); fixing the unfound quotes and the review estimate (quality session); H14-1b, the fixed layout (UI session).

**needs-human.**
- The owner's call on two-person blind screening (#562).
- The AWS region, domain and SSH address for the Terraform branch.

**Cost.** **$9.47** of the $25 cap ($0.53 this session).

## Run summary, session 13b (2026-12-24 evening)

**Merged (9 PRs).** H13-6 is done: a person's own model connections are chosen for a review and a new model is checked against the person's decisions before switching, on the server and in the web UI (#619, #620, #623, #626, #627). H13-4 is done: attempts branch a project, keep their own records and leave the original unchanged (#630, #633). From the second session: the measured miss rate (#596, #625).

**Learned.** A copied project must not carry another person's model connection: each copy would spend the review's budget again on their key. When a branch grows past ~600 lines, splitting it at the core/routes/screens boundaries gives PRs that review in one or two rounds.

**Open.** H14-1a, routes (#589), in the UI session. Tech debt #615, #621, #631, #634, #638, #639 and earlier ones.

**Next.** H13-13 (the replication and planted-instructions evals), H13-3 and H13-7/8 (with the UI session), the tech debt. **needs-human:** the owner's call on two-person blind screening (#562); the AWS region, domain and SSH address for the Terraform branch.

**Cost.** No live LLM calls; **$8.94** of the $25 cap.

## Run summary, session 13 (2026-12-24, with the owner and two other sessions)

**Merged (14 PRs).** The feedback button and its admin page (#583, #590). Cost estimates before each run, with budget warnings during it (#602, #603). A person's own model connections, keys encrypted at rest, and projects that run on them, with the server refusing addresses inside its network (#610, #614). From the second session: searching with query and keyword help (#585, #591, #597, #600), quote and claim checks in the report (#587), and an independent gap analysis (#606, #611, #613).

**Learned.** Server tests share one database, and accounts outlive a test: a fixture that creates an account must delete it first. CI caught this when the local runs of single files did not.

**Open.** H13-6b, checking a new model against the person's decisions (#616), in build. H13-9a, the miss rate (#596), and H14-1a, routes (#589), in other sessions. Tech debt #615 and earlier.

**Next.** H13-6b, then H13-6c (the connection screens), H13-4 (attempts), H13-3 (progress). **needs-human:** the owner's call on two-person blind screening (#562); the AWS region, domain and SSH address for the Terraform branch.

**Cost.** No live LLM calls; **$8.94** of the $25 cap.

## Run summary, session 12 (2026-12-23, with the owner and a second session)

**Merged (18 PRs).** Accounts and security for the pilot (H12): login limits and upload limits (#544); project members and roles with a members panel (#545, #555, #556); a who-did-what record and a page saying where papers are sent (#553, #557); the logged-in account is who did it, with no name box (#566); an admin page at `/admin` for users, members, the activity record and lock-outs (#574). The second session finished H9-1b (#543, #547), H10-7 (#552), H10-8 (#560), H11-4 (#563), H13-11 (#568, #570, #579) and H13-12 (#565). Review tooling: concurrent reviews no longer share a test database (#576). H12-4's encrypted API keys moved to H13-6, since no per-user key is stored until users bring their own models (#540).

**Learned.** Two reviews running `make check` at once shared one Postgres container (every checkout was named `checkout`) and failed each other; reviews now default to CI's checks, and local checks get their own project. A CI job added while a PR is open (H11-4's image e2e) can fail that PR for a reason outside its diff: here the second e2e account.

**Open.** H12-5b, the feedback button (#580), in build. H12-3b, two people screening blind against each other (#562), waits for the owner's answers. Tech debt #546, #558, #572, #577 and earlier ones.

**Next.** H12-5b; then H13 (search with query help, gap analysis, progress, budget). **needs-human:** the owner's call on two-person blind screening (pilot or after; hidden per paper or per set; who settles disagreements) and on the Terraform branch (region, domain, SSH address). The owner needs an AWS server, a domain, an S3 bucket and the NIST data policy text before the pilot.

**Cost.** No live LLM calls; **$8.94** of the $25 cap.

## Run summary, session 11 (2026-12-22 evening to 2026-12-23, with the owner and a second session)

**Merged (8 PRs).** Django serves the web UI and FastAPI is gone (#521, #525, #529). Logins: every API route needs a session, accounts are made with `python -m literate_server adduser`, and the browser tests log in (#533). `docs/DEPLOY.md` updated to match. A second session built the deploy kit: staging and production compose files with Caddy (#522), backups to S3 with a tested restore (#527) and `docs/DEPLOY.md` (#536), plus typing in a missing abstract (#524).

**Learned.** Two sessions can work in parallel without overlap when each owns whole backlog items and checks GitHub before starting one. A PR whose commits arrive through another PR is marked merged by GitHub.

**Open.** Bugs #468, #514; tech debt #471, #482, #489, #507, #513, #532, #537.

**Next.** H12-4 (security: login limits, upload limits, encrypted keys, where papers go), H12-2 (project members and roles), H11-4 (CI builds the image). Then H13. **needs-human:** none. The owner needs an AWS server (~4 GB), a domain and an S3 bucket before the pilot.

**Cost.** No live LLM calls; **$8.94** of the $25 cap.

## Run summary, session 10 (2026-12-22, with the owner)

**Merged (13 PRs).** Every API route group is on Django (H10-4a–h: #486, #488, #499–#506). Jobs run by name through one registry (#510) and, on Django, in a Celery worker with their state in Postgres (#512). A run cut off by a restart, a dead pool process or a database outage is recorded failed with a reason and can run again. The web image runs two processes. `make e2e` now also walks a whole systematic review to the PRISMA 2020 downloads (#515).

**Learned.** GitHub Actions stopped starting jobs for a day (billing). #503 was merged on local checks with a note; after that, nothing merged without CI until the owner fixed billing. Squash-merging a PR that another branch stacks on causes add/add conflicts on that branch; resolve by taking the stacked branch's side. Merging `main` after an approval always means one more review.

**Open.** H10-6 (Django serves the UI, FastAPI removed, keys into Docker): builder at work. A second session owns H9-1a, H9-1b and H11-1 (#516). Bugs #468, #514; tech debt #471, #482, #489, #507, #513.

**Next.** H10-6, then H10-7 and H10-8; H12-1 (logins) before anyone outside hosts it. **needs-human:** none. The owner still has to decide on EC2 size, domain and S3 bucket before deploying.

**Cost.** No live LLM calls; **$8.94** of the $25 cap.

## Run summary, session 9 (2026-12-21, with the owner)

**What the owner asked.** Turn Literate into a hosted product: Django + Postgres, Docker, one server with
dev, staging and production (owner deploys to AWS by hand); act on the researchers' feedback; add the
quality work and evals. The plan became SPEC §3.10 and backlog H9–H14 (#460). Folder projects are not
imported; the CLI stays.

**Merged (11 PRs).**
- #460 H9-0: SPEC for the server, backlog H9–H14, `docs/backlog.yaml`.
- #464 H9-4: the work loop without its bottlenecks (note files, CI as the gate, `scripts/land.sh`, the
  80-line rule after approval, contract-first).
- #465 H9-2: counts agree everywhere (PRISMA, methods, tables).
- #466 H9-3: browser tests of a scoping review on the scripted fake runtime (`make e2e`, CI job).
- #470 H10-1: Django skeleton, Dockerfile, `compose.dev.yaml`, Postgres in `make check` and CI.
- #473, #474 H10-0: the `Store` contract, the table outline (`docs/port/models.md`), the route table (89
  routes in groups H10-4a–h).
- #476, #477 H10-2: every caller uses `Store`; one store suite any store must pass.
- #479, #480 H10-3: `PostgresStore` passes the whole suite; append-only enforced by a database trigger;
  gap-free numbering under concurrent writers (advisory lock, tested); bytes content-addressed and
  hash-checked; NUL stripped at ingest and refused by the store.

**Learned.** Stacked PRs and merges of `main` after approval count against the 80-line rule, so they get
one more review; `land.sh` refuses them as designed. Reviews found real defects each time (a lost
unsafe-id test, a withdrawn attachment on a failed replace, damaged blobs not repaired).

**Open.** H10-4a (#483, builder at work): one API test suite for both servers and the first route group.
H9-3b (#467), bug #468, tech debt #471 and #482. **Needs the owner:** skipping calibration and removing
the Project page (from the `gather-upload-workspace` commit); EC2 size, domain and S3 bucket before deploy.

**Next.** H10-4a (#483, then H10-4b–h in parallel), H10-5 (Celery jobs), H10-6 (Django serves the UI; e2e on Django). **needs-human:** none.

**Cost.** No live LLM calls; **$8.94** of the $25 cap.

## Run summary, session 8 (2026-12-21, with the owner)

**What the owner asked.** Tidy up the many `Literate-*` folders on the Desktop and make sure all
relevant work is connected to `main` or merged.

**Done.** Removed 28 stale worktrees (26 `Literate-h8-*` from session 7, `Literate-test` and
`Literate-h8-e2e`, all merged or with no changes) and `Literate-demo` (only demo output).
Deleted `H5-review-by-paper`: its Review workspace (#306) shipped as H5-10b (#380). Finished H5-18,
which session 7's wrap-up left as two committed branches with no PRs: merged #455 (H5-18a) and #456
(H5-18b), and deferred one nit to #457. `gh` had been switched to another account, so the remote looked
missing; it works again as `daniel-stephens`.

**Needs the owner.** The owner's uncommitted scoping and UI work in the main folder (57 files changed, based on
`main` as of 2026-11-24) is pushed as the unmerged backup branch `gather-upload-workspace` (4fb24aa).
Its CHANGELOG lists about 16 changes not on `main` (interview check-ins and edits, protocol panel, Skip
calibration, typed abstracts, no Project page and others). It also has its own export viewer, which
overlaps H5-18. It needs splitting into PRs of about 600 lines, rebased on three weeks of `main`.

**Cost.** No live LLM calls; **$8.94** of the $25 cap.

## Run summary, session 7 (2026-12-13, with the owner)

**What the owner asked.** A systematic literature review pipeline "built today" for testing this evening,
"everything needs a good provable reason and a solid why", using several agent sessions in parallel; then
"start the systematic review pipeline as I work on the scoping review."

**How.** A contract PR (#389) first, after an independent methodological review of the draft issues
against PRISMA 2020, PRISMA-S, MECIR and the 2025 joint AI position statement; then up to 5 builders in
parallel on separate worktrees, each PR reviewed by `scripts/review.sh` and merged serially by the Lead.
Field assumptions (computing and AI; PRISMA 2020 + PRISMA-S with SEGRESS adaptations; SE quality criteria
after Dybå & Dingsøyr 2008; certainty adapted from GRADE; the person is the adjudicator) are in DECISIONS.

**Merged: 26 H8 PRs** (#389 to #446) closing H8-0 to H8-8 (#381 to #388) and the fixes H8-9 to H8-15
(#426 to #430, #442, #443). The owner merged #410, #413, #416, #421 and #425 in parallel; their rows
belong to the owner's own sessions.
- Import of database exports (RIS, MEDLINE, BibTeX, CSV) as search records (#396, #401).
- Two screening phases; reports not retrieved and reports linked to studies (#393, #400, #402, #403).
- Blind screening with adjudication, agreement, kappa and the agent's recall per phase (#408, #422).
- Appraisal per study, every judgement quoted and confirmed by a person (#392, #399, #433, #440, #445).
- A synthesis plan approved before synthesis; certainty per outcome adapted from GRADE (#407, #409, #423, #446).
- PRISMA 2020 flow and checklist (#390, #394); methods section and data bundle from the log (#391).

**Live end-to-end runs.** Run 1 ($1.49) reached the exports only with workarounds and found 9 bugs; all
blocking ones were fixed (#432 to #440). Run 2 ($0.40), from the README on `main`, worked through every step;
it found the plan and certainty agents failing without a steer (fixed in #446, 4 of 4 live runs succeeded
after) and appraisal approvable half done (fixed in #445).

**Cost.** **$8.94** of the $25 cap.

**Needs the owner.**
- Test the import parsers with real database exports: the fixtures follow the documented formats only.
- The appraisal tool and certainty wording are software-engineering ones; say if another field needs its own.
- Rebase the scoping work: `GatherPage.tsx` gains a 7-line Import mount (#401); `StageView.tsx`, `api.ts`
  and `index.css` gained lines.

**Next.** The H8 backlog in SPEC §7 is done. First, the owner's evening test and anything it finds. Then
the review stage's active learning, if the owner wants it before the hand-over (see session 6). Then the
tech debt from today: #395, #397, #398, #414, #415, #419, #420, #431, #435, #439, #441, #444,
#447, #448.

## Run summary, session 6 (2026-11-24, with the owner)

**What the owner asked.** "I need to give my work to a researcher … I do not know how good this
version is", then "I want the scoping pipeline to complete", "the paper gathering should be manual
only at the moment … disconnect the connectors", "lets tackle these gaps one at a time", and "and
active learning? For filtering and the review?"

**Merged: 16 PRs**, each independently reviewed (#346 to #376). They build on H3-4a1 and H3-4a2
(#343, #344, merged on 2026-11-18 after session 5's summary; their rows are now in the archive).
- Gathering is upload-only: `LITERATE_SEARCH` off by default, connectors never built (#346, #348).
- Screening never fails as a whole for a few papers the model cannot screen; they go to a person (#350).
- Try the draft criteria on your own papers before approving scoping (#352, #354).
- Screening's active learning, end to end: on the guide record and notes of #343 and #344, the guide agent
  and its rules citing papers (#356), notes and the
  guide on the Filter page (#358), learning rounds of 5 papers (#360, #362, #364), the blind check of 10
  papers with kappa ≥ 0.7 and its three choices (#366, #368, #370), learning from overturns and re-screening
  on request (#372, #374).
- The README opens with a quick start for researchers (#376).

**Cost.** No live LLM calls this session; **$7.05** of the $25 cap.

**Needs the owner.**
- **PR #313 (H5-10, the Review workspace)** is `needs-human` since 2026-11-05: its round-3 fixes were never
  reviewed and a rebase broke its CSS. Close and rebuild on today's code, or decide it by hand.
- **The review stage's active learning** (an extraction guide, active review calibration, a blind check,
  learning from corrections; about 8 to 10 PRs) was proposed; the owner has not yet said whether it comes
  before the hand-over. It is not in SPEC §7 yet.
- *Corpus Generation* (scoping, at `filter`): its library is mostly off-topic PubMed results and its I2
  criterion works against the review. With the new trust gate it will need 10 blind check labels before the
  agent screens on.

**Next.** The owner's two decisions above; then #324, #243 and the rest of the tech-debt list.

## Run summary, session 5 (2026-11-18, with the owner)

**What the owner asked.** "Let's work on the synthesis page and the insights. It does not look good.
I do not need to use the terminal." For Insights the owner chose a PRISMA-style flow above a tidy grid.

**Merged: 5 PRs.** #331 (H5-13) synthesis runs and is signed off from the web; #334 and #337 (H5-14)
the report reads as a document, each citation opening the paper's quotes beside the text; #336
(H5-15) Insights as a PRISMA flow; #340 fixed a test that turned `main` red after #337. SPEC §7 gains
H5-13 to H5-15.

**Cost.** No live LLM calls; **$7.05** of the $25 cap.

**For the owner.** The *try 1* report (v1) was written before the review stage was sent back on 2026-11-18; press
**Write a new report** on its Synthesis page for a current one (a live call).

**Next.** #324, #243, #260, then the rest of the tech-debt list; #313 (H5-10) still needs a decision.

## Run summary, session 4 (2026-11-03 to 2026-11-05, with the owner)

**What the owner asked.** "We have work to do": finish writing the protocol with a form (H1-12), then
the search-strategy appendix (H4-7) and the PRISMA-ScR checklist (H4-8). Also: "when I select the
checkbox, it should automatically appear at the text input before save decision" (#301).

**Merged by this session: 14 PRs** (#292, #296, #297, #298, #302, #312, #318, #319, #321, and the five below). A
parallel session merged #304 (H5-8) and #310 (H5-9) on 2026-11-05. All of these but the progress PR #321 have rows below.

**Needs a person.** The owner's Corpus Generation project is missing `searches/plan.v001.yaml`; the
appendix and the PRISMA counts fall back to the recorded runs, but the plan's concepts and seed check
are lost unless a copy exists. Its calibration is labelled: on a copy the checklist shows 85%
agreement and Cohen's kappa -0.07 on 20 papers, worth a look before trusting the agent's screening.

**Cost.** No live LLM calls this session; **$7.05** of the $25 cap as last recorded.

**Then, the same day:** tech debt #320, #300, #263, #268 and #327 (#322, #323, #325, #326, #328). Open follow-ups: #324.

**Next.** #243, #260, #324, then the rest of the tech-debt list.

## Run summary, session 3 (2026-11-02, with the owner)

**What the owner asked.** "Start the app with ui-preview. Then let's continue with building … At
least complete the scoping end to end. No databases at the moment, everything is stored on disc.
Use my corpus generation as sample", then "keep going". The owner's *Corpus Generation* review is
at `~/Literate-projects/corpus-generation` (rescued on 2026-10-26; a backup of it was taken on
2026-11-02 at `~/Literate-projects/_backup-corpus-generation-2026-11-02.tgz`). The app serves that
folder (`LITERATE_PROJECTS_DIR=~/Literate-projects make web`).

**What walking it end to end found.** Filter waits for the owner: the 20-paper calibration needs a
person's labels before the agent screens (by design, rule 5). Its library is mostly off-topic:
the plan's full arXiv run failed on a 429 and 100 of its 111 papers are PubMed results on
microbial contamination and narrative neuroscience. The live eval then went further than ever:
for the first time a run passed the review gate, then synthesis ran, was signed off and every
export was written.

**Merged this session: 6 PRs.**
- #278 H6-17: arXiv requests spaced by 3 s, a 429 retried for about 45 s
- #280 H6-18: one repair run for a quote that was not found or on the wrong page
- #282 H4-6: the screening record and the charting table as CSV
- #284 H6-19: the synthesis schema follows the protocol; its checks give correction turns; 6 turns
- #286 H5-7: the web UI's Reports panel exports and downloads every report file
- #288 H6-20: paper ids in the report's prose become citations and count as cited

**Eval (SPEC §6), gpt-4o-mini, fixed protocol.** 3 live runs and one synthesis re-run today, $0.41; **$7.05** of the $25 cap.

| Metric | Before H6-18 (e2e) | After H6-18 (repair) | After H6-19 (synth) |
|---|---|---|---|
| Reached | review (`not_found`, 3 papers) | synthesis (failed: `research_questions` item) | review (`not_found`, 1 paper) |
| Quote-check rate (≥ 0.9) | 0.85 (21/20/4/3) | **1.00** (25/21/0/0) | **0.94** (20/24/2/1) |
| Filter agreement / kappa | 0.89 / 0.61 | 0.89 / 0.61 | 1.00 / 1.00 |
| Answers filled | 1.00 | 0.96 | 0.98 |
| Cost | $0.14 | $0.15 | $0.12 |

The "repair" project's synthesis was then run again after H6-19 (`literate run … synthesis`): it
submitted, was signed off as `auto` (as the eval approves), and the six exports and the report were
written, the whole pipeline live. That report cited papers only as raw ids in its prose, which
H6-20 fixed.

**Left for a person.**
- *Corpus Generation*: label the 20 calibration papers on the Filter page; or, since most of the
  library is off-topic, go back to Gather and run the searches again (arXiv now gets past a 429).
  The protocol predates research questions and has odd criteria (I2 "do not include a
  who-was-told ledger"); amending it is the owner's call.
- `.run/STOP` still holds the 2026-10-20 reason.

**Next three items.** H4-7 a search-strategy appendix (queries, databases, dates, counts); H4-8 a
PRISMA-ScR checklist; then the open tech debt (#263, #268, #260 and older).

## Run summary, session 2 (2026-10-20 12:21Z to 2026-10-20 16:38Z)

**Why the run stops.** Every backlog item in SPEC §7 is merged except H5-2 and H5-3 (the web UI
screens). The owner is still building those in the main checkout: uncommitted changes to
`web/src/*` (now also `api.ts` and a new `stages.ts`) and `stages/scoping.py`. The session started
when the owner fixed the OpenAI key, which unblocked the live evaluation (#106). The rest of the
session followed what that evaluation found (backlog H6).

**Merged this session: 21 PRs.**
- #134 H4-5c: first live eval; it stopped at the review gate; causes became backlog H6
- #136 H6-1a: a rejected submission gets correction turns in every runtime
- #138 H6-2: the quote check drops framing ellipses and ignores spaces
- #141 H6-3: ingestion keeps kerned words apart and reads two-column pages by column
- #142 H6-1b: a stage's own output rules are checked by the runtime (review categories, quotes, pages)
- #144 H6-4: rotated arXiv stamps read in order; the year from the paper's own date; unknown facts are `unclear`
- #147 H6-5: scoping drafts no placeholder criteria
- #148 H6-6: re-runs with gpt-4o-mini and gpt-4.1
- #150 H6-7: the model is told its last turn; the filter allows 8 turns
- #152 H6-8: review guidance for `Other` and page numbers
- #154 H6-9: the eval screens and reviews against a fixed, provisional `eval/protocol.yaml`
- #156 H6-10: re-runs on the fixed protocol
- #158 H6-11: elided quotes checked fragment by fragment
- #160 H6-12: exclusion verdicts spelled out for the filter agent
- #163 H6-13: re-runs; gpt-4o-mini meets the quote-check target for the first time
- #165 H6-14: the quote check ignores intra-word hyphens and keeps signs
- #167 H6-15: a quote around a caption matches as gapped verbatim pieces
- #169 TD-8: filter prompt and test tidy-ups
- #170 TD-9: a footnote number never bridges a gap
- #172 H6-16: re-runs; every remaining `not_found` classified; real timestamps and missing PROGRESS rows restored
- (this PR) the summary

**Left for a person.** No PR is `needs-human` and no issue is open.

**Eval (SPEC §6).** 9 live runs, **$6.64** of the $25 cap. Since H6-9, every run (runs 4 to 9)
stops at the designed gate, where `auto` may not approve a quote that was not found; run 1 stopped
on `invalid_output` calibration answers and run 3 (gpt-4.1) on the filter's turn limit:

| Metric | First run (gpt-4o-mini) | Best gpt-4o-mini | Latest gpt-4.1 (run 9) |
|---|---|---|---|
| Quote-check rate (target ≥ 0.9) | 0.33 | 0.91 (run 6; run 8: 0.81) | 0.87 |
| Filter agreement / kappa | 0.56 / 0.20 | 0.89 / 0.61 | 1.00 / 1.00 |
| Answers filled | 0.225 | 0.98 | 0.96 |
| Cost per run | $0.09 | $0.10 to $0.14 | $1.96 |

Rates move by about 0.1 between runs of the same model (about 47 quotes and 9 papers per run). The
labels and the protocol are provisional stand-ins written by the Lead.

**Next three backlog items.**
1. H5-2: the stage view and chat panel for every stage (the owner's work in progress).
2. H5-3: the paper table and answer grid, with the PDF viewer jumping to the quoted page (the owner's).
3. A person's labels (`eval/labels/filter.yaml`) and protocol (`eval/protocol.yaml`) in place of the
   provisional ones, on a larger set, so agreement and kappa mean something (not yet a backlog item).

**Look at first.**
- The main checkout is at `79d23ea`, 36 commits behind `main` once this PR merges. Rebase the uncommitted UI work onto
  `main` before committing. `stages/scoping.py` changed upstream (H6-5: the prompt and the
  `build_task` call), next to the owner's edit in `run_scoping`.
- The eval results in `eval/results/2026-10-20-*` and the classification of every remaining failed
  quote are in the Lead notes below. Three are extraction artefacts that are deliberately left for
  a person (a superscript footnote digit, a quote continuing past table body, a moved date token).
- The Codex CLI is still not installed, so `claude -p` reviewed every PR. Installing Codex would give
  the cross-tool review AGENTS.md §1 prefers.

## Run summary, 2026-10-19 to 2026-10-20 05:56Z (session 1)

**Why the run stopped.** Every backlog item in SPEC §7 is merged except three:
- **H5-2 and H5-3 (the web UI screens).** The owner is building these in the main checkout. Their uncommitted changes are in `web/src/App.tsx`, `StageView.tsx`, `ChatPanel.tsx`, `ProtocolDocument.tsx` and `protocolView.ts`, plus `stages/scoping.py`. Building the same screens in a worktree would collide with that work.
- **H4-5c (#106), the live evaluation.** It needs a valid OpenAI key.

All tech-debt issues are closed.

**Merged this run: 65 PRs.** One line each:
- #2 H0-1: Repo scaffold, Makefile, lint/type/test config, CI
- #4 H0-2: ProjectStore with folder layout, versioned documents, append-only logs, atomic writes
- #7 H0-3: Stage machine with checkpoints, approve/send-back, auto-approve mode, persistence and resume
- #9 H0-4: Runtime interface, fake runtime, cost tracker and budget
- #11 H0-5: openai runtime adapter with tool-use loop, retries, usage and cost
- #13 H0-6a: Tool registry with per-checkpoint allowlists and audited tool calls
- #15 H0-6b: Read tools (brief, protocol, papers, pages, BM25 page search)
- #17 H0-7: Settings bundles for scoping, systematic and rapid; validation; wired into the project store
- #19 H0-8: CLI skeleton: new, status, approve, send-back, show
- #21 chore: lower token use in the build and review loop
- #24 feat(core,stages): project brief, ProjectFlow with brief updates on approval, build_task for agent calls
- #26 chore(review): run make check in review.sh and pass the log to the reviewer (#25)
- #28 feat(core): protocol document with YAML form, scoping output schema, question-list import and merge (#23)
- #30 feat(stages): scoping agent drafts the protocol; approving scoping adopts it (#27)
- #32 feat(cli): literate run scoping and literate edit scoping (#29)
- #35 feat(stages,cli): project chat that answers and proposes stage actions; shared agent-run helpers (#31)
- #37 feat(ingest): page-numbered PDF extraction, heuristic metadata and ingest_file (#33)
- #39 chore: scoping API and web UI ahead of H2
- #40 feat(ingest,cli): background ingestion jobs and literate upload driving gather.upload (#36)
- #43 feat(api): scoping API with projects, drafts, approve/send-back/edit, chat history and SSE events; literate serve (#42)
- #45 feat(api): run scoping as a background job, job status, chat (#44)
- #48 feat(web): scoping web UI scaffold, API client and stage view with Approve / Send back / Edit; web checks in make check and CI (#46)
- #51 feat(web,api): chat panel, run scoping button with job polling, live updates; job route waits for writes; Node engines (#49)
- #52 feat(connectors): connector interface, HTTP client with retries, arXiv and PubMed clients with recorded fixtures (#41)
- #54 feat(connectors): OpenAlex, Semantic Scholar and Crossref connectors (#53)
- #56 H5-4: anthropic runtime adapter, tested with recorded fixtures
- #57 feat(connectors): IEEE Xplore and Scopus connectors; ACM reported unavailable (#55)
- #59 feat(tools,connectors): search_database pilot tool and total hit counts (#58)
- #62 H4-4a: BibTeX and CSV export of paper records
- #63 feat(stages): query agent and checked query plan (#61)
- #65 feat(core,stages,cli): approve queries, run them, approve results (#64)
- #68 feat(core): deduplicate approved search results; PRISMA identification counts (#66)
- #70 feat(connectors,tools): references and citations; fetch_references / fetch_citations (#67)
- #72 feat(stages): snowball step: candidates from citation lookups, agent selection (#71)
- #74 feat(core,cli): approving gather.snowball merges the selection; citation-searching counts; CLI (#73)
- #77 feat(core,stages): screening checklist and the filter agent for one paper (#75)
- #78 feat(stages,cli): filter run over the library, submission, run/show filter (#76)
- #81 feat(core,cli): people's screening decisions and literate decide (#79)
- #83 feat(core,cli): calibration sample, agreement and Cohen's kappa (#80)
- #84 feat(core,stages,cli): filtering begins with a calibration; approval requires the bundle's human checks (#82)
- #86 feat(core,cli): shared decision record, bulk confirm and the manual filter path (#85)
- #88 feat(core): quote check against the paper's pages (#87)
- #90 feat(core,stages): the review agent answers one paper with quotes and pages (#89)
- #92 feat(stages,cli): review run over the included papers, submission, run/show review (#91)
- #94 feat(core,cli): people's answers (verify, edit, answer) and review notes (#93)
- #96 feat(core,stages,cli): review calibration, approval gate on failed quotes, manual review path (#95)
- #98 feat(core,export): synthesis document, citation checks and the report (#97)
- #100 feat(stages,cli): synthesis agent run, report versions, run/show synthesis (#99)
- #102 feat(core,export,cli): PRISMA counts and diagram, literate export, export on sign-off (#101)
- #104 feat(eval,cli): evaluation harness and metrics, literate eval, make eval (#103)
- #107 feat(eval,runtime): provisional labels, make eval reads .env, keys redacted from runtime errors, first live run (#105)
- #109 refactor(core,cli,api): shared checkpoint views for the CLI and the API (#108)
- #111 feat(api,stages): run routes for every agent checkpoint, approve-queries (#110)
- #113 feat(api,ingest): routes for the person's operations (#112)
- #115 docs: README quick start, extending guide, architecture map (#114)
- #117 feat(runtime): MCP server exposing a checkpoint's stage tools (#116)
- #119 feat(runtime): claude_agent_sdk runtime adapter (#118)
- #121 feat(runtime): codex runtime adapter (#120)
- #123 fix(runtime): codex timeout cost, process-group kill, max_turns (#122)
- #125 fix(runtime): codex runner drain bound, group kill on every exit, turn measure (#124)
- #126 fix(core): ProjectStore hardening from PR #4 round 3 (#5)
- #127 fix(core,cli): names that differ only in case (#34)
- #128 fix(core,api): job ids unique across restarts; a stage per job (#47)
- #130 fix(runtime): kill the codex leader directly on a timeout (#129)
- #131 feat(core,cli): retry failed merges; arXiv DOI matching (#69)

**Left for a person.**
- **#106 (`needs-human`): the OpenAI key in `.env` is rejected with a 401.** Its echo starts `ssk-`, so it probably has a stray leading `s`.
  - Fix the key, and consider rotating it: a masked fragment of it appeared in one unpublished result file, deleted before any push.
  - Then run `make eval`. The eval reads `.env` and is capped by `LITERATE_BUDGET_USD`.
- **No PR is left `needs-human`.**

**Eval and cost.** No eval result yet: both live attempts were refused at the first call. Live LLM spend: **$0.00** of the $25 cap.

**Next three backlog items.**
1. H5-2: the stage view and chat panel for every stage. The owner's work is in progress, and the API serves every checkpoint view (`GET /projects/{slug}/checkpoints/{checkpoint}`).
2. H5-3: the paper table and answer grid, with the PDF viewer jumping to the quoted page.
3. H4-5c (#106): the live evaluation once the key works. It is also the first live check of the `claude_agent_sdk` and `codex` adapters' assumptions: the SDK's streaming input, Codex's `exec` flags, its event shapes and its turn measure (DECISIONS rows dated 2026-10-20).

**Look at first in the morning.**
- The `.env` key (#106).
- The main checkout's uncommitted UI edits may conflict with #109, which changed `web/src/StageView.tsx` to read the shared checkpoint views. Rebase them onto `main` before committing.
- `scripts/review.sh` used `claude -p` as the reviewer all night, because the Codex CLI is not installed. Installing Codex would give the cross-tool review AGENTS.md §1 prefers.

## Merged PRs

Older rows: `docs/progress-archive.md`.

| When | Issue | PR | Review rounds | Notes | Cost so far (USD) |
|---|---|---|---|---|---|
| 2026-12-28 23:55Z | #973 chore | #976 | 2 | Connectors out, part 1: the search and citation-searching steps go; people run the queries themselves and import the exports. | 30.05 |
| 2026-12-29 01:55Z | #984 bug | #985 | 1 | Scrolling far in a long list no longer throws the page to its end. | 30.05 |
| 2026-12-29 01:57Z | #980 feature | #982 | 3 | A review in the folder store can be imported into the server's Postgres store. | 30.05 |
| 2026-12-29 02:32Z | #989 feature | #991 | 1 | Each feedback note is emailed to the admin. | 30.05 |
| 2026-12-29 02:48Z | #981 feature | #983 | 2 | A phone layout for the header, the home page and the review's frame. | 30.05 |
| 2026-12-29 03:00Z | #974 chore | #979 | 4 | Connectors out, part 2: the connector package, its evals and config go. The fourth round was a re-check before merge. | 30.05 |
| 2026-12-29 04:02Z | #994 feature | #997 | 1 | People change their own password; their other sessions end. | 30.05 |
| 2026-12-29 04:30Z | #995 feature | #996 | 2 | Agent runs are held, and say why, when a review has no model connection. | 30.05 |
| 2026-12-29 04:30Z | #990 feature | #993 | 2 | With `LITERATE_SERVER_MODELS=off`, agent runs use only the review's own model connection. | 30.05 |
| 2026-12-29 04:59Z | #986 tech debt | #998 | 1 | While a job runs, a page asks for one refresh at a time. | 30.05 |
| 2026-12-29 05:13Z | #999 feature | #1000 | 1 | On an own-model server, the model bar, data use and members say who pays. | 30.05 |
| 2026-12-29 06:12Z | #963 feature | #1002 | 2 | Gather's Search queries panel: the agent drafts a query for each picked database, for the person to run. | 30.05 |
| 2026-12-29 06:18Z | #978 chore | #1001 | 2 | Connectors out, part 3: no database connection, connector check or pilot count on any page. | 30.05 |
| 2026-12-29 06:44Z | #1004 feature | #1006 | 1 | The search queries can be edited by hand and saved as the next version. | 30.05 |
| 2026-12-29 07:08Z | #1005 chore | #1007 | 1 | Connectors out, part 4: Gather's search, snowball and databases steps go. | 30.05 |

## Lead notes

- 2026-10-20 16:24Z: **Live eval after H6-14, H6-15 and TD-9 (#171).** Both models, fixed protocol,
  `main` at `75e712c` (`eval/results/2026-10-20-eval-benchmarks-20261020-r8-mini.json`, `-r9-gpt41.json`):

  | Metric (SPEC §6) | Run 6, mini (#162) | Run 8, mini | Run 7, gpt-4.1 (#162) | Run 9, gpt-4.1 |
  |---|---|---|---|---|
  | Reached | review (`not_found` gate, 1 paper) | review (`not_found` gate, 3 papers) | review (`not_found` gate, 3 papers) | review (`not_found` gate, 3 papers) |
  | Quote-check rate (≥ 0.9) | 0.91 | 0.81 (20/18/6/3) | 0.80 | **0.87** (32/8/1/5) |
  | Filter agreement / kappa | 0.89 / 0.61 | 0.89 / 0.00 | 1.00 / 1.00 | 1.00 / 1.00 |
  | Answers filled | 0.98 | 0.98 | 0.96 | 0.96 |
  | Total cost, wall time | $0.117, 247 s | $0.144, 217 s | $2.242, 190 s | $1.956, 203 s |

  Total live spend: **$6.64** of $25. The checks only loosened between runs 6 and 8, so gpt-4o-mini's
  drop from 0.91 to 0.81 is run-to-run variance: with about 47 quotes per run, one model's rate moves
  by 0.1 from one run to the next. Its kappa of 0 comes from screening every paper `include` (8 of 9
  agree, chance agreement is the same). Every remaining `not_found` was read against its page:
  - Model (should go to a person): gpt-4o-mini's three: two paraphrases (`p-060c8184f32c` Q6, an
    elision that also cites page 12 for a passage on page 8; `p-926ed3151865` Q6), and one quote
    with dropped citations and a renamed model (`p-c38117573f6f` Q4). gpt-4.1's two: an elision
    whose second fragment is on a later page, far from the cited one (`p-c38117573f6f` Q2), and a
    table elision (`p-060c8184f32c` Q4).
  - Harness, left on purpose (gpt-4.1): a superscript footnote "1" inside the extracted sentence
    (`p-060c8184f32c` Q3); a quote that continues onto the next page past table body
    (`p-5363a88fba69` Q2); a date token that extraction moved (`p-5363a88fba69` Q4). Ids are the
    current answers (`current_answers`); `answers.jsonl` also holds superseded attempts. In
    squashed text a stray digit cannot be told from a dropped one ("91%" quoted as "9%" would bridge
    the same way), so these stay `not_found` for a person rather than loosening the check further.
  No new backlog item: what is left is the gate working as SPEC §3.8 intends.

- 2026-10-20 15:18Z: **Live eval after H6-11 and H6-12 (#162).** Both models, fixed protocol, `main`
  at `af8e32b` (`eval/results/2026-10-20-eval-benchmarks-20261020-r6-mini.json`, `-r7-gpt41.json`):

  | Metric (SPEC §6) | Run 4, mini (#155) | Run 6, mini | Run 5, gpt-4.1 (#155) | Run 7, gpt-4.1 |
  |---|---|---|---|---|
  | Reached | review (`not_found` gate, 3 papers) | review (`not_found` gate, **1 paper**) | review (`not_found` gate, 8 papers) | review (`not_found` gate, 3 papers) |
  | Quote-check rate (≥ 0.9) | 0.83 | **0.91** (19/24/3/1) | 0.62 | 0.80 (25/12/5/4) |
  | Filter agreement / kappa | 0.44 / 0.12 | **0.89 / 0.61** | 1.00 / 1.00 | **1.00 / 1.00** |
  | Answers filled | 0.98 | 0.98 | 0.98 | 0.96 |
  | Cost (scoping / filter / review) | $0.0004 / $0.017 / $0.085 | $0.0003 / $0.015 / $0.102 | $0.005 / $0.518 / $1.093 | $0.006 / $0.557 / $1.679 |
  | Total cost, wall time | $0.102, 183 s | $0.117, 247 s | $1.616, 161 s | $2.242, 190 s |

  Total live spend: **$4.54** of $25. gpt-4o-mini now meets the quote-check target, and its
  exclusion inversions are gone (its one disagreement: NarraBench judged as not evaluating LLMs,
  which a person may well share for a survey framework; the label is provisional). Both runs stop
  only at the designed gate: `auto` may not approve an answer whose quote was not found. All 48
  answer slots of each run hold an answer; gpt-4.1's filled rate is 0.96 because two of its answers
  are `found: false` (run-to-run variance). What is left:
  - gpt-4o-mini's one `not_found` is model behaviour the check is meant to catch: it cited page 10
    for a passage on page 5 and silently dropped two parenthetical citations from it. Both models
    also sometimes cite a page two or more away from the passage (`wrong_page`).
  - gpt-4.1's four `not_found` quotes are all faithful, and fail on the harness's side (found by
    re-reading each against its page): two run across a figure caption that extraction puts in the
    middle of the paragraph ("…For Figure 1: The twelve primary narrative features…"); one keeps
    a real hyphen at a line break ("8B-Instruct", which normalisation joins to "8BInstruct"); one
    is an elision whose fragment has a subscript extracted apart ("F1" read as "F … 1") and cites
    the next page. Backlog H6-14 (hyphens), H6-15 (a quote interrupted by a caption) and H6-16
    (the re-run after them).

- 2026-10-20 14:42Z: **Live eval after H6-7 to H6-9 (#155).** Both models, fixed protocol
  (`eval/protocol.yaml`), `main` at `24009bc` (`eval/results/2026-10-20-eval-benchmarks-20261020-r4-mini.json`,
  `-r5-gpt41.json`):

  | Metric (SPEC §6) | Run 2, mini (#146) | Run 4, mini | Run 3, gpt-4.1 (#146) | Run 5, gpt-4.1 |
  |---|---|---|---|---|
  | Reached | review (gate) | review (`not_found` gate) | filter (gate) | review (`not_found` gate) |
  | Quote-check rate (≥ 0.9) | 0.84 | 0.83 (18/21/4/4) | n/a | 0.62 (17/12/0/18) |
  | Filter agreement / kappa | 0.33 / 0.10 | 0.44 / 0.12 | 0.86 / 0.00 | **1.00 / 1.00** |
  | Answers filled | 0.50 | **0.98** | 0 | **0.98** |
  | Cost (scoping / filter / review) | $0.001 / $0.020 / $0.107 | $0.0004 / $0.017 / $0.085 | $0.005 / $0.235 / – | $0.005 / $0.518 / $1.093 |
  | Total cost, wall time | $0.129, 247 s | $0.102, 183 s | $0.240, 70 s | $1.616, 161 s |

  Total live spend: **$2.18** of $25. Both runs now answer every included paper (47 of 48 answers
  found; the 48th is a `found: false`, not a gap) and stop only at the
  designed gate: `auto` may not approve a quote that was not found (a person must check it). What is
  left, from the runs' records (backlog H6-11 to H6-13):
  - Quotes: most `not_found` quotes splice fragments with an inner ellipsis ("We surface 78 potential
    benchmarks...Filtering for open data reduces this count to 39"); H6-2 keeps an inner ellipsis
    strict on purpose (H6-11). Re-checked with H6-11's `check_quote` on each run's current answers,
    the quote-check rate becomes 0.91 for gpt-4o-mini (no `not_found` left) and 0.77 for gpt-4.1
    (8 `not_found`). A few quotes are from tables, whose extracted text differs from the rendered
    table.
  - Filter, gpt-4o-mini: on the fixed protocol it marks E2 "The paper is not written in English" as
    `met` for six English papers while its own reasons say the exclusion does not apply: the
    `met`-means-exclude convention with a negatively worded criterion trips the small model.
    gpt-4.1 made no such error (H6-12).

- 2026-10-20 13:55Z: **Live eval re-runs after H6-1 to H6-5 (#146).** Two runs on `main` at `eee3a81`
  (`eval/results/2026-10-20-eval-benchmarks-20261020-r2.json`, `-r3-gpt41.json`):

  | Metric (SPEC §6) | Run 1, gpt-4o-mini (#106) | Run 2, gpt-4o-mini | Run 3, gpt-4.1 |
  |---|---|---|---|
  | Reached | review (gate) | review (gate) | filter (gate) |
  | Quote-check rate (target ≥ 0.9) | 0.33 (0/3/0/6) | **0.84** (10 exact, 17 fuzzy, 4 wrong page, 1 not found) | n/a |
  | Filter agreement / kappa | 0.56 / 0.20 | 0.33 / 0.10 | **0.86** / 0.00 (7 compared) |
  | Answers filled | 0.225 | **0.50** | 0 |
  | Cost (scoping / filter / review) | $0.0004 / $0.019 / $0.069 | $0.0012 / $0.020 / $0.107 | $0.005 / $0.235 / – |
  | Total cost, wall time | $0.088, 174 s | $0.129, 247 s | $0.240, 70 s |

  Total live spend: **$0.46** of $25. Kappa is 0 in run 3 by construction: the only `exclude` label (IEEE IV)
  was among the two unscreened papers, so all 7 compared labels are `include`. With 8 of 9 labels
  `include`, kappa says little on this set.
  Causes of what is still short, from each run's records (backlog H6-7 to H6-10):
  - Run 3 stopped at the filter: gpt-4.1 reads pages before deciding, and the filter's `max_turns=4`
    ran out 6 times on 4 papers (`screening.failed … max_turns`): two failed on the first pass and
    passed on the retry, two failed both times and stayed unscreened. The model never learns that
    its turns are running out (H6-7).
  - Run 2's review gate: one calibration paper (PhantomWiki) used its corrections citing `page: 0`
    and then no page; MDBench answered `GPT-4o` to a category list of `GPT-3, GPT-4, BERT, T5,
    Other` and did not switch to `Other` after the correction (H6-8).
  - Run 2's filter agreement fell because its scoping drafted "published in peer-reviewed journals or
    conferences", which every arXiv preprint fails, while the provisional labels judge relevance to the
    review question. Each run drafts different criteria, so filter agreement measures scoping as much
    as screening (H6-9). gpt-4o-mini also marked "non-English" as met for two English papers; gpt-4.1
    made no such error.

- 2026-10-20 12:26Z: **First live eval (#106).** The owner fixed the key; `make eval` ran on the 9
  benchmark papers with `gpt-4o-mini` (`eval/results/2026-10-20-eval-benchmarks-20261020.json`). It passed
  scoping, upload, search and snowball (skipped) and filter, and **stopped at the review gate**: the three
  calibration papers failed, so 6 of 8 included papers have no answers. Metrics against SPEC §6:
  quote-check rate **0.33** (0 exact, 3 fuzzy, 6 not_found; target ≥ 0.9); filter agreement **0.56**,
  kappa **0.20** over 9 papers against the provisional labels; answers filled **0.225**; cost scoping
  $0.0004, filter $0.0186, review $0.0693, **total $0.088**; wall time 174 s (filter 98 s, review 59 s).
  What went wrong, from the run's own records (each now a backlog item, SPEC §7 H6):
  - Review: every calibration paper ended `invalid_output` on one answer, a category outside the list
    (`'inductive, multi-branch reasoning'` for deductive/inductive/abductive); the model never sees the
    reason, so it cannot correct it (H6-1).
  - Quotes: 3 quotes framed by `...` scored `fuzzy` and would be `exact` without the ellipsis; one
    `not_found` becomes `fuzzy` (H6-2). The other `not_found` quotes are faithful, but NarraBench is two
    columns and the extracted text interleaves them and drops spaces (`alignedbenchmarksweidentified`) (H6-3).
  - Filter: three relevant papers were excluded on I3 "published after a specific year (to be defined)",
    a placeholder scoping drafted and `auto` approved (H6-5), judged against heuristic years taken from
    the first citation on page 1 (EnronQA 2000, PhantomWiki 2019, WHODUNIT 2020) (H6-4).
  The run used `LITERATE_BUDGET_USD=10` and `EVAL_PAPERS` set to the prototype's absolute path: the
  Makefile's relative default does not resolve from a worktree under `.run/`.

- 2026-10-20: **Live eval blocked: the OpenAI key in `.env` is rejected (HTTP 401 `invalid_api_key`).** Two live runs
  (`eval-benchmarks-live1`, `-live2`) stopped at the first scoping call; $0.00 was spent. The first run's
  result held a masked fragment of the key from OpenAI's error and was deleted unpublished, together with its
  local project; `redact_secrets` now strips such text. The committed result
  (`eval/results/2026-10-20-eval-benchmarks-live2.json`) records the failure. A human must put a valid
  `OPENAI_API_KEY` in `.env` and run `make eval`; the harness and labels are ready.

- 2026-10-20: PR for H4-1b (#89) is about 750 changed lines, about 310 of them tests. The answer
  checks and the stage that is their only caller are reviewed together, as with H3-1a; the #88
  follow-ups add about 50. H4-1c (the review run and CLI) is sized to the guideline.

- 2026-10-20: PR for H3-1a (#75) is about 700 changed lines, about half of them tests; the
  checklist rule and the one-paper agent are reviewed together because the agent's output has no
  meaning without the rule. H3-1b (#76) holds the library run and the CLI.

- 2026-10-19: PR #63 (H2-4b) was about 1,230 changed lines. The plan model, the agent and the code
  that checks the plan were kept together because the model has no writer without the other two.
  H2-4c was sized against the guideline.

- 2026-10-18: PR #4 (H0-2) is about 1,200 changed lines against the ~600 guideline in AGENTS §2. The
  store is one class whose guarantees only make sense together, and about half the diff is tests and
  docs; splitting it would have produced a PR that could not be reviewed against SPEC §3.1 as a whole.
  Later issues are sized to the guideline (the stage machine and the runtime are separate items).

- 2026-10-19: PR #11 (H0-5) is about 960 changed lines, again over the ~600 guideline; fixtures and
  the adapter tests are most of it. H0-6 (tool registry) is being split so the registry and the read
  tools are separate issues.

## Preflight

**2026-10-18 21:20 (session 1) — successful.**
- Tools: `git` 2.50.1, `gh` 2.x authenticated as `daniel-stephens` (scopes: repo, workflow), `node` 24.17,
  `npm` 11.13, `claude` 2.1.301. `codex` is not installed, so Claude Code reviews as a fresh
  non-interactive process (`BUILDER=claude`, reviewer falls back to `claude`). `uv` is not installed
  system-wide; `make setup` installs it into `.venv` with pip.
- Python: the default `python3` is 3.8.1; `make setup` uses Homebrew `python3.12` (3.12.11).
- `scripts/review.sh` flags (`-p`, `--allowedTools`, `--add-dir`) verified against `claude --help`.
- Repository: `git init -b main`, scaffold committed, `gh repo create Literate --private --source . --push`
  → https://github.com/daniel-stephens/Literate. Labels and milestones H0–H5 created.
- Prototype found at `../LiteratureAgent/` (absolute: `/Users/danielstephens/Desktop/LiteratureAgent`),
  read-only. Its `.env` was copied to `./.env` (git-ignored); `OPENAI_API_KEY` is set. `ANTHROPIC_API_KEY`
  is not available. Benchmark PDFs: 9 files, 46 MB, in `../LiteratureAgent/media/documents/`.

## Run summaries

The newest is at the top of this file.
