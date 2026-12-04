"""Run the production scanner against allocated test memory, never LINE."""
import subprocess
import sys
import unittest

import frida

from line_history_backend import DISCOVERY_JS


class DiscoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.target = subprocess.Popen(
            [sys.executable, '-u', '-c', 'import os,time;print(os.getpid(),flush=True);time.sleep(60)'],
            stdout=subprocess.PIPE, text=True,
        )
        cls.session = frida.attach(int(cls.target.stdout.readline()))
        cls.script = cls.session.create_script(DISCOVERY_JS + r'''
        rpc.exports={async exercise(mode){
         const chunk=8*1024*1024,size=24*1024*1024;
         const buffer=Memory.alloc(size);
         const needle=ptr('0x123456789abcdef0');
         const locations=mode==='empty'?[]:[24,chunk-4,chunk+32,2*chunk+16];
         for(const off of locations)buffer.add(off).writePointer(needle);
         const native=Memory.scan;
         let active=0,peak=0,calls=0,failed=false;
         const scanMemory=(address,n,pattern,callbacks)=>{
          calls++;
          if(mode==='throw' && !failed) {failed=true;throw Error('scan launch failure');}
          if(mode==='stale' && n>chunk && !failed) {
           failed=true;
           callbacks.onMatch(buffer.add(24),8);
           callbacks.onError('deallocated test page');
           callbacks.onComplete();
           return;
          }
          active++;peak=Math.max(peak,active);
          return native(address,n,pattern,{
           onMatch:callbacks.onMatch,
           onError:callbacks.onError,
           onComplete(){active--;callbacks.onComplete();}
          });
         };
         try {
          const found=await scanConnectionPointers([{base:buffer,size}],needle.toMatchPattern(),scanMemory);
          return {found:found.map(p=>p.sub(buffer).toInt32()).sort((a,b)=>a-b),peak,active,calls};
         } catch(e) {return {error:e.message,peak,active,calls};}
        }};
        ''')
        cls.script.load()

    @classmethod
    def tearDownClass(cls):
        cls.script.unload()
        cls.session.detach()
        cls.target.terminate()
        cls.target.wait(3)
        cls.target.stdout.close()

    def test_parallel_scan_finds_boundaries_without_duplicates(self):
        result = self.script.exports_sync.exercise('normal')
        self.assertEqual(result['found'], [24, 8 * 1024 * 1024 - 4,
                                          8 * 1024 * 1024 + 32, 16 * 1024 * 1024 + 16])
        self.assertGreater(result['peak'], 1)
        self.assertLessEqual(result['peak'], 4)
        self.assertEqual(result['active'], 0)

    def test_disappearing_range_retries_and_deduplicates_partial_results(self):
        result = self.script.exports_sync.exercise('stale')
        self.assertEqual(result['found'], [24, 8 * 1024 * 1024 - 4,
                                          8 * 1024 * 1024 + 32, 16 * 1024 * 1024 + 16])
        self.assertGreater(result['calls'], 3)
        self.assertEqual(result['active'], 0)
        self.assertLessEqual(result['peak'], 4)

    def test_no_candidates_completes_without_a_live_scan(self):
        result = self.script.exports_sync.exercise('empty')
        self.assertEqual(result['found'], [])
        self.assertEqual(result['active'], 0)

    def test_launch_error_waits_for_other_workers_before_returning(self):
        result = self.script.exports_sync.exercise('throw')
        self.assertEqual(result['error'], 'scan launch failure')
        self.assertEqual(result['active'], 0)
        self.assertIsNone(self.target.poll())


if __name__ == '__main__':
    unittest.main()
