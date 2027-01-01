"""Exercise compiled Swift worker with a fake local controller and a recording transaction."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import socketserver
import subprocess
import sys
import tempfile
import threading
import time

exe = Path(sys.argv[1]).resolve()
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp); work = root/'work'; state = root/'state'; verge = root/'verge'
    for d in (work, state, verge): d.mkdir()
    sub = verge/'demo.yaml'; sub.write_text('demo'); digest = hashlib.sha256(sub.read_bytes()).hexdigest()
    sock = root/'api'; (verge/'config.yaml').write_text(f'external-controller-unix: {sock}\nsecret: example\n')
    env = dict(os.environ, CLASH_GUARD_WORK=str(work), CLASH_GUARD_STATE=str(state), CLASH_VERGE_DIR=str(verge))
    trigger = work/'.subscription-trigger-state.json'; stats = state/'worker-state.json'; force = state/'force-maintain'; calls = work/'calls'
    fake = work/'record-core'
    fake.write_text('#!' + sys.executable + '\n' + '''import sys,json,hashlib,os,fcntl
from pathlib import Path
w=Path.cwd(); a=sys.argv[-1]; rc=int((w/'rc').read_text()) if (w/'rc').exists() else 0
with open(Path(os.environ['CLASH_GUARD_STATE'])/'worker.lock','r+') as lock:
 try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
 except BlockingIOError: pass
 else: sys.exit(90)
with open('calls','a') as h:h.write(a+'\\n')
if a!='prune-auto' and rc==0: Path('.subscription-trigger-state.json').write_text(json.dumps({'hash':hashlib.sha256(Path(os.environ['CLASH_GUARD_EXPECT_SUB']).read_bytes()).hexdigest(),'last_full_at':9999999999}))
sys.exit(rc)
''')
    fake.chmod(0o700)
    def run():return subprocess.run([exe,sub,fake],env=env,timeout=45).returncode
    assert run()==0 and not calls.exists(); print('offline: no operation',flush=True)
    class Controller(socketserver.StreamRequestHandler):
        def handle(self):
            headers=[]
            while (line:=self.rfile.readline().strip()):headers.append(line.lower())
            assert b'authorization: bearer example' in headers
            self.wfile.write(b'HTTP/1.0 200 OK\r\n\r\n{"version":"v1"}')
    with socketserver.UnixStreamServer(str(sock),Controller) as server:
        threading.Thread(target=server.serve_forever,daemon=True).start()
        assert run()==0 and json.loads(trigger.read_text())['hash']==digest
        assert calls.read_text().splitlines()==['prune-auto']; print('online init, subprocess and lock interop OK',flush=True)
        with (state/'worker.lock').open('r+') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX); assert run()==0 and calls.read_text().splitlines()==['prune-auto']
        trigger.write_text(json.dumps({'hash':'old'}));stats.write_text(json.dumps({'last_failed_hash':digest,'last_failed_at':time.time()}));assert run()==0 and calls.read_text().splitlines()==['prune-auto']; print('lock & cooldown suppress duplicates',flush=True)
        force.touch();(work/'rc').write_text('1');assert run()==1 and force.exists() and json.loads(trigger.read_text())['hash']=='old';(work/'rc').write_text('0');assert run()==0 and not force.exists();print('failed force retained; successful force consumed',flush=True)
        sub.write_text('changed');child=subprocess.Popen([exe,sub,fake],env=env);threading.Event().wait(2);sub.write_text('final');assert child.wait(timeout=45)==0 and json.loads(trigger.read_text())['hash']==hashlib.sha256(b'final').hexdigest();assert calls.read_text().splitlines()==['prune-auto','full','full','incremental']; print('two writes coalesced into one committed transaction',flush=True)
        server.shutdown()
