"""V7 signal observer. No order transport, no database writes."""
import fcntl
import json
import math
import time
from pathlib import Path
from datetime import timedelta, timezone as utc
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.utils import timezone
from ea_bridge.models import MarketBar
from .run_forward_profiles import observed_quote
from .run_research_shadow import save

class Command(BaseCommand):
    help="Frozen Asia V7 signal observation (no broker orders)"
    def add_arguments(self,p):
        p.add_argument("--source",required=True)
        p.add_argument("--state-file",required=True)
        p.add_argument("--once",action="store_true")
    def handle(self,*args,**opts):
        from trend_pullback_asia_v4 import quality_events, flatten
        if any(getattr(settings,k,False) for k in ("RAMON_EA_COMMAND_CREATION_ENABLED","RAMON_EA_COMMAND_EXECUTION_ENABLED","RAMON_SCALP_EXECUTION_ENABLED","RAMON_REAL_EXECUTION_ENABLED")):
            raise CommandError("Execution flags must be disabled")
        with connection.cursor() as c:
            c.execute("SHOW default_transaction_read_only")
            if c.fetchone()[0]!="on":raise CommandError("Read-only database required")
        config=dict(source=opts["source"],symbol="XAUUSD_l",point=.01,tick_size=.01,tick_value=1.,volume_min=.01,volume_step=.01,volume_max=100.,stop_level_points=0.)
        path=Path(opts["state_file"])
        with path.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            state=json.loads(path.read_text()) if path.exists() else dict(version="asia-v7",mode="SIGNAL_ONLY",config=config,started_at=timezone.now().isoformat(),signals=[],last_checked=0)
            if state["version"]!="asia-v7" or state["config"]!=config or state["mode"]!="SIGNAL_ONLY":raise CommandError("State mismatch")
            while True:
                now=timezone.now();stamp=int(now.timestamp());boundary=stamp//900*900
                quote=observed_quote(config,now)
                state.update(updated_at=now.isoformat(),status="WAIT",reason="OUTSIDE_SESSION")
                if 0<=now.astimezone(utc.utc).hour<6:
                    state["reason"]="QUOTE_UNAVAILABLE"
                    if quote and 0<=stamp-quote["time"]<=30 and quote["ask"]>=quote["bid"]:
                        state["reason"]="WAIT_NEXT_BOUNDARY"
                        if boundary>state["last_checked"] and stamp-boundary<=60:
                            # Use only closed raw minutes. A synthetic marker supplies
                            # the current boundary timestamp, never a completed bar.
                            rows=MarketBar.objects.filter(source=config["source"],symbol=config["symbol"],timeframe="M1",timestamp__gte=now-timedelta(days=21),timestamp__lte=now-timedelta(minutes=1),received_at__lte=now).order_by("timestamp")
                            minutes=[(int(r.timestamp.timestamp()),float(r.open),float(r.high),float(r.low),float(r.close),0) for r in rows if int(r.timestamp.timestamp())<boundary]
                            if minutes and minutes[-1][0]==boundary-60 and all(b[0]>a[0] for a,b in zip(minutes,minutes[1:])):
                                bid=quote["bid"];minutes.append((boundary,bid,bid,bid,bid,(quote["ask"]-bid)/.01))
                                ev,diag,_=quality_events(minutes,"sma_baseline","chase")
                                event=flatten(ev).get(boundary)
                                state["last_checked"]=boundary
                                state["diagnostics"]=diag
                                state["reason"]="NO_SIGNAL"
                                if event:
                                    atr,side,level=event
                                    entry=(quote["ask"] if side==1 else bid)+side*.05
                                    dist=side*(entry-level)+.25*atr
                                    state["signals"].append(dict(timestamp=boundary,observed_at=now.isoformat(),side=side,atr=atr,structural_level=level,entry=entry,stop=entry-side*dist,target=entry+side*2*dist,geometry_valid=.5*atr<=dist<=3.5*atr,quote=quote))
                                    state.update(status="SIGNAL",reason="SHADOW_SIGNAL_ONLY")
                            else:state["reason"]="M1_DATA_MISSING_OR_DUPLICATED"
                save(path,state)
                self.stdout.write(state["reason"])
                if opts["once"]:return
                time.sleep(5)
