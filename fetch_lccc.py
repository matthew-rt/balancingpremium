"""Download from the LCCC data portal (CKAN datastore API):

- 'Actual CfD Generation and avoided GHG emissions', wind units only (daily, per CfD unit: generation, strike price,
  payments, reference prices) -> data/lccc/cfd_wind_daily.parquet
- 'IMRP actuals': the hourly Intermittent Market Reference Price that wind and solar CfDs settle on
  -> data/lccc/imrp_hourly.parquet (IMRP_Date, Settlement_Period 1-24, IMRP_Amount GBP/MWh)

    python fetch_lccc.py            # both
    python fetch_lccc.py imrp       # or: cfd
"""
import json
import sys
import time

import pandas as pd
import requests

from config import CFD, IMRP

API = "https://dp.lowcarboncontracts.uk/api/3/action/datastore_search"
CFD_RESOURCE = "37d1bef4-55d7-4b8e-8a47-1d24b123a20e"
IMRP_RESOURCE = "d0e58993-d8b2-4ab5-90e0-518b1e7b2f1e"


def pages(resource, page, **params):
    frames, offset = [], 0
    while True:
        for attempt in range(5):
            try:
                r = requests.get(API, params={"resource_id": resource, "limit": page, "offset": offset, **params},
                                 timeout=120)
                r.raise_for_status()
                res = r.json()["result"]
                break
            except (requests.RequestException, ValueError, KeyError):
                time.sleep(2 ** attempt)
        else:
            raise RuntimeError(f"{resource} offset {offset} failed")
        frames.append(pd.DataFrame(res["records"]))
        offset += len(res["records"])
        print(offset, "of", res.get("total"), flush=True)
        if len(res["records"]) < page:
            return pd.concat(frames, ignore_index=True).drop(columns="_id")


def cfd():
    df = pd.concat([pages(CFD_RESOURCE, 20000, filters=json.dumps({"Technology": tech}))
                    for tech in ("Offshore Wind", "Onshore Wind")], ignore_index=True)
    df["Settlement_Date"] = pd.to_datetime(df.Settlement_Date).dt.date.astype(str)
    for c in df.columns:
        if c.endswith(("MWh", "GBP", "CO2e")):
            df[c] = pd.to_numeric(df[c], errors="coerce")
    CFD.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(CFD, index=False, compression="zstd")
    print(df.shape, df.Settlement_Date.min(), df.Settlement_Date.max(), df.CfD_ID.nunique(), "units")


def imrp():
    d = pages(IMRP_RESOURCE, 32000, sort="_id asc")
    d["IMRP_Date"] = pd.to_datetime(d.IMRP_Date.str[:10])
    d["Settlement_Period"] = d.Settlement_Period.astype(int)
    d["IMRP_Amount"] = pd.to_numeric(d.IMRP_Amount)
    d = d.drop_duplicates(["IMRP_Date", "Settlement_Period"]).sort_values(["IMRP_Date", "Settlement_Period"])
    IMRP.parent.mkdir(parents=True, exist_ok=True)
    d.to_parquet(IMRP, index=False)
    print(len(d), d.IMRP_Date.min(), d.IMRP_Date.max(), d.groupby("IMRP_Date").size().value_counts().to_dict())


if __name__ == "__main__":
    which = sys.argv[1:] or ["cfd", "imrp"]
    for w in which:
        {"cfd": cfd, "imrp": imrp}[w]()
