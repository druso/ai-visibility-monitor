"""Methodology: what every figure means and how it is computed (dashboard/definitions.py, the same texts as the
tooltips), with the current settings from the database."""
import pandas as pd
import streamlit as st

import config
from dashboard import definitions, stats
from dashboard.queries import analyses as qa
from dashboard.queries import metrics as m
from dashboard.views import common as c
from dashboard.views.actions import rules_off
from storage import config_tables


def render(f=None):
    st.title("Methodology")
    st.markdown(
        f"**Approach.** Every {c.q(config_tables.collect_every_days)} days the same prompts are sent to the AI engines "
        f"through a scraping provider, as a user in {', '.join(config.LOCATIONS)}, {definitions.SAMPLES} per prompt and "
        f"engine ({', '.join(config.ENGINES)}). The answers, their sources and "
        "the pages they cite are stored; tracked brands are found by text search (name patterns per brand), "
        "sources are classified by owner and site type, and LLM analyses read answers and pages for prominence, "
        "tone, risks and stances. Every figure on these pages is computed from the stored data by fixed rules: "
        "no figure comes from an LLM except those labelled as LLM figures.")
    st.subheader("Reading the figures")
    for key in ("window", "wilson", "change", "small_n", "provider", "engine", "answered", "non_branded", "us",
                "false_match", "coverage", "not_evaluated", "type_group"):
        d = definitions.TERMS[key]
        st.markdown(f"**{d.name}.** {d.full}")
    st.caption(f"Constants: 95% intervals (z = {stats.Z95:.2f}); change test threshold p < {stats.ALPHA}; small "
               f"sample below n = {stats.MIN_N}.")

    st.subheader("Metrics")
    st.dataframe(pd.DataFrame([{"metric": d.name, "counts (numerator)": d.numerator, "out of (denominator)":
                                d.denominator, "prompts": d.prompts} for d in definitions.METRICS.values()]),
                 hide_index=True, width="stretch")
    for d in definitions.METRICS.values():
        with st.expander(d.name):
            st.markdown(d.full)

    st.subheader("Sources: owners and site types")
    st.markdown("A cited site is **ours** when its domain is labelled the official site of one of our brands, a "
                "**competitor's** when it is a competitor's official site, else **third party**. From one brand's "
                "perspective only that brand's sites are ours; those of our other brands are a group of their own, "
                "**our other brands**. Third-party sites are grouped by type:")
    groups = {}
    for t, d in config.DOMAIN_TYPES.items():
        groups.setdefault(d["group"], []).append(t)
    st.dataframe(pd.DataFrame([{"group": g, "domain types": ", ".join(ts)} for g, ts in groups.items()]),
                 hide_index=True, width="stretch")

    st.subheader("LLM analyses and their report settings")
    for name in c.q(qa.analyses)["name"].unique():
        rep = c.q(m.report, name)
        st.markdown(f"**{name}**: " + (", ".join(f"{k} = `{v}`" for k, v in rep.items()) if rep else
                                       "no report settings"))

    st.subheader("Actions")
    s = c.q(config_tables.actions_settings)
    st.markdown("Actions are computed by fixed rules for the selected window (some rules read the LLM analysis of a "
                "page). " + definitions.TERMS["action_score"].full)
    st.caption(f"Thresholds: min answers {s['min_answers']}, stale after {s['stale_months']} months, organic top "
               f"{s['organic_top']}. Lever weights: " + ", ".join(f"{k} {v}" for k, v in s["levers"].items()) + ".")
    rules_off(f)
    for d in definitions.RULES.values():
        with st.expander(d.name):
            st.markdown(d.full)
