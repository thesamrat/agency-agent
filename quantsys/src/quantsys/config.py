"""Runtime settings.

Everything environment-specific lives here and is overridable with environment
variables (prefix ``QUANTSYS_``). No credentials are read by the data layer.
"""

from __future__ import annotations

import datetime as dt
import os
from pathlib import Path

from pydantic import BaseModel, Field

# NSE moved the cash-market bhavcopy to the UDiFF format in July 2024.
# [verify] the exact cutover date and URL templates before a historical download;
# both are configurable so a change at NSE needs no code change.
DEFAULT_UDIFF_CUTOVER = dt.date(2024, 7, 8)
DEFAULT_LEGACY_URL = (
    "https://archives.nseindia.com/content/historical/EQUITIES/"
    "{yyyy}/{MON}/cm{dd}{MON}{yyyy}bhav.csv.zip"
)
DEFAULT_UDIFF_URL = (
    "https://nsearchives.nseindia.com/content/cm/"
    "BhavCopy_NSE_CM_0_0_0_{yyyymmdd}_F_0000.csv.zip"
)


class DataSettings(BaseModel):
    data_root: Path = Field(default_factory=lambda: Path(os.environ.get("QUANTSYS_DATA_ROOT", "data")))
    legacy_url_template: str = os.environ.get("QUANTSYS_NSE_LEGACY_URL", DEFAULT_LEGACY_URL)
    udiff_url_template: str = os.environ.get("QUANTSYS_NSE_UDIFF_URL", DEFAULT_UDIFF_URL)
    udiff_cutover: dt.date = DEFAULT_UDIFF_CUTOVER
    # Politeness: minimum seconds between HTTP requests to NSE.
    request_delay_s: float = float(os.environ.get("QUANTSYS_REQUEST_DELAY_S", "1.5"))
    request_timeout_s: float = 30.0
    # Generic client name; never put personal details in outbound headers.
    user_agent: str = "Mozilla/5.0 (compatible; quantsys-research/0.1)"
    # Series kept from the bhavcopy. EQ = normal rolling settlement; BE = trade-for-trade.
    series: tuple[str, ...] = ("EQ", "BE")

    @property
    def raw_dir(self) -> Path:
        return self.data_root / "raw" / "nse_cm"

    @property
    def normalized_dir(self) -> Path:
        return self.data_root / "normalized" / "nse_cm"

    @property
    def derived_dir(self) -> Path:
        return self.data_root / "derived"

    @property
    def reports_dir(self) -> Path:
        return self.data_root / "reports"
