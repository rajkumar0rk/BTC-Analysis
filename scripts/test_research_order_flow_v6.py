import unittest
from research_order_flow_v6 import Sim, INTERVAL, NS, LOT, FEE

class Round6Test(unittest.TestCase):
    def test_gap_keeps_position_until_recovery_fill(self):
        b=[(70000,10)];a=[(70001,10)]
        sim=Sim('test',5,1,2,.25,0,1,{})
        t=1000*NS
        sim.step(t,b,a,1,t+10000*NS)
        sim.step(t+NS,b,a,0,t+10000*NS)
        self.assertIsNotNone(sim.pos)
        sim.gap(t+2*NS,'test')
        self.assertIsNotNone(sim.pos)
        sim.step(t+10*NS,b,a,0,t+10000*NS)
        self.assertIsNotNone(sim.pos)
        sim.step(t+11*NS,b,a,0,t+10000*NS)
        self.assertIsNone(sim.pos)
        self.assertEqual(sim.gap_exits,1)
        self.assertEqual(len(sim.trades),1)
        self.assertAlmostEqual(sim.trades[0]['net'],-LOT-(70000+70001)*LOT*FEE)
    def test_funding_direction_once(self):
        sim=Sim('test',5,1,2,.25,0,1,{INTERVAL:(.0001,70000)})
        sim.pos={'entry':70000,'side':1,'next_funding':INTERVAL,'funding':0,'funding_count':0,'funding_estimated_missing':0}
        sim.funding(INTERVAL,70000);sim.funding(INTERVAL+NS,70000)
        self.assertEqual(sim.pos['funding_count'],1)
        self.assertAlmostEqual(sim.pos['funding'],-.007)
    def test_missing_funding_is_debit(self):
        sim=Sim('test',5,1,2,.25,0,1,{})
        sim.pos={'entry':70000,'side':-1,'next_funding':INTERVAL,'funding':0,'funding_count':0,'funding_estimated_missing':0}
        sim.funding(INTERVAL,70000)
        self.assertAlmostEqual(sim.pos['funding'],-.7)
        self.assertEqual(sim.fallback,1)
    def test_unclosed_end_reported(self):
        sim=Sim('test',5,1,2,.25,0,1,{})
        sim.pos={'entry':70000}
        sim.finish(2*NS)
        self.assertFalse(sim.report()['complete_pnl'])
if __name__=='__main__':unittest.main()
