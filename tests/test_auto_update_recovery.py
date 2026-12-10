import asyncio, os, subprocess, tempfile, unittest, sys
from pathlib import Path
from bot.features.auto_update import AutoUpdateService

def git(cwd,*args):
 return subprocess.run(['git','-C',str(cwd),*args],check=True,capture_output=True,text=True)
class UpdateTest(unittest.IsolatedAsyncioTestCase):
 async def asyncSetUp(self):
  self.t=tempfile.TemporaryDirectory(); self.root=Path(self.t.name); self.orig=os.getcwd()
  self.remote=self.root/'remote.git'; subprocess.run(['git','init','--bare','--initial-branch=main',str(self.remote)],check=True,capture_output=True)
  self.live=self.root/'live'; subprocess.run(['git','clone',str(self.remote),str(self.live)],check=True,capture_output=True)
  git(self.live,'config','user.email','test@example.invalid');git(self.live,'config','user.name','Test')
  for f,c in {'main.py':'pass\n','version.py':'VERSION="1"\n','api/__init__.py':'','bot/__init__.py':'','bot/a.py':'x=1\n','bot/local.py':'x=1\n'}.items():
   p=self.live/f;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(c)
  git(self.live,'add','.');git(self.live,'commit','-m','initial');git(self.live,'push','origin','main')
  self.up=self.root/'up';subprocess.run(['git','clone',str(self.remote),str(self.up)],check=True,capture_output=True)
  git(self.up,'config','user.email','test@example.invalid');git(self.up,'config','user.name','Test')
  (self.up/'bot/a.py').write_text('x=2\n');git(self.up,'add','.');git(self.up,'commit','-m','up');git(self.up,'push','origin','main')
  os.chdir(self.live)
 async def asyncTearDown(self): os.chdir(self.orig);self.t.cleanup()
 async def test_unrelated_local_changes_survive(self):
  (self.live/'bot/local.py').write_text('x=42\n')
  out=await AutoUpdateService().perform_update();self.assertTrue(out['success'],out);self.assertEqual((self.live/'bot/local.py').read_text(),'x=42\n');self.assertEqual((self.live/'bot/a.py').read_text(),'x=2\n')
 async def test_conflict_restores_local_and_head(self):
  original=git(self.live,'rev-parse','HEAD').stdout.strip();(self.live/'bot/a.py').write_text('x=3\n')
  out=await AutoUpdateService().perform_update();self.assertFalse(out['success']);self.assertEqual((self.live/'bot/a.py').read_text(),'x=3\n');self.assertEqual(git(self.live,'rev-parse','HEAD').stdout.strip(),original)

 async def test_local_matches_target(self):
  (self.live/'bot/a.py').write_text('x=2\n')
  out=await AutoUpdateService().perform_update(); self.assertTrue(out['success'],out)

 async def test_bootstrap_preserves_existing_file(self):
  updater=self.live/'bot/features/auto_update.py'; updater.parent.mkdir(parents=True,exist_ok=True); updater.write_text('custom = True\n')
  remote=self.up/'bot/features/auto_update.py'; remote.parent.mkdir(parents=True,exist_ok=True); remote.write_text('fixed = True\n')
  git(self.up,'add','.');git(self.up,'commit','-m','updater');git(self.up,'push','origin','main')
  script=Path(__file__).resolve().parents[1]/'repair_updater.py'
  subprocess.run([sys.executable,str(script)],cwd=str(self.live),check=True,capture_output=True)
  self.assertEqual(updater.read_text(),'fixed = True\n')
  backup=list((self.live/'backups/updater-repair').glob('*.py'));self.assertEqual(len(backup),1);self.assertEqual(backup[0].read_text(),'custom = True\n')
