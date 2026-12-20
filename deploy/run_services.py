"""Web + durable worker in one container; exit together on child failure or SIGTERM.

SIGTERM drains first (ADR-048): the drain file makes /readyz answer 503 so the load balancer stops sending
new requests, and only after DRAIN_SECONDS does gunicorn get SIGTERM and finish what it is serving within
GRACEFUL_TIMEOUT. The container's stop grace period must exceed DRAIN_SECONDS + GRACEFUL_TIMEOUT.
STUDIO_RUN_WORKER=0 runs the web server only (the HA layout runs workers as their own service).
"""
import os,signal,subprocess,sys,time

def _number(name,default):
    value=os.environ.get(name,default)
    if not value.isdigit():raise SystemExit(name+' must be numeric')
    return int(value)

def main():
    children=[];state={'stopping':False,'drain':False}
    port=os.environ.get('PORT','10000')
    if not port.isdigit():raise SystemExit('PORT must be numeric')
    grace=_number('GRACEFUL_TIMEOUT','25');drain_seconds=_number('DRAIN_SECONDS','5')
    drain_file=os.environ.get('DRAIN_FILE','/tmp/studio-draining')  # nosec B108
    os.environ['DRAIN_FILE']=drain_file
    try:os.remove(drain_file)
    except FileNotFoundError:pass
    def on_signal(*args):
        state['stopping']=True;state['drain']=True
    signal.signal(signal.SIGTERM,on_signal);signal.signal(signal.SIGINT,on_signal)
    def stop():
        for child in children:
            if child.poll() is None:child.terminate()
    if os.environ.get('STUDIO_RUN_WORKER','1')!='0':
        children.append(subprocess.Popen([sys.executable,'manage.py','run_platform_worker']))
    children.append(subprocess.Popen(['gunicorn','config.wsgi:application','--bind','0.0.0.0:'+port,'--workers',str(_number('WEB_WORKERS','2')),
                                      '--timeout','60','--graceful-timeout',str(grace),'--access-logfile','-','--error-logfile','-']))
    code=0
    try:
        while not state['stopping']:
            for child in children:
                result=child.poll()
                if result is not None:code=result or 1;state['stopping']=True;break
            if not state['stopping']:time.sleep(.25)
        if state['drain'] and drain_seconds:
            with open(drain_file,'w') as f:f.write('draining\n')
            deadline=time.monotonic()+drain_seconds
            while time.monotonic()<deadline and all(c.poll() is None for c in children):time.sleep(.25)
    finally:
        stop()
        for child in children:
            try:child.wait(timeout=grace+5)
            except subprocess.TimeoutExpired:child.kill();child.wait()
        try:os.remove(drain_file)
        except FileNotFoundError:pass
    return code

if __name__=='__main__':raise SystemExit(main())
