# Test cases

Hard cases for this analysis, each with the outcome we expect, checked automatically. A change of prompt or model goes
live only when it passes them at least as well as the current one. How to run the eval, publish its pass rates and gate
a change: the AI Visibility Monitor's `docs/llm_analysis.md`, "Evaluation".

| Path | What it is |
|---|---|
| `cases.yaml` | one entry per case: `id`, `problem`, `why`, `source`, `control`, `expect`; its header lists the kinds of expectation |
| `cases/<id>.md` | the case's text, after a YAML front matter: `item_type` (`answer` or `page`), `context` (the question and engine, or the URL, title and date), `brands_found` (the tracked brands the text search found in it) |
| `variants/` (optional) | prompt drafts, each a folder like the analysis's own, scored side by side with `--variant` |

The database holds the cases: after a change here, `python src/configuration.py import analyses --changed` brings it in.
They are not part of the analysis: a change makes no new version and re-analyses nothing.

## Principles

- **Hard cases, not a sample.** One or more per known problem, chosen because something went wrong. Typical content
  scores higher, so a pass rate compares only with another run on the same cases.
- **A case asserts only what it tests**, not every field. Fields it leaves out are not checked.
- **Controls.** For each label a case says must not fire, another case (`control: true`) says it must, so a prompt can't
  pass by never firing.
- **Fix classes of errors, not items.** An error seen in production becomes a case, with its control; the prompt changes
  only when it is a class of errors.
- **The text is the content's own**, pasted as the engine or the page wrote it, or written by hand to isolate a problem.

## The problems

One row per class of error, numbered as in `cases.yaml` (`P1`, `P2`, ...).

| # | Problem | What goes wrong | Expected behaviour |
|---|---|---|---|
