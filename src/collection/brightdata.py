"""Collection through Bright Data: one job (snapshot) per engine and BATCH prompts (connectors/brightdata.py); each
input carries its response id as `index`, to match the records back."""
from collections import defaultdict

from connectors import brightdata, retry

BATCH = 10      # prompts per Bright Data job: a job returns only when all its records are done


def submit(rows):
    """Start the jobs for rows ({id, engine, text, location}). Returns [(response id, snapshot id, error)], the
    error being the exception. Once the key is rejected or the quota used up, the remaining jobs aren't sent (same
    KeyRejected or QuotaExceeded)."""
    by_engine = defaultdict(list)
    for row in rows:
        by_engine[row["engine"]].append(row)
    results, rejected = [], None
    for engine, eng_rows in by_engine.items():
        for i in range(0, len(eng_rows), BATCH):
            batch = eng_rows[i:i + BATCH]
            sid, err = None, rejected
            if not rejected:
                try:
                    sid = brightdata.submit(engine, batch)
                except Exception as e:
                    err = e
                    rejected = e if isinstance(e, retry.KeyRejected) else None
            results += [(row["id"], sid, err) for row in batch]
    return results


def fetch(request_id, rows):
    """None while the snapshot is being built, else [(response id, record or None, error or None)] for every row
    of the job. Raises on failure."""
    data = brightdata.fetch(request_id)
    if data is None:
        return None
    matched = match_records(data, rows, brightdata.ENGINES[rows[0]["engine"]]["prompt_field"])
    out = []
    for row in rows:
        rec = matched.get(row["id"])
        if rec is None:
            out.append((row["id"], None, "no record for this prompt in the snapshot"))
        elif rec.get("error") or rec.get("error_code"):
            out.append((row["id"], None, f"{rec.get('error_code')}: {rec.get('error')}"))
        else:
            out.append((row["id"], slim(rec), None))
    return out


def match_records(records, rows, prompt_field):
    """Pair each record with its response row: by the `index` we sent, else by prompt and country."""
    by_id = {r["id"]: r for r in rows}
    out, unmatched = {}, []
    for rec in records:
        inp = rec.get("input") or {}
        rid = inp.get("index", rec.get("index"))
        rid = int(rid) if str(rid).isdigit() else None
        if rid in by_id and rid not in out:
            out[rid] = rec
        else:
            unmatched.append(rec)
    for rec in unmatched:
        inp = rec.get("input") or {}
        prompt = inp.get(prompt_field) or rec.get("prompt") or rec.get("keyword")
        for r in rows:
            if r["id"] not in out and r["text"] == prompt and r["location"] == (inp.get("country") or rec.get("country")):
                out[r["id"]] = rec
                break
    return out


def slim(rec):
    """Drop the page HTML (about 1 MB per record) that extraction never reads."""
    return {k: v for k, v in rec.items() if not k.endswith("html") and not k.startswith("response_raw")}
