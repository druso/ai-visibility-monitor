"""Estimated spend per scraping provider, for the budget checks (config.PROVIDERS[...]["budget"]): what was used
comes from the database, the prices from the connectors."""
import config
import connectors



def spent(con, provider):
    """Estimated spend so far for a provider, in its unit: every job that was submitted, plus (Oxylabs) the page
    fetches of the scraper and the redirect lookups."""
    p, prices = config.PROVIDERS[provider], connectors.PROVIDERS[provider].PRICES
    rows = con.execute("SELECT r.engine, COUNT(*) n FROM responses r JOIN runs ru ON ru.id = r.run_id "
                       "WHERE ru.provider = ? AND r.request_id IS NOT NULL GROUP BY r.engine", (provider,))
    total = p["spent_outside_db"] + sum(prices[r["engine"]] * r["n"] for r in rows)
    if provider == "oxylabs":
        total += con.execute("SELECT COALESCE(SUM(cost), 0) FROM jobs WHERE task = 'fetch_page'").fetchone()[0]
        total += con.execute("SELECT COALESCE(SUM(cost), 0) FROM source_redirects").fetchone()[0]
    return total


def fmt(provider, amount):
    unit = connectors.PROVIDERS[provider].UNIT
    return f"${amount:.2f}" if unit == "USD" else f"{amount:g} {unit}"
