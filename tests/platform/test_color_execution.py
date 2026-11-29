"""Regression tests for opt-in Color execution and conservative scalp bounds."""
import unittest
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
from btc_analysis.contracts import IntrabarPolicy, Side
from btc_analysis.backtest import BaseStrategy
from test_backtest_engine import T,cfg,bars,run,submit
from test_margin_engine import setup,execute

class Bracket(BaseStrategy):
    fixed_point_bracket=(D(10),D(10))
    def on_start(self,c):submit(c,"entry")

class MarkBracket(BaseStrategy):
    fixed_point_bracket=(D(3),D(10))
    def on_start(self,c):submit(c,"entry")

class ColorTests(unittest.TestCase):
    def test_both_hit_same_entry_minute(self):
        for candle,expected,path in [
            ((100,115,85,110),-10,"O-L-H-C"),
            ((100,115,85,90),10,"O-H-L-C"),
            ((100,115,85,100),-10,"O-L-H-C"),
            ((100,112,85,100),10,"O-H-L-C"),
        ]:
            with self.subTest(candle=candle):
                data=bars([candle]+[(100,100,100,100)]*3)
                r=run(cfg(policy=IntrabarPolicy.COLOR),Bracket,data).scenarios[0]
                self.assertEqual(r.path,"color")
                self.assertEqual(r.net_pnl,D(expected))
                self.assertEqual(r.execution_evidence[-1].path,path)

    def test_mark_only_stop_uses_trade_fill(self):
        c,p=setup()
        c=replace(c,intrabar_policy=IntrabarPolicy.COLOR)
        trade=bars([(100,100,100,100)]*4)
        mark=bars([(100,100,96,99)]+[(99,99,99,99)]*3)
        r=execute(c,p,MarkBracket,marks=mark,trades=trade).scenarios[0]
        self.assertEqual(r.fills[-1].reason,"fixed_point_stop")
        self.assertEqual(r.fills[-1].price,D(100))
        self.assertFalse(r.liquidations)

    def test_trade_only_stop_does_not_trigger_when_mark_stays_safe(self):
        c,p=setup()
        c=replace(c,intrabar_policy=IntrabarPolicy.COLOR)
        trade=bars([(100,100,96,99)]+[(99,99,99,99)]*3)
        mark=bars([(100,100,100,100)]*4)
        r=execute(c,p,MarkBracket,marks=mark,trades=trade).scenarios[0]
        self.assertEqual(r.open_quantity,D(1))
        self.assertEqual(len(r.fills),1)

    def test_offer_exact_open_boundary_and_late_exit(self):
        for minute,expected in [(30,D(".05")),(31,D(".10"))]:
            class S(BaseStrategy):
                def on_start(self,c):submit(c,"entry")
                def on_signal(self,c):
                    if c.now_utc==T+timedelta(minutes=minute):
                        submit(c,"exit",Side.SELL,reduce=True)
            c,p=setup()
            end=T+timedelta(minutes=33)
            c=replace(c,end_utc=end,datasets=tuple(replace(ds,end_utc=end) for ds in c.datasets),
                intrabar_policy=IntrabarPolicy.COLOR,costs=replace(c.costs,taker_bps=D(5)))
            p=replace(p,effective_end=end,scalp_window_seconds=1800,
                scalp_effective_start=T,scalp_effective_end=end)
            data=bars([(100,100,100,100)]*33)
            r=execute(c,p,S,marks=data,trades=data).scenarios[0]
            self.assertEqual(r.fees,expected)

    def test_short_mark_crossing_interpolates_trade_price(self):
        class S(BaseStrategy):
            fixed_point_bracket=(D(3),D(10))
            def on_start(self,c):submit(c,"entry",Side.SELL)
        c,p=setup()
        c=replace(c,intrabar_policy=IntrabarPolicy.COLOR)
        trade=bars([(100,104,100,100)]+[(100,100,100,100)]*3)
        mark=bars([(100,106,100,100)]+[(100,100,100,100)]*3)
        r=execute(c,p,S,marks=mark,trades=trade).scenarios[0]
        self.assertEqual(r.fills[-1].reason,"fixed_point_stop")
        self.assertEqual(r.fills[-1].price,D(102))
        self.assertEqual(r.net_pnl,D(-2))

    def test_intrabar_close_at_thirty_minute_boundary(self):
        for index,expected in [(29,D(".05")),(30,D(".105"))]:
            c,p=setup()
            end=T+timedelta(minutes=33)
            c=replace(c,end_utc=end,datasets=tuple(replace(ds,end_utc=end) for ds in c.datasets),
                intrabar_policy=IntrabarPolicy.COLOR,costs=replace(c.costs,taker_bps=D(5),maker_bps=D(5)))
            p=replace(p,effective_end=end,scalp_window_seconds=1800,
                scalp_effective_start=T,scalp_effective_end=end)
            rows=[(100,100,100,100)]*33
            rows[index]=(100,110,100,110)
            data=bars(rows)
            r=execute(c,p,Bracket,marks=data,trades=data).scenarios[0]
            self.assertEqual(r.fills[-1].reason,"fixed_point_target")
            self.assertEqual(r.fees,expected)

    def test_funding_is_not_optional_when_enabled(self):
        c,p=setup(funding=True)
        c=replace(c,intrabar_policy=IntrabarPolicy.COLOR)
        with self.assertRaisesRegex(ValueError,"funding settlement"):
            execute(c,p,Bracket)
        r=execute(c,p,Bracket,funding=True).scenarios[0]
        self.assertEqual(r.funding_paid,D(3))
        self.assertEqual(r.net_pnl,D(-3))

if __name__=="__main__":unittest.main()
