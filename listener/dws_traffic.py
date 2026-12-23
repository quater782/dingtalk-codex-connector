"""Local request counters and bounded read backoff; never queues or replays writes."""
import copy
import datetime as dt
import json
import math
import os
import subprocess
import threading
import time


def child_env():
    # A cold CLI builds a large Go command tree. Keep concurrent startup bounded
    # on busy desktops, including while the optional reader is unavailable.
    env = dict(os.environ, DO_NOT_TRACK='1')
    env.setdefault('GOMAXPROCS', '3')
    return env


def retry_delay(error, default=60):
    delays = [default]
    try:
        value = float(error.get('retry_after_seconds', 0))
        if math.isfinite(value):delays.append(value)
    except (TypeError, ValueError):pass
    try:
        stamp = dt.datetime.fromisoformat(error.get('next_retry_at', '').replace('Z', '+00:00'))
        if stamp.tzinfo:delays.append(stamp.timestamp() - time.time())
    except (AttributeError, TypeError, ValueError):pass
    return max(delays)


def error_of(value):
    error = getattr(value, 'error', None)
    if isinstance(error, dict):return error
    if isinstance(value, subprocess.TimeoutExpired):
        return {'category': 'timeout', 'reason': 'command_timeout',
                'message': '钉钉请求超时，尚未取得结果。'}
    if hasattr(value, 'stdout'):
        for raw in (value.stdout, value.stderr):
            try:
                data = json.loads(raw)
                error = error_of(data)
                if error:return error
            except (TypeError, ValueError):pass
        return {'message': 'DWS command failed'} if getattr(value, 'returncode', None) else {}
    if isinstance(value, dict):
        if isinstance(value.get('error'), dict):return value['error']
        if value.get('success') is False:return value
    return {}


class ReadCooldown(RuntimeError):
    def __init__(self, service, remaining):
        self.error = {'category': 'local_backoff', 'server_key': service,
                      'server_error_code': 'RATE_LIMIT_ERROR', 'local_backoff': True,
                      'retry_after_seconds': max(1, math.ceil(remaining)),
                      'message': '同类钉钉查询正在限流退避，本次未调用接口；稍后按需查询，不循环重试。'}
        super().__init__(json.dumps({'error': self.error}, ensure_ascii=False))


class Traffic:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.RLock()
        self.profiles = {}
        self.cooldowns = {}
        self.poll_after = {}

    def poll_hold(self, cfg):
        with self.lock:
            return max(0,self.poll_after.get(cfg.get('profile'),0)-self.clock())

    def execute(self, args, cfg, call, read_only=False):
        profile, service = cfg['profile'], args[0]
        leaf = ' '.join(args[:2])
        key = (profile, service)
        with self.lock:
            state = self.profiles.setdefault(profile, {'started_at': time.time(), 'leaves': {}})
            counter = state['leaves'].setdefault(leaf, {'calls': 0, 'errors': 0, 'rate_limits': 0, 'deferred': 0})
            cooldown = self.cooldowns.get(key, {})
            remaining = cooldown.get('until', 0) - self.clock()
            if read_only and remaining > 0:
                counter['deferred'] += 1
                raise ReadCooldown(service, remaining)
            counter['calls'] += 1
        try:
            started = self.clock()
            value = call()
        except Exception as exc:
            self.observe(key, counter, error_of(exc) or {'message': type(exc).__name__}, read_only, started)
            raise
        self.observe(key, counter, error_of(value), read_only, started)
        return value

    def observe(self, key, counter, error, read_only, started):
        elapsed = round((self.clock() - started) * 1000)
        with self.lock:
            counter['last_ms'] = elapsed
            reason = error.get('reason')
            if reason in ('command_timeout','request_timeout'):
                counter[reason] = counter.get(reason, 0) + 1
                if key[1] == 'chat':
                    # Only pace periodic reads. User actions, receipts and the
                    # event stream never wait for a failed background poll.
                    self.poll_after[key[0]] = max(self.poll_after.get(key[0], 0),
                                                  self.clock() + retry_delay(error, 20))
            if error:counter['errors'] += 1
            if str(error.get('server_error_code')) in ('RATE_LIMIT_ERROR','430104'):
                counter['rate_limits'] += 1
                # A quote may have hit a limit during its internal IM lookup.
                # Defer background polling only. Never replay a send or block its proof.
                if key[1]=='chat' and str(error.get('server_error_code'))=='430104':
                    self.poll_after[key[0]]=max(self.poll_after.get(key[0],0),self.clock()+retry_delay(error,10))
                    return
                # A send limit does not establish that reads share its quota.
                if read_only:
                    failures = min(5, self.cooldowns.get(key, {}).get('failures', 0) + 1)
                    delay = retry_delay(error, min(900, 60 * 2 ** (failures - 1)))
                    self.cooldowns[key] = {'failures': failures, 'until': self.clock() + delay}
            elif read_only and not error:
                prior = self.cooldowns.get(key)
                if prior and prior['until'] <= self.clock():self.cooldowns.pop(key, None)

    def snapshot(self, cfg):
        with self.lock:
            value = copy.deepcopy(self.profiles.get(cfg['profile'], {'started_at': time.time(), 'leaves': {}}))
            value['unit'] = 'DWS CLI calls in this process; not upstream HTTP request count'
            value['cooldowns'] = {service: max(0, math.ceil(state['until'] - self.clock()))
                                  for (profile, service), state in self.cooldowns.items()
                                  if profile == cfg['profile'] and state['until'] > self.clock()}
            return value


def poll_delay(error, failures):
    """A local CLI deadline is not a rate limit. Respect any server floor."""
    # This schedules the next periodic read, never a retry of a submitted command.
    if (error.get('reason') in ('command_timeout','request_timeout')
            and not error.get('local_backoff') and error.get('server_error_code') != 'RATE_LIMIT_ERROR'):
        return retry_delay(error, min(30, 5 * 2 ** (failures - 1)))
    return retry_delay(error, min(900, 60 * 2 ** (failures - 1)))


class SelfPollSchedule:
    def __init__(self, cfg, clock=time.monotonic):
        self.clock = clock
        self.active = max(5, float(cfg.get('self_test_interval_seconds', 8)))
        self.idle = max(self.active, float(cfg.get('self_test_idle_interval_seconds', 60)))
        self.window = max(self.active, float(cfg.get('self_test_active_window_seconds', 120)))
        self.active_until = 0
        self.failures = 0

    def success(self, accepted):
        self.failures = 0
        if accepted:self.active_until = self.clock() + self.window
        return self.active if self.clock() < self.active_until else self.idle

    def failure(self, error):
        self.failures = min(5, self.failures + 1)
        return poll_delay(error, self.failures)


TRAFFIC = Traffic()
reader = None


def query(vendor, args, cfg, timeout):
    current = reader
    if current is not None:
        return current.run(vendor,args,cfg,timeout,child_env())


def is_read(args):
    return tuple(args[:2]) in {
        ('chat', '+chat-messages'), ('chat', '+messages-resource-download'), ('chat', '+messages-query-send-status'),
        ('chat', '+conversation-info'), ('chat', '+at-me'), ('chat', '+messages-mget'),
        ('chat', '+search-msg'), ('chat', '+chat-members-list'), ('aisearch','person'),
        ('contact','+search-user')} or tuple(args[:3]) in {
            ('chat','message','list-by-ids'), ('chat','message','list-emotion-replies'), ('contact','user','get')}
