"""SEO vs AI: per AI Overview prompt, whether our site ranks in Google's organic top N and whether the AI Overview
cites it. "Our site" is what the site was when the search was read, for its organic results (answer_sites) as for its
sources (source_details), and follows the perspective. Organic results and AI sources are never summed into one figure
(organic results live in their own table). No Streamlit."""
from dataclasses import replace

import pandas as pd

from figures import basis, frame
from storage import config_tables

ENGINE = "google_ai_overview"


def searches(con, f, top=None):
    """One row per Google search (AI Overview engine, shown or not; none when the filters' engines are ()) in the window:
    answer_id, collected_on, prompt_id, number, has_answer, best_rank (our best organic rank, None = not in the results),
    in_top (ranked in the top N), cited (the AI Overview cites one of our sites)."""
    top = top or config_tables.actions_settings(con)["organic_top"]
    f = replace(f, engines=() if f.engines == () else (ENGINE,))
    base, params = basis.base_sql(f, answered=False)
    df = frame(con, f"SELECT answer_id, collected_on, prompt_id, number, branded, has_answer FROM ({base}) b", params)
    organic = basis.with_owner(f, frame(
        con, f"SELECT o.answer_id, o.rank, {basis.SITE} FROM organic_results o LEFT JOIN answer_sites w "
             f"ON w.answer_id = o.answer_id AND w.domain = o.domain {basis.SITE_NAMES} "
             f"WHERE o.answer_id IN (SELECT answer_id FROM ({base}) b)", params))
    best = organic[organic["owner"] == "ours"].groupby("answer_id")["rank"].min()
    cited = frame(con, "SELECT answer_id, owner, domain_brand FROM source_details WHERE role = 'cited' "
                       f"AND answer_id IN (SELECT answer_id FROM ({base}) b)", params)
    ours = basis.site_owner(f, cited["owner"], cited["domain_brand"]) == "ours"
    df["best_rank"] = df["answer_id"].map(best).astype(float)
    df["in_top"] = df["best_rank"].notna() & (df["best_rank"] <= top)
    df["cited"] = df["answer_id"].isin(cited.loc[ours, "answer_id"])
    return df


QUADRANTS = {(True, True): "ranks and cited", (True, False): "ranks, not cited",
             (False, True): "cited, not ranking", (False, False): "neither"}


def quadrants(con, f, top=None):
    """Per prompt (all of them), searches in each quadrant (organic top N × cited in the AI Overview), AI Overviews shown, and
    searches: number, prompt_id, quadrant, searches. A search without an AI Overview counts as not cited."""
    df = searches(con, basis.every_prompt(f), top)
    if df.empty:
        return pd.DataFrame(columns=["number", "prompt_id", "quadrant", "searches"])
    df["quadrant"] = [QUADRANTS[(t, c)] for t, c in zip(df["in_top"], df["cited"])]
    return df.groupby(["number", "prompt_id", "quadrant"]).size().rename("searches").reset_index()
