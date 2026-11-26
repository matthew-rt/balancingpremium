"""Premium over subsidy for accepted wind bids (curtailment) in the GB Balancing Mechanism, per unit and half-hour.

Inputs
- data/ebocf/{cashflows,volumes}_bid/YYYY-MM.parquet   (fetch_ebocf.py; Elexon EBOCF / EBOCV, indicative)
- data/lccc/cfd_wind_daily.parquet, data/lccc/imrp_hourly.parquet   (fetch_lccc.py)
- data/bsuos/bsuos_rf_2016_2023.parquet   (fetch_bsuos.py)
- lookups/units.csv, ro_banding_unit_year.csv, ro_buyout_recycle.csv, rego_prices_quarterly.csv

Definitions
- paid_per_mwh = bid cashflow / |accepted bid volume|. Positive = the generator is paid to turn down
  (it equals minus the bid price). Volume is the larger of the EBOCV Original and Tagged volumes (see combine_bids).
- subsidy_per_mwh = what the generator stops earning per MWh not generated:
    RO      banding (ROC/MWh) x buy-out price of the obligation year x ROC_SHARE
    CfD     strike price - IMRP in the hour of the curtailed half-hour (LCCC hourly IMRP, what CfDs settle on),
            zero where the contract's negative-pricing rule applies (NEG_RULE); strike generation-weighted over
            phases. Days without an IMRP fall back to LCCC's actual payment / metered CfD generation for the day.
    none    0 (no subsidy contract in force on that day)
  Banding is the band Ofgem actually applied (ROCs issued per metered MWh, lookups/ro_banding_unit_year.csv) where
  the unit is matched to the RO register, and inferred from commissioning date otherwise (banding_source).
- value_lost_per_mwh = everything the generator gives up per MWh not generated, less what it saves:
    subsidy above
    + RO recycle value x banding x ROC_SHARE (RO only; Ofgem final recycle value of the obligation year)
    + REGO price (all farms; CfD generators keep their REGOs): central = traded price in the quarter of generation;
      low / high = lowest / highest quarterly price from 2 quarters before to 4 after (the window over which that
      output's certificates are typically sold), giving value_lost_{low,central,high}
    - BSUoS (transmission units T_ only, until 31 Mar 2023, when generators stopped paying it; NESO RF price)
  Transmission loss multipliers and PPA discounts are ignored.
- premium_{low,central,high} = paid - value_lost_{high,central,low}.

Outputs (output/): bid_price_unit_month.csv, bid_price_site_year.csv, bid_price_site.csv,
bid_price_scheme_quarter.csv, bid_price_unit_scheme.csv, premium_site_halfhour.csv.gz (every component per site and
settlement period)

    python premium.py
"""
import numpy as np
import pandas as pd

from config import BSUOS, CFD, EBOCF, IMRP, LOOKUPS, OUT

# CfD negative-pricing rule per contract: "none", "6h" (no difference payment in runs of 6+ consecutive negative-IMRP
# hours) or "any" (no payment in any negative-IMRP hour). Set from LCCC's own payments: on days with 6h+ negative runs,
# payment / generation falls below strike - weighted IMRP for Round 2 (Hornsea 2, Triton Knoll, Moray East), Hornsea 1
# and Walney Extension (Investment Contracts) and Round 6 (Kirk Hill, also in shorter runs); never for Round 1 or the
# other Investment Contracts (Beatrice, Dudgeon, Burbo Bank Extension). Unlisted contracts: "none".
NEG_RULE = {"Hornsea Project 2": "6h", "Triton Knoll": "6h", "Moray Offshore Windfarm (East)": "6h",
            "Hornsea Offshore Wind Farm": "6h", "Walney Extension": "6h", "Kirk Hill": "any", "Benbrack": "any"}

# Ofgem RO buy-out price and final recycle value, GBP per ROC, by obligation year starting 1 April (sources and
# verification status in the lookup).
_RO = pd.read_csv(LOOKUPS / "ro_buyout_recycle.csv")
_RO["year"] = _RO.obligation_year.str[:4].astype(int)
BUYOUT = dict(zip(_RO.year, _RO.buyout_gbp_per_roc))
RECYCLE = dict(zip(_RO.year, _RO.recycle_gbp_per_roc))
REGO_BEFORE_2020 = 0.20   # 2019: not in the price series; trade reports put prices at ~0.2-0.3
BSUOS_END = "2023-04-01"
# Share of ROC value (buy-out + recycle) the generator receives when it sells its ROCs. 0.96 = median realised
# GBP/ROC over buy-out + recycle in 24 company-years of wind farm accounts (IQR 0.92-0.98)
ROC_SHARE = 0.96

# LCCC CfD unit name (prefix) -> BM units (regex on bmUnit).
CFD_UNITS = {
    "Achlachan": r"C__PSMAR001", "Bad A Cheo": r"T_BDCHW", "Kype Muir": r"T_KPMRW", "Middle Muir": r"T_MIDMW",
    "Coire Na Cloiche": r"E_CNCLW", "Dorenell": r"T_DOREW", "Nanclach": r"C__PSTAT011",
    "Neart na Gaoithe": r"T_NNGAO", "Tralorg": r"T_TRLGW", "Solwaybank": r"E_SWBKW",
    "Hornsea Project 2": r"T_HOWBO", "Moray Offshore Windfarm (East)": r"T_MOWEO", "Triton Knoll": r"T_TKN[EW]W",
    "Benbrack": r"T_BENBW", "Kirk Hill": r"E_KHLLW", "EA 1": r"T_EAAO", "Beatrice": r"T_BEATO",
    "Burbo Bank Extension": r"T_BRBEO", "Dudgeon": r"T_DDGNO", "Hornsea Offshore Wind Farm": r"T_HOWAO",
    "Walney Extension": r"T_WLNYO-[34]",
}
# Extensions and repowers built after the RO closed, which the registers date by the original station (their
# commissioning date in lookups/units.csv is their own first metered output). Never on observed RO banding.
POST_RO_UNITS = ["E_BTUIW-3", "T_GORDW-2", "T_KYPEW-1", "T_HAHAW-1", "E_CMSTW-2"]
# RO closed to new onshore wind in May 2016 (grace periods to 31 Jan 2019) and to offshore on 31 Mar 2017
# (grace periods into 2018).
RO_LAST = {False: "2019-01-31", True: "2018-12-31"}


def ro_banding(offshore, commissioned):
    """RO banding (ROC/MWh) by commissioning date; NaN if commissioned after the RO closed."""
    if pd.isna(commissioned) or commissioned > pd.Timestamp(RO_LAST[offshore]):
        return np.nan
    if not offshore:
        return 1.0 if commissioned < pd.Timestamp("2013-04-01") else 0.9
    if commissioned < pd.Timestamp("2010-04-01"):
        return 1.5
    if commissioned < pd.Timestamp("2015-04-01"):
        return 2.0
    return 1.9 if commissioned < pd.Timestamp("2016-04-01") else 1.8


def unit_table():
    """One row per wind BM unit: site, offshore, commissioning date (lookup), CfD contract and scheme (from the
    tables above)."""
    units = pd.read_csv(LOOKUPS / "units.csv")
    units["commissioned"] = pd.to_datetime(units.commissioned)
    units["cfd_name"] = None
    for name, pat in CFD_UNITS.items():
        units.loc[units.bmUnit.str.match(pat), "cfd_name"] = name
    units["ro_banding"] = [ro_banding(o, c) for o, c in zip(units.offshore, units.commissioned)]
    units.loc[units.cfd_name.notna(), "ro_banding"] = np.nan
    units["scheme"] = np.where(units.cfd_name.notna(), "CfD", np.where(units.ro_banding.notna(), "RO", "none"))
    return units


def cfd_daily():
    """Per CfD farm and day: generation-weighted strike and LCCC payment per MWh."""
    d = pd.read_parquet(CFD)
    d["cfd_name"] = None
    for name in CFD_UNITS:
        d.loc[d.Name_of_CfD_Unit.str.startswith(name), "cfd_name"] = name
    d = d.dropna(subset=["cfd_name"])
    d["w"] = d.CFD_Generation_MWh.clip(lower=0) + 1e-6
    g = d.assign(sw=d.Strike_Price_GBP_Per_MWh * d.w).groupby(["cfd_name", "Settlement_Date"])
    out = g.agg(sw=("sw", "sum"), w=("w", "sum"), pay=("CFD_Payments_GBP", "sum"), gen=("CFD_Generation_MWh", "sum"))
    out = pd.DataFrame({"cfd_strike": out.sw / out.w,
                        "cfd_pay_per_mwh": (out.pay / out.gen).where(out.gen > 1)}).reset_index()
    # a contract stays in force after its first day: days LCCC has not published (after its latest date, or the odd
    # missing day) keep the latest strike; the payment rate stays blank
    end = pd.Timestamp.today().normalize()
    full = []
    for name, g in out.groupby("cfd_name"):
        g = g.set_index(pd.to_datetime(g.Settlement_Date)).drop(columns=["cfd_name", "Settlement_Date"])
        g = g.reindex(pd.date_range(g.index.min(), end, freq="D"))
        g["cfd_strike"] = g.cfd_strike.ffill()
        full.append(g.assign(cfd_name=name, Settlement_Date=g.index.strftime("%Y-%m-%d")))
    out = pd.concat(full, ignore_index=True)
    return out.rename(columns={"Settlement_Date": "settlementDate"})


def neg_flags(h):
    """Add imrp_neg (negative hour) and imrp_neg6 (in a run of 6+ consecutive negative hours) to an hourly frame."""
    h = h.sort_values("hour_utc").reset_index(drop=True)
    neg = h.imrp < 0
    run = (neg != neg.shift()).cumsum()
    h["imrp_neg"] = neg
    h["imrp_neg6"] = neg & (neg.groupby(run).transform("size") >= 6)
    return h


def imrp_raw():
    """LCCC hourly IMRP. Settlement_Period p = the hour starting p-1 hours after local midnight (23/25 periods on
    clock-change days; this alignment correlates best with Elexon MID, r = 0.886)."""
    i = pd.read_parquet(IMRP).sort_values(["IMRP_Date", "Settlement_Period"])
    i["hour_utc"] = (i.IMRP_Date.dt.tz_localize("Europe/London").dt.tz_convert("UTC")
                     + pd.to_timedelta(i.Settlement_Period - 1, unit="h"))
    return i[["hour_utc", "IMRP_Amount"]].rename(columns={"IMRP_Amount": "imrp"})


def imrp_hourly():
    return neg_flags(imrp_raw())


def combine_bids(cf, v):
    """Unit-period accepted bid volume and cashflow from EBOCF / EBOCV rows."""
    key = ["settlementDate", "settlementPeriod", "bmUnit"]
    # From 2024 the 'Original' rows are zero for most system-flagged bids and the volume appears only under
    # 'Tagged'. The larger of the two per unit-period reproduces the BOAV acceptance volumes to within 0.02%
    # in every year 2019-2025, so that is used as the accepted volume.
    v = v.groupby(key, as_index=False).totalVolumeAccepted.min()
    b = v[key + ["totalVolumeAccepted"]].merge(cf[key + ["totalCashflow"]], on=key, how="outer")
    return b.rename(columns={"totalVolumeAccepted": "volume", "totalCashflow": "cashflow"}).fillna({"cashflow": 0.0})


def load_bids():
    cf = pd.concat([pd.read_parquet(p) for p in sorted((EBOCF / "cashflows_bid").glob("*.parquet"))])
    v = pd.concat([pd.read_parquet(p) for p in sorted((EBOCF / "volumes_bid").glob("*.parquet"))])
    return combine_bids(cf, v)


def rego_quarterly():
    """REGO price per quarter of generation: central = that quarter's traded price; low/high = min/max over the
    quarters from 2 before to 4 after. Before 2020 REGO_BEFORE_2020; after the last quarter, the last price."""
    r = pd.read_csv(LOOKUPS / "rego_prices_quarterly.csv")
    s = pd.Series(r.gbp_per_rego.to_numpy(), index=pd.PeriodIndex(r.quarter, freq="Q"))
    idx = pd.period_range("2018Q1", "2027Q4", freq="Q")
    s = s.reindex(idx)
    s[idx < s.first_valid_index()] = REGO_BEFORE_2020
    s = s.ffill()
    win = pd.concat([s.shift(k) for k in range(-4, 3)], axis=1)   # shift(-4) = 4 quarters later
    return pd.DataFrame({"low": win.min(axis=1), "central": s, "high": win.max(axis=1)})


def observed_banding():
    """ROCs per metered MWh per unit and RO year, filled to every year 2018-2026 within a unit."""
    o = pd.read_csv(LOOKUPS / "ro_banding_unit_year.csv")[["bmUnit", "period", "rocs_per_metered_mwh"]]
    idx = pd.MultiIndex.from_product([o.bmUnit.unique(), range(2018, 2027)], names=["bmUnit", "ro_year"])
    o = o.rename(columns={"period": "ro_year"}).set_index(["bmUnit", "ro_year"]).reindex(idx)
    o = o.groupby(level=0).transform(lambda x: x.ffill().bfill())
    return o.rocs_per_metered_mwh.rename("rocs_obs").reset_index()


def bsuos():
    if not BSUOS.exists():
        return pd.DataFrame(columns=["settlementDate", "settlementPeriod", "bsuos_per_mwh"])
    b = pd.read_parquet(BSUOS, columns=["settlementDate", "settlementPeriod", "bsuos_gbp_per_mwh"])
    return b.rename(columns={"bsuos_gbp_per_mwh": "bsuos_per_mwh"})


def compute(b, units=None, imrp=None, verbose=True):
    """Every component per unit and settlement period. b: combine_bids() output. imrp: hourly reference price frame
    (hour_utc, imrp, imrp_neg, imrp_neg6[, ref_src]); defaults to LCCC's IMRP."""
    units = unit_table() if units is None else units
    imrp = imrp_hourly() if imrp is None else imrp
    b = b.dropna(subset=["volume"])
    b = b[b.volume < 0].copy()
    b["mwh"] = -b.volume
    b["date"] = pd.to_datetime(b.settlementDate)
    b = b.merge(units, on="bmUnit", how="left").merge(cfd_daily(), on=["cfd_name", "settlementDate"], how="left")
    no_site = b.site.isna()
    if verbose and no_site.any():
        print(f"dropped {no_site.sum()} rows ({b.mwh[no_site].sum():,.0f} MWh) for units not in lookups/units.csv: "
              f"{sorted(b.bmUnit[no_site].unique())}")
    b = b[~no_site]

    ro_year = np.where(b.date.dt.month >= 4, b.date.dt.year, b.date.dt.year - 1)
    # observed banding from Ofgem's RO register where the unit is matched; date rule otherwise
    b["ro_year"] = ro_year
    b = b.merge(observed_banding(), on=["bmUnit", "ro_year"], how="left")
    use_obs = b.rocs_obs.notna() & b.cfd_name.isna() & ~b.bmUnit.isin(POST_RO_UNITS)
    b["banding_source"] = np.where(use_obs, "ofgem_ro_register", np.where(b.ro_banding.notna(), "date_rule", ""))
    b["ro_banding"] = np.where(use_obs, b.rocs_obs, b.ro_banding)
    b.loc[use_obs, "scheme"] = "RO"
    ro_year = pd.Series(b.ro_year.to_numpy(), index=b.index)
    ro_value = b.ro_banding * ro_year.map(BUYOUT) * ROC_SHARE
    # A CfD farm is on its contract only on days LCCC reports it; before the start date it is unsubsidised.
    b["scheme_on_day"] = np.where(b.scheme == "RO", "RO", np.where(b.cfd_strike.notna(), "CfD", "none"))
    midnight = pd.to_datetime(b.settlementDate).dt.tz_localize("Europe/London").dt.tz_convert("UTC")
    b["hour_utc"] = (midnight + pd.to_timedelta((b.settlementPeriod - 1) * 30, unit="min")).dt.floor("h")
    b = b.merge(imrp, on="hour_utc", how="left")
    rule = b.cfd_name.map(NEG_RULE).fillna("none")
    neg = b.imrp_neg.astype("boolean").fillna(False).astype(bool)
    neg6 = b.imrp_neg6.astype("boolean").fillna(False).astype(bool)
    no_pay = ((rule == "6h") & neg6) | ((rule == "any") & neg)
    b["cfd_topup"] = np.where(no_pay, 0.0, b.cfd_strike - b.imrp)
    b["cfd_topup"] = b.cfd_topup.where(b.imrp.notna(), b.cfd_pay_per_mwh)
    b["cfd_neg_rule_applied"] = no_pay & (b.scheme_on_day == "CfD")
    b["subsidy_per_mwh"] = np.select([b.scheme_on_day == "RO", b.scheme_on_day == "CfD"], [ro_value, b.cfd_topup], 0.0)
    b["subsidy_gbp"] = b.subsidy_per_mwh * b.mwh
    b["recycle_gbp"] = np.where(b.scheme_on_day == "RO", ROC_SHARE * b.ro_banding * ro_year.map(RECYCLE), 0.0) * b.mwh
    rq = rego_quarterly()
    q = b.date.dt.to_period("Q")
    for case in ("low", "central", "high"):
        b[f"rego_gbp_{case}"] = q.map(rq[case]).astype(float) * b.mwh
    b = b.merge(bsuos(), on=["settlementDate", "settlementPeriod"], how="left")
    paid_bsuos = b.bmUnit.str.startswith("T_") & (b.settlementDate < BSUOS_END)
    b["bsuos_gbp"] = np.where(paid_bsuos, b.bsuos_per_mwh.astype(float).fillna(0.0), 0.0) * b.mwh
    missing = paid_bsuos & b.bsuos_per_mwh.isna()
    if verbose and missing.any():
        print(f"warning: {missing.sum()} T_ unit-periods before {BSUOS_END} without a BSUoS price (run fetch_bsuos.py)")
    b["group"] = np.where(b.scheme_on_day == "RO",
                          np.where(b.offshore, "RO offshore", "RO onshore"),
                          np.where(b.scheme_on_day == "CfD", np.where(b.offshore, "CfD offshore", "CfD onshore"),
                                   "No subsidy"))
    b["month"] = b.date.dt.to_period("M").astype(str)
    b["year"] = b.date.dt.year
    b["quarter"] = b.date.dt.to_period("Q").astype(str)
    return b


def summarise(df, by):
    """Volume-weighted price paid, subsidy and full value lost per MWh."""
    g = df.groupby(by, observed=True)
    out = g.agg(curtailed_mwh=("mwh", "sum"), cashflow_gbp=("cashflow", "sum"), subsidy_gbp=("subsidy_gbp", "sum"),
                recycle_gbp=("recycle_gbp", "sum"), rego_gbp_low=("rego_gbp_low", "sum"),
                rego_gbp_central=("rego_gbp_central", "sum"), rego_gbp_high=("rego_gbp_high", "sum"),
                bsuos_gbp=("bsuos_gbp", "sum"), periods=("mwh", "size"))
    out["paid_per_mwh"] = out.cashflow_gbp / out.curtailed_mwh
    out["subsidy_per_mwh"] = out.subsidy_gbp / out.curtailed_mwh
    out["paid_minus_subsidy"] = out.paid_per_mwh - out.subsidy_per_mwh
    for case in ("low", "central", "high"):
        out[f"value_lost_gbp_{case}"] = out.subsidy_gbp + out.recycle_gbp + out[f"rego_gbp_{case}"] - out.bsuos_gbp
        out[f"value_lost_per_mwh_{case}"] = out[f"value_lost_gbp_{case}"] / out.curtailed_mwh
    for case, opp in (("low", "high"), ("central", "central"), ("high", "low")):
        out[f"premium_per_mwh_{case}"] = out.paid_per_mwh - out[f"value_lost_per_mwh_{opp}"]
    return out.round(3).reset_index()


def site_halfhour(b):
    """Every component per site, scheme group and settlement period (GBP and GBP per MWh curtailed)."""
    b = b.assign(roc_buyout_gbp=np.where(b.scheme_on_day == "RO", b.subsidy_gbp, 0.0),
                 cfd_topup_gbp=np.where(b.scheme_on_day == "CfD", b.subsidy_gbp, 0.0),
                 banding_mwh=b.ro_banding.fillna(0.0) * b.mwh)
    key = ["site", "offshore", "group", "settlementDate", "settlementPeriod"]
    gbp = ["cashflow", "roc_buyout_gbp", "recycle_gbp", "cfd_topup_gbp", "rego_gbp_low", "rego_gbp_central",
           "rego_gbp_high", "bsuos_gbp"]
    h = b.groupby(key, as_index=False).agg(units=("bmUnit", "nunique"), curtailed_mwh=("mwh", "sum"),
                                           banding_mwh=("banding_mwh", "sum"), **{c: (c, "sum") for c in gbp})
    h = h.rename(columns={"cashflow": "paid_gbp", "recycle_gbp": "roc_recycle_gbp", "bsuos_gbp": "bsuos_avoided_gbp"})
    h["ro_banding"] = h.banding_mwh / h.curtailed_mwh
    midnight = pd.to_datetime(h.settlementDate).dt.tz_localize("Europe/London").dt.tz_convert("UTC")
    h.insert(5, "start_utc", midnight + pd.to_timedelta((h.settlementPeriod - 1) * 30, unit="min"))
    base = h.roc_buyout_gbp + h.roc_recycle_gbp + h.cfd_topup_gbp - h.bsuos_avoided_gbp
    for case in ("low", "central", "high"):
        h[f"value_lost_gbp_{case}"] = base + h[f"rego_gbp_{case}"]
    for case, opp in (("low", "high"), ("central", "central"), ("high", "low")):
        h[f"premium_gbp_{case}"] = h.paid_gbp - h[f"value_lost_gbp_{opp}"]
    per = ["paid", "roc_buyout", "roc_recycle", "cfd_topup", "rego_central", "bsuos_avoided", "value_lost_central",
           "premium_low", "premium_central", "premium_high"]
    src = {"rego_central": "rego_gbp_central", "value_lost_central": "value_lost_gbp_central",
           "premium_low": "premium_gbp_low", "premium_central": "premium_gbp_central", "premium_high": "premium_gbp_high"}
    for c in per:
        h[f"{c}_per_mwh"] = h[src.get(c, f"{c}_gbp")] / h.curtailed_mwh
    cols = (key[:3] + ["settlementDate", "settlementPeriod", "start_utc", "units", "curtailed_mwh", "ro_banding"]
            + [f"{c}_per_mwh" for c in per]
            + ["paid_gbp", "roc_buyout_gbp", "roc_recycle_gbp", "cfd_topup_gbp", "rego_gbp_low", "rego_gbp_central",
               "rego_gbp_high", "bsuos_avoided_gbp", "value_lost_gbp_low", "value_lost_gbp_central",
               "value_lost_gbp_high", "premium_gbp_low", "premium_gbp_central", "premium_gbp_high"])
    return h[cols].sort_values(["site", "start_utc"])


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    units = unit_table()
    raw = load_bids()
    unmatched = raw.volume.isna().sum()
    b = compute(raw, units)

    print(b.groupby("banding_source").mwh.sum().div(1e6).round(2).rename("TWh curtailed by banding source").to_string())
    c = b[b.scheme_on_day == "CfD"]
    print(f"CfD curtailed {c.mwh.sum() / 1e6:.2f} TWh; IMRP missing for {c.mwh[c.imrp.isna()].sum() / 1e3:.1f} GWh; "
          f"negative-pricing rule applied to {c.mwh[c.cfd_neg_rule_applied].sum() / 1e3:.1f} GWh")
    meta = ["site"]
    summarise(b, ["bmUnit"] + meta + ["group", "month"]).to_csv(OUT / "bid_price_unit_month.csv", index=False)
    summarise(b, ["site", "offshore", "group", "year"]).to_csv(OUT / "bid_price_site_year.csv", index=False)
    site = summarise(b, ["site", "offshore", "region", "group"])
    extra = units.groupby("site").agg(units=("bmUnit", ",".join), lead_party=("lead_party", "first"),
                                      ro_banding=("ro_banding", "max"), cfd_name=("cfd_name", "first"),
                                      commissioned=("commissioned", "min"),
                                      commissioned_source=("commissioned_source", "first"))
    site.join(extra, on="site").sort_values("curtailed_mwh", ascending=False).to_csv(OUT / "bid_price_site.csv", index=False)
    summarise(b, ["group", "quarter"]).to_csv(OUT / "bid_price_scheme_quarter.csv", index=False)
    units.to_csv(OUT / "bid_price_unit_scheme.csv", index=False)
    hh = site_halfhour(b)
    hh.round(4).to_csv(OUT / "premium_site_halfhour.csv.gz", index=False, compression="gzip")
    print(f"premium_site_halfhour.csv.gz: {len(hh):,} site-periods")

    pd.set_option("display.width", 200)
    print(f"{len(b):,} unit-periods, {b.mwh.sum() / 1e6:.2f} TWh, GBP {b.cashflow.sum() / 1e6:,.0f}m; "
          f"{unmatched} cashflow rows without volume")
    print(summarise(b, ["group"]).to_string(index=False))
    print(summarise(b, ["group", "year"]).pivot(index="year", columns="group", values="premium_per_mwh_central").round(1))


if __name__ == "__main__":
    main()
