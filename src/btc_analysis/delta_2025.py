"""Dated Delta India BTCUSD/ETHUSD historical research policy for calendar 2025.

The exchange documents a funding regime transition at 2025-09-08 12:00 UTC.
BTC's scalp extension was publicly confirmed 2025-10-10; conservatively
apply from the next complete UTC day, not an invented exact launch time.
Historical continuity of offers and the user's enrollment remain inputs,
not asserted facts. This module does not download or certify settlement data.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal as D, localcontext

from .contracts import utc, dec, ident, require
from .margin import MarginProfile, FundingSettlement

UTC=timezone.utc
START=datetime(2025,1,1,tzinfo=UTC)
END=datetime(2026,1,1,tzinfo=UTC)
FUNDING_CHANGE=datetime(2025,9,8,12,tzinfo=UTC)
BTC_EXTENSION=datetime(2025,10,11,tzinfo=UTC)

@dataclass(frozen=True, slots=True)
class Delta2025MarginProfile(MarginProfile):
    """Opt-in, single-instrument historical cost scenario.

    Use 900 for scalp_window_seconds to explicitly opt into the dated 15/30
    minute research policy; scalp_effective_start must be no earlier than
    verified/assumed enrollment, and end must be explicitly supplied.
    Zero disables the waiver. Exact transition-day settlement exceptions
    require separate evidence; regular schedule is modeled.
    """
    funding_interval_seconds: int = 60

    def __post_init__(self):
        MarginProfile.__post_init__(self)
        require(self.instrument.symbol in ("BTCUSD","ETHUSD"),"unsupported Delta 2025 symbol")
        require(START<=self.effective_start<self.effective_end<=END,"Delta 2025 policy outside calendar year")
        require(self.funding_interval_seconds==60 and self.funding_anchor_epoch==0,
                "Delta 2025 uses dated funding schedule, not a fixed custom schedule")
        require(self.scalp_window_seconds in (0,900),"Delta 2025 scalp policy requires 0 or 900")
        if self.scalp_window_seconds:
            require(self.effective_start<=self.scalp_effective_start<self.scalp_effective_end<=self.effective_end,
                    "scalp consent/offer interval outside historical profile")

    def validate(self,cfg):
        MarginProfile.validate(self,cfg)
        require(cfg.execution_timeframe.seconds==60,"Delta 2025 policy requires 1m execution")

    def is_funding_time(self,when):
        utc(when)
        require(START<=when<END,"funding query outside Delta 2025")
        require(when.second==0 and when.microsecond==0,"funding query must be minute aligned")
        return when<FUNDING_CHANGE or when.hour%8==0 and when.minute==0

    def scalp_eligible(self,earliest,latest):
        if not self.scalp_window_seconds or earliest is None:return False
        if not self.scalp_effective_start<=earliest<=latest<self.scalp_effective_end:return False
        window=1800 if self.instrument.symbol=="BTCUSD" and earliest>=BTC_EXTENSION else 900
        return (latest-earliest).total_seconds()<=window

    def funding_from_rate(self,when,eight_hour_rate,index_price,source_id,*,evidence):
        """Normalize an externally supplied 8h fractional rate to per-event rate.

        Caller must supply the applicable historical rate (not a forecast),
        contemporaneous index price, and evidence label. No OHLC imputation.
        Even an evidence label is a caller attestation, not authentication.
        Estimated inputs remain separately tagged in every funding record.
        """
        require(self.is_funding_time(when),"not a scheduled funding boundary")
        dec(eight_hour_rate,"8h fractional funding rate")
        dec(index_price,"settlement index price",positive=True)
        ident(source_id,"funding input source")
        require(evidence in ("operator_attested","estimate"),"explicit funding evidence required")
        with localcontext() as ctx:
            ctx.prec=50
            rate=eight_hour_rate/D(480) if when<FUNDING_CHANGE else eight_hour_rate
        return FundingSettlement(when,rate,index_price,evidence+":"+source_id)
