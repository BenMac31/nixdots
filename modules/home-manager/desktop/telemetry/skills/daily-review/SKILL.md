---
name: daily-review
description: >-
  Run a fast (~2-minute) daily productivity, outreach, and focus review using
  local telemetry (`telem packet` + `telem slices`), 4 parallel transcript
  workers, and a single batched gap questionnaire. Use whenever Ben asks to
  analyze today's or yesterday's productivity, outreach progress, time spent,
  focus/drift, or goal execution.
---

# Daily Productivity & Outreach Review Playbook

Follow this exact 3-step parallel playbook so a full day's analysis completes in ~2 minutes with one user Q&A turn and one final chart (never build intermediate charts before gaps and transcripts are resolved).

All human-facing timestamps must be in **Pacific Time (PT)**. Never use em dashes anywhere in your output.

## Step 1: Pull Structured Telemetry + Export Slices (parallel, ~5s)

Run both calls in parallel (via `telemetry` MCP tools `telemetry_packet` and `telemetry_slices` if loaded, otherwise CLI `telem`):

1. `telem packet --today --json` (or `--yesterday` / `--since YYYY-MM-DD` matching the user's request).
   - Gives you `audit` (including `wall_clock_reconciliation` and `p0_markers_applied`), `hourly`, `gaps` (with `calendar_mic_check`, location/commute + phone context inside gaps, and `suggested_questions`), `comms` (drafts by status + outbound recipient domains split prospect vs vendor/ops), `markers`, `t3_summary`, `mobile` (Work vs Personal screen time), and `venues` (productivity by venue + commutes) in a single call.
2. `telem slices --today --out /tmp/telem-slices --n 4 --json`
   - Exports 4 balanced chronological Markdown files (`slice_1.md` .. `slice_4.md`) interleaving T3 top-level user+assistant transcripts, 5-minute ActivityWatch + evdev input cadence blocks, Comms Hub events, and markers.

## Step 2: Parallel Transcript Workers + Single Batched Questionnaire (~50s + 1 user turn)

As soon as Step 1 returns, do **both** of the following in the same turn:

1. **Launch 4 parallel `gpt-6-luna` (medium) delegates** (one per slice file from the `telem slices` manifest, calling `orchestrator_capabilities` first if needed):
   - Give each worker its exact slice file path (`slice_1.md` .. `slice_4.md`) and ask it to return a crisp structured brief covering:
     - Actual concrete work accomplished and outputs produced (exact counts, repos, customer/prospect names, drafts sent/purged/blocked)
     - Hidden bottlenecks, failures, rework loops, or slop/bug detours visible in T3 transcripts that window titles hide
     - Strategic classification corrections (e.g. a customer deal opened in `mic`, or temporary P0 work)
     - Key timestamps in PT
2. **Send ONE batched `ask_question` (or concise single batch) built strictly from `packet.gaps.suggested_questions`:**
   - Only ask about genuinely unresolved items present in `gaps`:
     - Unexplained >20m AFK/away/sensor-gap blocks (noting any mobile T3 prompts inside them)
     - Calendar meetings flagged `no_mic_detected: true` (did Ben take them on phone, did Dan take them, or skipped?)
     - Missing `meds` / `wake` markers (wake time, meds timing/dose)
     - Unlogged manual outreach sends outside Comms Hub (Bookface, YC Messages, X DMs, SMS)
     - Temporary hard-deadline P0s for today if `p0_markers_applied` is empty
   - Do **not** build any chart yet. Wait for the 4 workers and the user's single batch answer.

## Step 3: One Final Reconciled Analysis & Chart (~45s)

Once the 4 slice workers and the user's gap answers are back:

1. **Reconcile to non-overlapping waking wall-clock time** using `packet.audit.wall_clock_reconciliation` + user gap answers (every minute from wake to now accounted for cleanly with zero overlap double-counting).
2. **Separate real outputs from noise:**
   - Separate prospect/customer outbound sends from vendor/ops emails (`packet.comms.outbound_raw.by_category` + manual sends from the user).
   - Separate T3 desktop vs mobile prompting (`packet.hourly`) and highlight actual human time vs background agent compute.
   - Surface the concrete transcript-level bottlenecks found by the 4 slice workers (rework loops, purged drafts, tooling detours, waiting/fragmentation).
3. **Render ONE visual chart** via `html_preview` -> `html_render` (non-overlapping waking timeline + hourly active/kpm/output curve or bucket breakdown), following T3 Code visual rules (fluid width, theme CSS variables, no outer background/card).
4. **Optionally persist corrections:** If any work unit was misclassified, offer or run `telem tag <unit_id> <bucket> "<reason>"` and `telem mark p0 "<deadline>"` so future runs stay accurate.
