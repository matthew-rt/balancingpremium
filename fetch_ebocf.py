"""Download accepted-bid cashflows and volumes (Elexon EBOCF / EBOCV, indicative) for wind BM units.

One API call per (day, series) returns every BM unit; only wind units with a non-zero value are kept.
Writes one parquet per month to data/ebocf/{cashflows,volumes}_bid/. Complete months are skipped on re-run; the
latest month is re-fetched. Stops seven days before today (later days are still being revised).

    python fetch_ebocf.py [start-date]     # default 2019-01-01

Bid volumes are negative. A positive cashflow is money paid TO the generator for turning down, so a wind farm with a
negative bid price has positive cashflow.
"""
import datetime
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache

import pandas as pd
import requests

from config import BMUNITS, EBOCF, ELEXON_API

SIDE = "bid"
SERIES = {  # name -> (endpoint word, nested pair column, total column)
    "cashflows": ("cashflows", "bidOfferPairCashflows", "totalCashflow"),
    "volumes": ("volumes", "pairVolumes", "totalVolumeAccepted"),
}
VOLUME_TYPES = ["Original", "Tagged"]  # Original = all accepted volume; Tagged = after system-action tagging

session = requests.Session()


@lru_cache(maxsize=1)
def wind_units():
    """Elexon BM units with fuelType WIND (list cached in data/ref/bmunits.json; delete it to refresh)."""
    if not BMUNITS.exists():
        BMUNITS.parent.mkdir(parents=True, exist_ok=True)
        BMUNITS.write_text(session.get(f"{ELEXON_API}/reference/bmunits/all", timeout=60).text)
    units = json.loads(BMUNITS.read_text())
    return frozenset(u["elexonBmUnit"] for u in units if u.get("fuelType") == "WIND" and u.get("elexonBmUnit"))


def fetch_day(series, day):
    word, pair_col, total = SERIES[series]
    url = f"{ELEXON_API}/balancing/settlement/indicative/{word}/all/{SIDE}/{day}"
    for attempt in range(6):
        try:
            r = session.get(url, params={"format": "json"}, timeout=(10, 90))
            r.raise_for_status()
            rows = r.json()["data"]
            break
        except (requests.RequestException, ValueError, KeyError):
            time.sleep(2 ** attempt)
    else:
        raise RuntimeError(f"{series} {day}: failed after retries")
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    df = df[df.bmUnit.isin(wind_units()) & (df[total] != 0)]
    if series == "volumes":
        df = df[df.dataType.isin(VOLUME_TYPES)]
    if df.empty:
        return df
    pairs = pd.json_normalize(df[pair_col].tolist()).add_prefix("pair_").astype("float64")
    pairs.index = df.index
    keep = ["settlementDate", "settlementPeriod", "bmUnit"] + (["dataType"] if series == "volumes" else []) + [total]
    return pd.concat([df[keep], pairs], axis=1)


def main(start):
    end = datetime.date.today() - datetime.timedelta(days=7)
    months = pd.period_range(start, end, freq="M")
    this_month = pd.Period(end, freq="M")
    with ThreadPoolExecutor(6) as pool:
        for series in SERIES:
            folder = EBOCF / f"{series}_{SIDE}"
            folder.mkdir(parents=True, exist_ok=True)
            for m in months:
                dest = folder / f"{m}.parquet"
                if dest.exists() and m != this_month:
                    continue
                days = [d for d in pd.date_range(m.start_time, m.end_time.normalize()).date if start <= d <= end]
                frames = [f for f in pool.map(lambda d: fetch_day(series, d), days) if not f.empty]
                df = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(
                    columns=["settlementDate", "settlementPeriod", "bmUnit", SERIES[series][2]])
                df.to_parquet(dest, index=False, compression="zstd")
                print(f"{time.strftime('%H:%M:%S')} {series} {m}: {len(df)} rows, {len(days)} days", flush=True)
    print("done", flush=True)


if __name__ == "__main__":
    main(datetime.date.fromisoformat(sys.argv[1] if len(sys.argv) > 1 else "2019-01-01"))
