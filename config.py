"""Paths. Downloaded data goes under BP_DATA (default ./data) and results under BP_OUT (default ./output)."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LOOKUPS = ROOT / "lookups"
DATA = Path(os.environ.get("BP_DATA", ROOT / "data"))
OUT = Path(os.environ.get("BP_OUT", ROOT / "output"))

ELEXON_API = "https://data.elexon.co.uk/bmrs/api/v1"

EBOCF = DATA / "ebocf"                                   # {cashflows,volumes}_bid/YYYY-MM.parquet (fetch_ebocf.py)
BMUNITS = DATA / "ref" / "bmunits.json"                  # Elexon BM unit list (fetch_ebocf.py)
CFD = DATA / "lccc" / "cfd_wind_daily.parquet"           # fetch_lccc_cfd.py
IMRP = DATA / "lccc" / "imrp_hourly.parquet"             # fetch_lccc_imrp.py
BSUOS = DATA / "bsuos" / "bsuos_rf_2016_2023.parquet"    # fetch_bsuos.py
