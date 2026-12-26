"""Query results to plain JSON values: DataFrames to records, numpy and pandas scalars to Python, NaN to None."""
import math
from datetime import date, datetime

import numpy as np
import pandas as pd

RATE_DECIMALS = 4


def value(v):
    """One value (recursively for dicts, lists and DataFrames) as JSON-ready Python."""
    if isinstance(v, pd.DataFrame):
        return records(v)[0]
    if isinstance(v, dict):
        return {str(k): value(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [value(x) for x in v]
    if isinstance(v, (bytes, bytearray, memoryview)):
        return None
    if v is None or v is pd.NaT or (not isinstance(v, str) and pd.api.types.is_scalar(v) and pd.isna(v)):
        return None
    if isinstance(v, np.bool_):
        return bool(v)
    if isinstance(v, np.integer):
        return int(v)
    if isinstance(v, (float, np.floating)):
        v = float(v)
        return None if math.isnan(v) or math.isinf(v) else round(v, RATE_DECIMALS)
    if isinstance(v, (pd.Timestamp, datetime, date)):
        return v.isoformat()
    return v


def records(df, limit=None, total=None):
    """(rows, total, truncated): the frame's first `limit` rows as dicts. total: given for a frame its query cut to
    `limit` itself, what there was before; its rows are all kept."""
    if total is None:
        total = len(df)
        if limit is not None:
            df = df.head(limit)
    rows = [{str(c): value(x) for c, x in zip(df.columns, r)} for r in df.itertuples(index=False, name=None)]
    return rows, total, limit is not None and total > limit


def table(df, limit=None, total=None):
    """A frame as {rows, total, truncated} (records())."""
    rows, total, truncated = records(df, limit, total)
    return {"rows": rows, "total": total, "truncated": truncated}
