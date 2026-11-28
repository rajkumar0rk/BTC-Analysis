import random,unittest
from collector import DeltaBook,BadBook
from indexed_replay_book import IndexedBook
class IndexedReplayTest(unittest.TestCase):
    def test_randomized_updates(self):
        ref=DeltaBook();fast=IndexedBook();rng=random.Random(824)
        asks=[[str(10000+i*.5),'2'] for i in range(1,201)]
        bids=[[str(10000-i*.5),'3'] for i in range(1,201)]
        for i in range(1200):
            a=asks if i==0 else [[str(10000+rng.randint(1,250)*.5),str(rng.randint(0,8))] for _ in range(3)]
            b=bids if i==0 else [[str(10000-rng.randint(1,250)*.5),str(rng.randint(0,8))] for _ in range(3)]
            ref.apply(ref.asks,a);ref.apply(ref.bids,b)
            msg={'type':'ob_updates','sy':'BTCUSD','action':'snapshot' if i==0 else 'update','seq':i,'a':a,'b':b,'cs':ref.checksum()}
            fast.update(msg)
            self.assertEqual(ref.checksum(),fast.checksum())
            self.assertEqual(ref.asks,fast.asks);self.assertEqual(ref.bids,fast.bids)
            self.assertEqual(fast.levels(),tuple([(float(p),float(q)) for p,q in sorted(book.items(),key=lambda x:sign*float(x[0]))[:10]] for book,sign in ((ref.bids,-1),(ref.asks,1))))
        with self.assertRaises(BadBook):fast.update(dict(msg,seq=1201))
        with self.assertRaises(BadBook):fast.update(dict(msg,seq=1200,cs=0))
    def test_checkpoint_and_snapshot_ties(self):
        ref=DeltaBook();fast=IndexedBook()
        for book in (ref,fast):
            book.apply(book.asks,[['101','2'],['101.0','3']])
            book.apply(book.bids,[['99','2'],['99.0','4']])
            book.seq=2
        self.assertEqual(ref.checksum(),fast.checksum())
        msg={'type':'ob_updates','sy':'BTCUSD','action':'snapshot','seq':8,'a':[['102','4']],'b':[['98','5']]}
        ref.asks={};ref.bids={};ref.apply(ref.asks,msg['a']);ref.apply(ref.bids,msg['b'])
        fast.update(dict(msg,cs=ref.checksum()))
        self.assertEqual(fast.levels(),([(98.,5.)],[(102.,4.)]))
if __name__=='__main__':unittest.main()
