kind: data
about: whether something we did worked: targets against controls, before and after
reviewed: 2026-12-31

# Did an action work?

1. **What changed, and when?** `get_history()` and `get_config(section="notes")`. A change to a site or a page isn't recorded here unless noted: ask for the date.
2. **Targets and controls:** the action's `prompts` and its `check` figure, from `get_actions()`; as controls, similar prompts it didn't touch, from `get_config(section="prompts")`.
3. **Before:** a window ending before the change: `get_figures(measures=[measure], prompts=targets, end=date)`, and the same with `get_figures(measures=[measure], prompts=controls, end=date)`.
4. **After:** the same two calls, `get_figures(measures=[measure], prompts=targets, end=date)` and `get_figures(measures=[measure], prompts=controls, end=date)`, for a window starting weeks after the change.
5. **Is the changed page cited at all?** `find_pages(site=[our_site])`, then `get_page(page=page_id)`: `cited_by`.

No tool tests targets against controls: compare the figures yourself, with `n` and the range (`lo`, `hi`). A change in the controls too is not ours. Say "consistent with", never "caused".
