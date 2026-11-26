"""Download NESO historic BSUoS charges (Reconciliation Final), half-hourly, 2016-04-01 to 2023-03-31.

NESO data portal, "Current Balancing Services Use of System (BSUoS) Data", resource "Historic RF BSUoS Data"
(2e8b2ea6-cdb5-4936-8636-4ab5a3f7e350). NESO Open Data Licence. Until 31 March 2023 BSUoS was charged per MWh on
generation too, so this is what a transmission-connected generator avoided by not generating. From 1 April 2023
(CMP308) only final demand pays, so later years are not needed.
-> data/bsuos/bsuos_rf_2016_2023.parquet (settlementDate, settlementPeriod, bsuos_gbp_per_mwh, ...)
"""
import time

import pandas as pd
import requests

from config import BSUOS

API = "https://api.neso.energy/api/3/action/datastore_search"
RESOURCE = "2e8b2ea6-cdb5-4936-8636-4ab5a3f7e350"
PAGE = 32000


def main():
    frames, offset = [], 0
    while True:
        for attempt in range(5):
            try:
                r = requests.get(API, params={"resource_id": RESOURCE, "limit": PAGE, "offset": offset,
                                              "sort": "_id asc"}, timeout=120)
                r.raise_for_status()
                res = r.json()["result"]
                break
            except (requests.RequestException, ValueError, KeyError):
                time.sleep(2 ** attempt)
        else:
            raise RuntimeError(f"offset {offset} failed")
        frames.append(pd.DataFrame(res["records"]))
        offset += len(res["records"])
        print(offset, "of", res["total"], flush=True)
        if len(res["records"]) < PAGE:
            break
    d = pd.concat(frames, ignore_index=True).drop(columns="_id")
    d = d.rename(columns={"Settlement Day": "settlementDate", "Settlement Period": "settlementPeriod",
                          "BSUoS Price GBP per MWh": "bsuos_gbp_per_mwh", "Half-hourly Charge": "halfhour_charge_gbp",
                          "Total Daily BSUoS Charge": "daily_charge_gbp", "Run Type": "run"})
    # dates come in mixed formats
    d["settlementDate"] = pd.to_datetime(d.settlementDate, format="mixed", dayfirst=False).dt.strftime("%Y-%m-%d")
    d["settlementPeriod"] = d.settlementPeriod.astype(int)
    for c in ("bsuos_gbp_per_mwh", "halfhour_charge_gbp", "daily_charge_gbp"):
        d[c] = pd.to_numeric(d[c], errors="coerce")
    d = d.drop_duplicates(["settlementDate", "settlementPeriod"]).sort_values(["settlementDate", "settlementPeriod"])
    BSUOS.parent.mkdir(parents=True, exist_ok=True)
    d.to_parquet(BSUOS, index=False)
    print(len(d), d.settlementDate.min(), d.settlementDate.max())


if __name__ == "__main__":
    main()
