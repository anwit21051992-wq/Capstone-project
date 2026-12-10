# Demo: both cross-loop directions (task 4.11)

Script: `scripts/demo_both_directions.py`. It always uses a scratch database (`data/demo_both_directions.db`), never the app database. Only redacted text, keys, counts and ids are printed.

## Run it

| Mode | Command | Needs |
|---|---|---|
| Offline (rehearsal, CI-safe) | `python scripts/demo_both_directions.py` | nothing: fake Facts, Pattern and Compliance, no model, no Google |
| Live | `python scripts/demo_both_directions.py --live --db data/demo_live.db` | model key, Chroma store, review history in that database |

The offline run starts from a clean database each time. The live run keeps its database so Direction 1 can be repeated.

## Before a live demo

1. **Review history (open decision 3, the backfill).** Direction 1 needs real reviews in the demo database. Load them first (`scripts/run_weekly.py --db data/demo_live.db --trigger manual`, or `scripts/ingest_reviews.py`). Without history the preview cannot build a pulse, so say so rather than faking it.
2. **Pace.** The model allows about 5 questions a minute (2,000 to 2,800 tokens each). The script sends one live question and waits `--pace` seconds first (default 15). Do not add more questions on stage; a burst sends them to `needs_human` (Pattern still logs the event).
3. **A real explainer.** If the database has an active canonical explainer (the weekly loop published one), the script uses it. Otherwise it publishes a clearly labelled demo explainer. If you use a real one, change the question with the topic's keywords so it matches exactly one fee topic.

## What the audience sees (about 4 minutes)

**Direction 1, Support to Product**

1. Five questions with the same cluster key (`fees_charges:exit_load`) are logged on five different days, backdated through the injectable clock. The signal stays closed for four and opens at the fifth.
2. The open signal is printed with its count and window.
3. Live only: a **manual preview** of the weekly pipeline runs. The pulse carries a `Support signals` block with the key, count and window. The script then shows the signal is **still open**, because a preview consumes nothing. Rerun it as often as you like.

**Direction 2, Product to Support**

1. A fee explainer is the active canonical answer for `exit_load`.
2. A differently worded question ("If I sell my units early, will there be any exit load to pay?") gets a `canonical_answer`: the explainer's own wording, both source links, its last-checked date. The routing note shows the canonical id; the customer reply does not.
3. The approver approves it: `offered 1, reuse 1`.
4. A second draft is left open, the explainer is retired, and approving that draft is refused (`explainer_retired`, HTTP 409). The person can edit it instead.

## If something goes wrong

| Symptom | Cause | Say or do |
|---|---|---|
| "No signal opened" | fewer than 5 counted events | rerun on a clean database |
| Preview run is not `published` or `preview` | no review history, or the model limit | show the offline run; explain the backfill |
| Reply is `answer`, not `canonical_answer` | the question matched two fee topics or none, or Facts cited a page the explainer does not cover | read the routing note: it says why; this is the rule working |
| Question lands in `needs_human` | token limit hit | wait a minute and ask once |
