kind: data
about: us against competitors: who is ahead where, who is named first, the pages and prompts
reviewed: 2026-12-31

# Us against competitors

1. **Who is ahead, and where?** `get_figures(measures=["visibility", "first_mention"], by=["brand", "engine"])`.
2. **On which questions?** `get_figures(measures=["visibility"], by=["brand", "group"])`; `by` `prompt` for one group.
3. **Pages naming them and not us:** `get_sources(view="gaps")`: `brands` and `names_us` of each page.
4. **Prompts that ask to compare:** `get_config(section="prompts")`, then `find_answers(prompts=comparing)`. Read them as words: who is preferred and why. No figure of the others holds them.
5. **What is said of them:** `find_answers(brand=[competitor])`, then `get_answer(answer=answer_id)` before quoting.

Say the `window` and `n`. A brand's `rate` with a range (`lo`, `hi`) overlapping ours is not clearly ahead. Prompts that name us are read apart.
