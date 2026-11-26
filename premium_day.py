"""Wind bid payments and premium over subsidy for one day (including today so far), fetched live.

Uses premium.compute() on Elexon's indicative EBOCF / EBOCV for the day (available within about an hour of each
settlement period). Where LCCC has not yet published the IMRP (it lags by a few days), the CfD reference price is the
Elexon Market Index Price (volume-weighted over APX and N2EX, hourly mean) instead, with the negative-pricing rule
applied to that price. Over Oct-Nov 2026 MID ran a mean +2 GBP/MWh above IMRP (daily-mean sd 16), so the CfD premium
carries roughly that uncertainty.

    python premium_day.py 2026-11-26 [--csv]       # --csv writes output/day_<date>.csv (unit x period detail)
"""
import sys

import pandas as pd
import requests

import premium as pm
from config import ELEXON_API, OUT, IMRP
from fetch_ebocf import fetch_day


def mid_hourly(day):
    d = pd.Timestamp(day)
    r = requests.get(f"{ELEXON_API}/balancing/pricing/market-index", timeout=60,
                     params={"from": f"{(d - pd.Timedelta(days=1)).date()}T00:00Z",
                             "to": f"{(d + pd.Timedelta(days=2)).date()}T00:00Z", "format": "json"})
    r.raise_for_status()
    m = pd.DataFrame(r.json()["data"])
    m = m[m.volume > 0]   # zero volume = no trades, not a zero price
    m["pv"] = m.price * m.volume
    m = m.groupby("startTime").agg(pv=("pv", "sum"), vol=("volume", "sum"))
    mid = (m.pv / m.vol).rename("imrp")
    mid.index = pd.to_datetime(mid.index, utc=True)
    return mid.resample("h").mean().dropna().rename_axis("hour_utc").reset_index()


def reference(day):
    """LCCC IMRP where published, MID otherwise; negative-run flags recomputed on the combined series."""
    i = pm.imrp_raw().assign(ref_src="IMRP") if IMRP.exists() else pd.DataFrame(columns=["hour_utc", "imrp", "ref_src"])
    m = mid_hourly(day)
    m = m[~m.hour_utc.isin(i.hour_utc)].assign(ref_src="MID proxy")
    return pm.neg_flags(pd.concat([i, m], ignore_index=True))


def main(day, write_csv=False):
    raw = pm.combine_bids(fetch_day("cashflows", day), fetch_day("volumes", day))
    b = pm.compute(raw, imrp=reference(day))
    b["all"] = "Total"
    s = pd.concat([pm.summarise(b, ["group"]), pm.summarise(b, ["all"]).rename(columns={"all": "group"})])
    s["premium_gbp_central"] = s.premium_per_mwh_central * s.curtailed_mwh
    cols = ["curtailed_mwh", "cashflow_gbp", "paid_per_mwh", "subsidy_per_mwh", "value_lost_per_mwh_central",
            "premium_per_mwh_low", "premium_per_mwh_central", "premium_per_mwh_high", "premium_gbp_central"]
    pd.set_option("display.width", 250)
    print(f"{day}: settlement periods {b.settlementPeriod.min()}-{b.settlementPeriod.max()}, "
          f"{b.bmUnit.nunique()} units, {b.site.nunique()} sites (indicative settlement data)")
    print(s.set_index("group")[cols].round(1).to_string())
    c = b[b.scheme_on_day == "CfD"]
    if len(c):
        print(f"\nCfD reference price: {c.groupby('ref_src').mwh.sum().round(0).to_dict()} MWh by source")
    top = pm.summarise(b, ["site", "group"]).sort_values("curtailed_mwh", ascending=False).head(12)
    print("\ntop sites:")
    print(top[["site", "group", "curtailed_mwh", "cashflow_gbp", "paid_per_mwh", "subsidy_per_mwh",
               "premium_per_mwh_central"]].to_string(index=False))
    if write_csv:
        OUT.mkdir(parents=True, exist_ok=True)
        b.to_csv(OUT / f"day_{day}.csv", index=False)
        print(f"wrote {OUT / f'day_{day}.csv'}")


if __name__ == "__main__":
    main(sys.argv[1], "--csv" in sys.argv)
