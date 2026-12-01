"""Independent strategy processes; shared transport and serialized account budget."""
from datetime import timedelta
import hashlib
import json

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .models import EAHeartbeat, MarketBar, StrategyWorkerControl, EACommand
from .account_scope import real_cent_scope
from .strategy_registry import STRATEGIES, strategy_commands, owned_strategy_position


def configured_feed():
    return EAHeartbeat.objects.filter(instance_id=settings.RAMON_STRATEGY_INSTANCE,
        account_login=settings.RAMON_STRATEGY_LOGIN,server_name=settings.RAMON_STRATEGY_SERVER).first()


def strategy_readiness(feed, *, now=None):
    now=now or timezone.now()
    if feed is None: return 'CONFIGURED_FEED_MISSING'
    p=feed.payload
    allowed, reason = real_cent_scope(feed)
    if not allowed: return reason
    if type(p.get('account_margin_mode')) is not int or p['account_margin_mode']!=2: return 'HEDGING_REQUIRED'
    if p.get('execution_profile')!='ticket-magic-v1': return 'EA_109_REQUIRED'
    if p.get('server_name')!=feed.server_name: return 'SERVER_MISMATCH'
    if not feed.terminal_connected or not feed.trade_allowed or feed.status!='TELEMETRY_OK': return 'TERMINAL_NOT_READY'
    if not 0<=(now-feed.last_seen).total_seconds()<=60: return 'TELEMETRY_STALE'
    stamp=parse_datetime(str(p.get('quote_time','')))
    if not stamp or not timezone.is_aware(stamp) or not -5<=(now-stamp).total_seconds()<=30: return 'QUOTE_STALE'
    return 'READY'


def live_m15_quality(rows, *, now, warmup=128):
    """Fail closed before live evaluation: never synthesize/shift M15 candles.

    A fresh latest bar is insufficient when prior candles contain missing,
    repeated, or off-grid timestamps. Trend indicators require contiguous data.
    """
    if len(rows) < warmup:
        return 'M15_WARMUP'
    latest = rows[-1].timestamp
    if latest.tzinfo is None or not 0 <= (now - latest - timedelta(minutes=15)).total_seconds() < 900:
        return 'M15_STALE'
    stamps = [row.timestamp for row in rows[-warmup:]]
    if any(int(stamp.timestamp()) % 900 != 0 for stamp in stamps):
        return 'M15_OFF_GRID'
    if any(right - left != timedelta(minutes=15) for left, right in zip(stamps, stamps[1:])):
        return 'M15_GAPS_OR_DUPLICATES'
    return 'READY'


def worker_cycle(setup, *, now=None):
    if setup not in STRATEGIES: raise ValueError('Unknown strategy')
    now=now or timezone.now(); feed=configured_feed()
    defaults=dict(source=settings.RAMON_STRATEGY_INSTANCE,account_login=settings.RAMON_STRATEGY_LOGIN,
        server_name=settings.RAMON_STRATEGY_SERVER,symbol=feed.symbol if feed else '')
    StrategyWorkerControl.objects.get_or_create(setup=setup,defaults=defaults)
    with transaction.atomic():
        control=StrategyWorkerControl.objects.select_for_update().get(setup=setup)
        control.last_seen=now
        def finish(state):
            control.state=state
            control.save(update_fields=['last_seen','state','latest','symbol'])
            return state
        if (control.source,control.account_login,control.server_name)!=(
            defaults['source'],defaults['account_login'],defaults['server_name']): return finish('CONTROL_SCOPE_CHANGED')
        if feed and not control.symbol: control.symbol=feed.symbol
        if feed and control.symbol!=feed.symbol: return finish('CONTROL_SYMBOL_CHANGED')
        ready=strategy_readiness(feed,now=now)
        if ready!='READY': return finish(ready)
        # Existing owned positions retain their independent protection even while paused.
        from .profit_protection import create_protection_commands
        create_protection_commands(feed.instance_id,feed.account_login,strategy_setup=setup)
        if not control.automatic: return finish('PAUSED')
        if not settings.RAMON_STRATEGY_CONTAINERS_ENABLED: return finish('STRATEGY_CONTAINERS_DISABLED')
        stamp=parse_datetime(str(control.latest.get('evaluated_at','')))
        if stamp and 0<=(now-stamp).total_seconds()<30: return finish(control.state)
        rows=list(MarketBar.objects.filter(source=feed.instance_id,symbol=feed.symbol,timeframe='M15',
            timestamp__lte=now-timedelta(minutes=15),received_at__lte=now).order_by('-timestamp')[:256])[::-1]
        history_state=live_m15_quality(rows,now=now)
        if history_state!='READY': return finish(history_state)
        quote=feed.payload.get('quote',{})
        payload=dict(instance_id=feed.instance_id,account_login=feed.account_login,server_name=feed.server_name,
            symbol=feed.symbol,timeframe='M15',bid=quote.get('bid'),ask=quote.get('ask'),point=quote.get('point'),
            bars=[dict(time=int(r.timestamp.timestamp()),open=float(r.open),high=float(r.high),low=float(r.low),
                close=float(r.close),closed=True) for r in rows])
        from .decision import evaluate_payload
        from .strategy_evidence import capture_inputs
        evidence=capture_inputs(rows,feed,payload,now)
        response=evaluate_payload(
            payload,
            strategy_setup=setup,
            input_evidence=evidence,
            live_worker=True,
        )
        data=json.loads(response.content)

        from .ai_shadow import (
            observe_shadow,
            observe_replay_shadow,
            observe_replay_classifiers,
        )

        spread_points = (
            ((data.get('stages') or {}).get('entry_timing') or {})
            .get('spread_points') or 0
        )

        shadow = observe_shadow(data, symbol=feed.symbol, setup=setup)

        replay_shadow = observe_replay_shadow(
            data,
            symbol=feed.symbol,
            setup=setup,
            market_bars=payload['bars'],
            spread_points=spread_points,
        )

        replay_classifiers = observe_replay_classifiers(
            data,
            symbol=feed.symbol,
            setup=setup,
            market_bars=payload['bars'],
            spread_points=spread_points,
        )

        control.latest = dict(
            evaluated_at=now.isoformat(),
            action=data.get('decision', 'WAIT'),
            reason=data.get('reason', data.get('error', 'EVALUATION_ERROR')),
            evaluation_id=data.get('evaluation_id'),
            command_id=data.get('command_id'),
            command_reason=data.get('command_reason'),
            command_created=data.get('command_created', False),
            opportunity_checks=((data.get('stages') or {}).get('opportunities') or {}).get('checks', []) if setup == 'TREND_PULLBACK' else [],
            ai_shadow=shadow,
            ai_replay_shadow=replay_shadow,
            ai_trade_success=replay_classifiers['replay_trade_success'],
            ai_market_regime=replay_classifiers['replay_market_regime'],
        )

        return finish(
            data.get('command_reason')
            if data.get('command_created')
            else control.latest['reason']
        )


@transaction.atomic
def close_strategy_position(setup, ticket):
    feed=configured_feed()
    if setup not in STRATEGIES or strategy_readiness(feed)!='READY': return None,'STRATEGY_NOT_READY'
    if not all(getattr(settings,k,False) for k in ['RAMON_EA_COMMAND_CREATION_ENABLED','RAMON_EA_COMMAND_EXECUTION_ENABLED']):
        return None,'EXECUTION_DISABLED'
    feed=EAHeartbeat.objects.select_for_update().get(pk=feed.pk)
    if strategy_readiness(feed)!='READY': return None,'STRATEGY_NOT_READY'
    positions=feed.payload.get('positions',[])
    if not isinstance(positions,list): return None,'POSITIONS_UNAVAILABLE'
    position=next((p for p in positions if str(p.get('ticket'))==str(ticket)),None)
    original=owned_strategy_position(feed,position,setup=setup)
    if original is None: return None,'NOT_OWNED_BY_THIS_STRATEGY'
    text=str(ticket)
    if not text.isascii() or not text.isdigit() or not 0<int(text)<2**53: return None,'INVALID_TICKET'
    unsettled=strategy_commands(feed,setup).filter(state__in=['PENDING','CLAIMED','RECEIVED','EXECUTING','RECONCILIATION_REQUIRED'])
    if unsettled.exists(): return None,'STRATEGY_COMMAND_UNSETTLED'
    key='setup-close-'+hashlib.sha256(original.command_id.encode()).hexdigest()[:32]
    command,created=EACommand.objects.get_or_create(command_id=key,defaults=dict(instance_id=feed.instance_id,
        account_login=feed.account_login,symbol=feed.symbol,action='CLOSE',execution_authorized=True,
        expires_at=timezone.now()+timedelta(seconds=30),payload=dict(server_name=feed.server_name,
            engine='STRATEGY',strategy_setup=setup,magic=STRATEGIES[setup][2],position_ticket=int(text),
            original_command_id=original.command_id,close_reason='MANUAL_STRATEGY_TICKET')))
    return command,'QUEUED' if created else 'EXISTING_CLOSE_NO_RETRY'
