# Ben's Strategic Goals & Telemetry Triage Rubric
# Edit freely; `telem audit` hashes this file so changes automatically re-triage
# ambiguous work units. Use `telem tag <unit_id> <bucket> [note]` to override any
# classification and teach the triage engine.

## Current P0 Company Goals (Graphide)
1. **Revenue & Customer Growth:** Send high-signal outbound (email, Bookface, X, LinkedIn), follow up fast on warm leads, onboard new customers onto Graphide CI, and close paid deals.
2. **Customer Reliability & Delivery:** Keep live paying customers' CI fast and green, unblock customer onboarding issues, and ship high-leverage customer-facing fixes.
3. **Fundraising & External Visibility:** Respond quickly to investor intros/updates, prep for investor meetings, and ship concrete launch/GTM outputs (Launch YC, Bookface, product demos).

## Strategic Buckets
- **`critical`**: Directly advances a P0 company goal or produces external revenue, fundraising, customer, or GTM output (e.g., outbound emails/drafts approved & sent, customer CI fixes/onboarding, investor comms, launch assets).
- **`enabling`**: Necessary short-term unblocker for a `critical` task right now (e.g., fixing a broken auth/deploy blocker stopping customer work or outbound right today).
- **`tangential`**: Real Graphide or personal productivity/infra work, but premature optimization or wrong timing instead of pulling existing levers (e.g., NixOS ricing, T3 UI tweaks, Grail/Comms Hub polish when outbound queue is sitting unsent, speculative side tooling).
- **`off-task`**: Non-Graphide personal projects, hobbies, and curiosity tangents (`Projects/mic` Orbis/Deeptime, Quest/Beat Saber modding, SecuriCats, Graphy-chan, model benchmarks/YC trivia not tied to an active Graphide decision).
- **`drift`**: Passive consumption, social scrolling (X/YouTube/Reddit/HN), gaming, staring at running agent spinners (`waiting`), or unfocused rapid tab cycling.

## Calibration Notes
- Busyness != progress: spinning up 10 parallel agents on infra or a side project is still `tangential` or `off-task`.
- A `graphide (local)` thread can be `critical`, `enabling`, `tangential`, OR `off-task` depending on what the prompts actually work on.
