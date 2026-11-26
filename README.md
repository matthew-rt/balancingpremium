# balancingpremium

Estimates how much GB wind farms are paid to turn down in the Balancing Mechanism, compared with the subsidy and
other revenue they give up by not generating. The difference is the **premium over subsidy**.

## Background 

When generators are curtailed, they keep their wholesale market revenues. However, they do not recieve any subsidy (if eligible).
Their bids will therefore reflect the forgone subsidy, plus an additional premium for the stress/wear that curtailment puts on a wind farm.

## For all wind farms
All wind farms earn REGOs for energy generated. Currently this is worth very little, but historically its been worth up to £25/MWh. 

Historically, generators also benefited from not having to pay BSUOS fees. These were removed from 31st March 2023 onwards. 

We also record the price paid for curtailed energy, based on the bid cashflow ÷ MWh of accepted bids (Elexon EBOCF / EBOCV).

## For RO wind farms

RO wind farms also forgo their RO revenue: the ROC buyout price plus recycle value. Account data from renewable generators imply they normally sell these for roughly 96% of face value. We account for the RO weighting of each site separately.


## For CfD wind farms

CfD assets forgo their subsidy payment, which is their strike price - Intermittment Market Reference Price (IMRP). Crucially, this subsidy payment can be negative, if the IMRP exceeds their strike price. In this case, a CfD asset would pay to be curtailed: if the clawback is ~£100/MWh, and the generator submits a bid of £-40/MWh, they would still be up ~£60/MWh.


## Premium
The premium is thus: Bid price - forgone revenue


Not included: transmission loss multipliers, PPA discounts, and any self-curtailment outside the BM.

## Running it

```
pip install -r requirements.txt
python fetch_ebocf.py 2019-01-01    # Elexon bid cashflows + volumes -> data/ebocf/ (resumable; stops 7 days ago)
python fetch_lccc.py                # LCCC CfD daily generation/strikes + hourly IMRP -> data/lccc/
python fetch_bsuos.py               # NESO BSUoS 2016-2023 -> data/bsuos/
python premium.py                   # -> output/
python premium_day.py 2026-11-26    # one day, including today so far, fetched live
```

Set `BP_DATA` and `BP_OUT` to put data and results somewhere other than `./data` and `./output`.

## Outputs

| File | One row per |
|---|---|
| `bid_price_unit_month.csv` | BM unit × month |
| `bid_price_site_year.csv` | site × scheme group × year |
| `bid_price_site.csv` | site × scheme group (all years) |
| `bid_price_scheme_quarter.csv` | scheme group × quarter |
| `premium_site_halfhour.csv.gz` | site × scheme group × settlement period, with every component in £ and £/MWh |
| `bid_price_unit_scheme.csv` | BM unit, with its scheme, CfD contract and banding |

Scheme groups: RO onshore, RO offshore, CfD onshore, CfD offshore, No subsidy.

## Lookups (`lookups/`)

| File | Contents | Source |
|---|---|---|
| `units.csv` | Wind BM unit → site, onshore/offshore, region, lead party, capacity, first metered output, commissioning date (+ source) | Built in a separate project from Elexon B1610 metered output (site grouping, capacity, first output), the Ofgem REGO register, REPD and a few manual dates. Snapshot 2026-11-18. Units not listed are dropped. |
| `ro_banding_unit_year.csv` | ROCs per metered MWh per unit and RO year, as Ofgem applied it | Ofgem RO certificate register (MWh per certificate), with RO stations matched to BM units by name. Snapshot 2026-11-16. |
| `ro_buyout_recycle.csv` | RO buy-out price and recycle value per obligation year, with the source and verification status of each number | Ofgem buy-out notices and annual reports. Recycle values from 2025-26 on are assumed (£7). |
| `rego_prices_quarterly.csv` | REGO £/certificate by quarter, Q1 2020 → Q1 2026 | Read from the bar chart in Good Energy, *What does US politics have to do with the price of REGOs?* (Jan 2026). The last price is held forward. A proper time series would be a better replacement here | 

Contract details are set in code at the top of `premium.py`: the BM-unit-to-CfD mapping (`CFD_UNITS`), the
negative-pricing rules (`NEG_RULE`, inferred from LCCC payments), the RO banding date rules and the post-RO
extensions (`POST_RO_UNITS`).

## Caveats

- Elexon's values are indicative (next-day), not final settlement.
- From 2024, EBOCV's `Original` volume is zero for most system-flagged bids. Accepted volume is therefore the larger
  of `Original` and `Tagged`, which reproduces Elexon's BOAV volumes to within 0.02% each year 2019–2025.
- A CfD farm counts as unsubsidised before its first day in LCCC's data. Several large farms (e.g. Seagreen, Moray
  West, Viking) have no CfD rows and are treated as unsubsidised.
- LCCC publishes the IMRP a few days late. `premium_day.py` uses Elexon's Market Index Price for hours without an
  IMRP. Over Oct–Nov 2026 MID ran about £2/MWh above the IMRP on average, with a daily standard deviation of
  £16/MWh. For other dates, `premium.py` falls back to LCCC's daily payment ÷ generation.
- New wind units need adding to `lookups/units.csv`, and new CfD contracts to `CFD_UNITS`.

## Data licences

Elexon data under the Elexon BMRS licence. LCCC data portal under its terms of use. NESO data under the NESO Open
Data Licence.
