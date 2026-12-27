"""SEO vs AI: per AI Overview prompt, whether our site ranks in Google's organic top N and whether the AI Overview
cites it. "Our site" is what the site was when the search was read, for its organic results (answer_sites) as for its
sources (source_details), and follows the perspective. Organic results and AI sources are never summed into one figure
(organic results live in their own table). No Streamlit."""
from dataclasses import replace

import pandas as pd

from dashboard.queries import frame
from dashboard.queries import metrics as m
from storage import config_tables

ENGINE = "google_ai_overview"


def searches(con, f, top=None):
    """One row per Google search (AI Overview engine, shown or not) in the window, all prompts:
    answer_id, collected_on, prompt_id, number, has_answer, best_rank (our best organic rank, None = not in the results),
    in_top (ranked in the top N), cited (the AI Overview cites one of our sites)."""
    top = top or config_tables.actions_settings(con)["organic_top"]
    f = replace(f, engines=(ENGINE,))
    base, params = m.base_sql(f, None, answered=False)
    df = frame(con, f"SELECT answer_id, collected_on, prompt_id, number, branded, has_answer FROM ({base}) b", params)
    organic = m.with_owner(f, frame(
        con, f"SELECT o.answer_id, o.rank, {m.SITE} FROM organic_results o LEFT JOIN answer_sites w "
             f"ON w.answer_id = o.answer_id AND w.domain = o.domain {m.SITE_NAMES} "
             f"WHERE o.answer_id IN (SELECT answer_id FROM ({base}) b)", params))
    best = organic[organic["owner"] == "ours"].groupby("answer_id")["rank"].min()
    cited = frame(con, "SELECT answer_id, owner, domain_brand FROM source_details WHERE role = 'cited' "
                       f"AND answer_id IN (SELECT answer_id FROM ({base}) b)", params)
    ours = m.site_owner(f, cited["owner"], cited["domain_brand"]) == "ours"
    df["best_rank"] = df["answer_id"].map(best).astype(float)
    df["in_top"] = df["best_rank"].notna() & (df["best_rank"] <= top)
    df["cited"] = df["answer_id"].isin(cited.loc[ours, "answer_id"])
    return df


QUADRANTS = {(True, True): "ranks and cited", (True, False): "ranks, not cited",
             (False, True): "cited, not ranking", (False, False): "neither"}


def quadrants(con, f, top=None):
    """Per prompt, searches in each quadrant (organic top N × cited in the AI Overview), AI Overviews shown, and
    searches: number, prompt_id, quadrant, searches. A search without an AI Overview counts as not cited."""
    df = searches(con, f, top)
    if df.empty:
        return pd.DataFrame(columns=["number", "prompt_id", "quadrant", "searches"])
    df["quadrant"] = [QUADRANTS[(t, c)] for t, c in zip(df["in_top"], df["cited"])]
    return df.groupby(["number", "prompt_id", "quadrant"]).size().rename("searches").reset_index()


def naming_us(con, f, top=None):
    """Organic top-N results vs AI Overview cited pages: for each side, the results (search × page), how many have a
    fetched page (its current text, for past weeks too; a citation's: the one it was read with), and how many of those
    name us (metrics.versions_naming_us(); definitions.TERMS["pages_naming_us"]): side, results, fetched, naming_us."""
    top = top or config_tables.actions_settings(con)["organic_top"]
    ids = searches(con, f, top)["answer_id"].tolist()
    if not ids:
        return pd.DataFrame(columns=["side", "results", "fetched", "naming_us"])
    q = ",".join("?" * len(ids))
    org = frame(con, "SELECT o.answer_id, t.current_text_id AS text_id FROM organic_results o "
                     "LEFT JOIN pages p ON p.url_key = o.url_key LEFT JOIN pages t ON t.id = COALESCE(p.alias_of, p.id) "
                     f"WHERE o.rank <= ? AND o.answer_id IN ({q})", [top, *ids])
    aio = frame(con, "SELECT s.answer_id, l.text_id FROM sources s JOIN source_light l ON l.source_id = s.id "
                     f"WHERE s.role = 'cited' AND s.answer_id IN ({q})", ids)
    rows = []
    for side, d in ((f"organic top {top}", org), ("AI Overview cited", aio)):
        fetched = d["text_id"].dropna()
        rows.append({"side": side, "results": len(d), "fetched": len(fetched),
                     "naming_us": int(fetched.isin(m.versions_naming_us(con, f, fetched)).sum())})
    return pd.DataFrame(rows)
