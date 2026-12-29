"""The landing page: what this project is for, how it works, where things stand, and a map of the pages. Live counts
from operations/status.py's project(); every page link through common.PAGES."""
import streamlit as st

import config
from dashboard.views import common as c
from figures import definitions
from operations import status as ops
from storage import schedule

# (page path, what it answers): the map of the dashboard, in reading order.
SECTIONS = [
    ("overview", "Are we visible, is it changing, and against whom? The headline figures with their margins, the "
                 "trend, and engine × prompt group."),
    ("prompts", "Where we win and where we lose, question by question; open any answer to read it with its brands "
                "and sources."),
    ("perception", "How answers and the pages they cite present us: prominence, tone, soft risks, our brand values, "
                   "with quotes."),
    ("explorer", "Any LLM analysis, field by field, as its schema defines it."),
    ("sources", "Which websites the engines rely on: ours, competitors', third parties; the most cited pages, and "
                "the gap matrix (pages naming competitors but not us)."),
    ("seo", "Where Google's organic ranking and its AI Overview disagree about us."),
    ("actions", "What to do next, ranked: pages to get onto, risks to counter, our pages to fix or strengthen, "
                "prompts where our site should be the source; each with its evidence and how to verify it."),
    ("examples", "The raw answers, pages and quotes behind any figure, and that figure week by week (CSV too)."),
    ("search", "Full-text search over every answer."),
    ("pipeline", "Operations: is the pipeline running, collections, queues, logs, the data download."),
    ("methodology", "What every figure means and how it is computed: the same texts as the tooltips."),
]


def render(f=None):
    p, rhythm = c.q(ops.project, f), c.q(schedule.phrase)
    ours = [*p["ours"], *p["our_other_brands"]]   # the brand that is us first
    st.title("AI visibility tracker")
    st.markdown(
        f"How AI assistants present **{ours[0] if ours else 'our brands'}**"
        + (f" and its sister brands ({', '.join(ours[1:])})" if len(ours) > 1 else "")
        + " when people ask them for advice.")

    st.subheader("What we are trying to do")
    st.markdown(
        "More and more people ask an AI assistant instead of searching: *what is the best … for …?*, *is … worth "
        "it?*. The answer names a few brands, recommends one first, describes them in its "
        "own words and cites a handful of websites. We can't see those answers in our analytics, so this tool asks "
        f"the assistants the same questions {rhythm} and records what they say, to answer three questions:\n"
        "1. **Are we in the answers?** How often we are named, named first, and our share of all the brands named, "
        "against the competitors.\n"
        "2. **How are we presented?** Key recommendation or one of many; the tone; the soft risks raised; whether "
        "our brand values come through (the LLM analyses).\n"
        "3. **What shapes the answers?** The websites the assistants cite: ours, competitors', and the third-party "
        "guides and reviews that name (or don't name) us. That is where content work can move the answers: the "
        "Actions page ranks what to do next.")

    st.subheader("How it works")
    engines = ", ".join(definitions.ENGINE_NAMES.get(e, e) for e in p["engines"]) or ", ".join(config.ENGINES)
    steps = [
        ("Questions", f"{p['prompts']} questions a customer might ask, grouped by theme; {p['non_branded']} don't "
                      f"name {f.perspective if f and f.perspective else 'our brands'} (the fair test of visibility), "
                      "the others ask about us by name."),
        ("Collection", f"{rhythm.capitalize()} each question goes to {engines}, as a user in "
                       f"{', '.join(config.LOCATIONS)}, through a scraping service "
                       f"({', '.join(p['providers']) or 'Oxylabs'}); one answer per question and engine is stored as it "
                       "came back."),
        ("Reading the answers", f"A text search finds the tracked brands in each answer ({len(ours)} of ours, "
                                f"{p['competitors']} competitors) and their order; the cited websites are sorted by "
                                "owner (ours, a competitor's, a third party) and site type (guide, review, forum…)."),
        ("The cited pages", "The pages the answers cite are fetched and read the same way: which brands they name, "
                            "how they are built, how old they are."),
        ("AI analysis", "An AI model reads every answer and cited page that names "
                        f"{ours[0] if ours else 'us'}: how prominent we are, the tone, soft risks and our brand "
                        "values, each with a quote from the text (so it can be checked)."),
        ("Figures", "Every figure is computed by fixed rules over a window of weeks, with its margin of error; an "
                    "arrow appears only when a change is larger than chance."),
    ]
    cols = st.columns(3)
    for i, (title, text) in enumerate(steps):
        with cols[i % 3]:
            st.markdown(f"**{i + 1}. {title}**  \n{text}")

    st.subheader("Where things stand")
    k = st.columns(4)
    k[0].metric("Collections", p["collections"],
                help=f"From {p['first_collected']} to {p['last_collected']}", border=True)
    k[1].metric("AI answers", f"{p['answers']:,}", border=True)
    k[2].metric("Cited pages fetched", f"{p['fetched']:,} of {p['pages']:,}", border=True,
                help="Social networks, PDFs and sites that forbid it (robots.txt) are not fetched.")
    k[3].metric("AI analysis results", f"{p['analysed']:,}", border=True,
                help="Analyses: " + (", ".join(p["analyses"]) or "none yet"))
    if p["last_collected"]:
        st.caption(f"Latest collection: {p['last_collected']}. One answer per question and engine each time: a single "
                   "collection is a small sample, so the figures read windows of several weeks.")

    st.subheader("The pages")
    for path, text in SECTIONS:
        if path in c.PAGES:
            left, right = st.columns([1, 4])
            with left:
                st.page_link(c.PAGES[path])
            right.markdown(text)

    st.subheader("Read with care")
    st.markdown(
        f"- **Perspective** (sidebar): {definitions.TERMS['perspective'].short}\n"
        f"- **Margins:** {definitions.TERMS['wilson'].short} With one answer per question a collection, differences "
        "of a few points are usually noise.\n"
        f"- **AI-analysis figures** are marked *not yet evaluated* until their agreement with hand-checked answers "
        "is measured.\n"
        "- **Google's AI answers lose some place names** on the way to us (the names Google shows as links or "
        "cards), so their figures read lower than what a user sees; a fix is planned.\n"
        "- Definitions of every figure: **Methodology**; on each page, the ⓘ next to a figure.")
