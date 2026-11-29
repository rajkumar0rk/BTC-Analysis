import unittest
from dataclasses import replace
from datetime import datetime,timedelta,timezone
from decimal import Decimal as D
from btc_analysis.delta_2025 import Delta2025MarginProfile,FUNDING_CHANGE,BTC_EXTENSION,START,END
from btc_analysis.contracts import IntrabarPolicy
from btc_analysis.margin import funding_payment
from test_margin_engine import setup,execute
from test_backtest_engine import T,bars,submit
from btc_analysis.backtest import BaseStrategy

class HistoricalPolicyTests(unittest.TestCase):
    def profile(self,**changes):
        c,p=setup()
        q=Delta2025MarginProfile(p.profile_id,p.instrument,START,END,"dated-research-fixture",
            p.initial_rate_floor,p.maintenance_rate,p.max_notional,p.liquidation_fee_bps)
        return replace(q,**changes)

    def test_funding_transition_and_boundaries(self):
        p=self.profile()
        self.assertTrue(p.is_funding_time(FUNDING_CHANGE-timedelta(minutes=1)))
        self.assertFalse(p.is_funding_time(FUNDING_CHANGE))
        self.assertFalse(p.is_funding_time(FUNDING_CHANGE+timedelta(minutes=1)))
        self.assertTrue(p.is_funding_time(FUNDING_CHANGE+timedelta(hours=4)))
        self.assertTrue(p.is_funding_time(FUNDING_CHANGE+timedelta(hours=12)))

    def test_funding_normalization_and_evidence(self):
        p=self.profile()
        before=p.funding_from_rate(FUNDING_CHANGE-timedelta(minutes=1),D(".0048"),D(100),"fixture",evidence="estimate")
        after=p.funding_from_rate(FUNDING_CHANGE+timedelta(hours=4),D(".0048"),D(100),"fixture",evidence="operator_attested")
        self.assertEqual(before.rate,D(".00001"))
        self.assertEqual(after.rate,D(".0048"))
        self.assertEqual(funding_payment(D(1),D(1),before.rate,before.reference_mark),D(".001"))
        self.assertEqual(funding_payment(D(-1),D(1),after.rate,after.reference_mark),D("-.48"))
        self.assertTrue(before.source_id.startswith("estimate:"))
        with self.assertRaises(ValueError):
            p.funding_from_rate(FUNDING_CHANGE,D(".0048"),D(100),"fixture",evidence="estimate")
        with self.assertRaises(ValueError):
            p.funding_from_rate(START,D(".0048"),D(100),"fixture",evidence="unknown")

    def test_scheduled_offer_and_consent(self):
        p=self.profile()
        self.assertFalse(p.scalp_eligible(START,START+timedelta(minutes=1)))
        consent=START+timedelta(days=1)
        p=replace(p,scalp_window_seconds=900,scalp_effective_start=consent,scalp_effective_end=END)
        self.assertFalse(p.scalp_eligible(START,START+timedelta(minutes=1)))
        self.assertTrue(p.scalp_eligible(consent,consent+timedelta(minutes=15)))
        self.assertFalse(p.scalp_eligible(consent,consent+timedelta(minutes=16)))
        old=BTC_EXTENSION-timedelta(minutes=10)
        self.assertFalse(p.scalp_eligible(old,old+timedelta(minutes=20)))
        self.assertTrue(p.scalp_eligible(BTC_EXTENSION,BTC_EXTENSION+timedelta(minutes=30)))
        self.assertFalse(p.scalp_eligible(BTC_EXTENSION,BTC_EXTENSION+timedelta(minutes=31)))
        eth=replace(p,instrument=replace(p.instrument,symbol="ETHUSD"))
        self.assertFalse(eth.scalp_eligible(BTC_EXTENSION,BTC_EXTENSION+timedelta(minutes=16)))

    def test_native_engine_applies_15_minute_window(self):
        for minutes,expected in [(15,D(".05")),(16,D(".10"))]:
            class S(BaseStrategy):
                def on_start(self,c):submit(c,"entry")
                def on_signal(self,c):
                    if c.now_utc==T+timedelta(minutes=minutes):
                        from btc_analysis.contracts import Side
                        submit(c,"exit",Side.SELL,reduce=True)
            c,_=setup()
            end=T+timedelta(minutes=18)
            c=replace(c,end_utc=end,datasets=tuple(replace(ds,end_utc=end) for ds in c.datasets),
                intrabar_policy=IntrabarPolicy.COLOR,costs=replace(c.costs,taker_bps=D(5)))
            p=self.profile(scalp_window_seconds=900,scalp_effective_start=START,scalp_effective_end=END)
            data=bars([(100,100,100,100)]*18)
            r=execute(c,p,S,marks=data,trades=data).scenarios[0]
            self.assertEqual(r.fees,expected)
