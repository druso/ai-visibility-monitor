kind: data
about: a monthly review: health, main figures, engines, what is said about us, actions
reviewed: 2026-12-31

# Monthly review

1. **Is the data sound?** `get_overview()`: read `be_careful` first. `get_health(view="collection")` if it names an engine.
2. **Main figures**, 4 weeks against the 4 before: `get_figures(measures=["visibility", "share_of_voice", "domain_citation_rate", "brand_supporting_citation_rate"], by=["engine"])`.
3. **What prompts naming us say**, read apart from the rest: `get_data_model()` lists the analyses' fields; `get_figures(measures=[field], branded="branded")`.
4. **What to do:** `get_actions()`. Report `not_in_this_list` too.

Report the `window` and `n` of every figure, and say which didn't change significantly: only `up` or `down` is a change. Never pool prompts that name us with those that don't.
