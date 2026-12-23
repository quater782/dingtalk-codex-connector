"""Single-profile, bounded OAuth recovery without credentials in UI or logs."""
import threading
import datetime as dt
import time
import re
import json
import os
from pathlib import Path
from dws_traffic import error_of, poll_delay, retry_delay


EXPIRY_REASONS = {'auth_refresh_failed', 'auth_required', 'access_token_expired',
                  'token_expired', 'invalid_access_token', 'invalid_token', 'token_refresh_failed'}
LOGIN_REASONS = {'auth_required', 'login_required', 'not_authenticated',
                 'refresh_token_expired', 'refresh_token_invalid', 'invalid_grant'}
STATUS_FAILURE_REASONS = {'token_refresh_failed', 'auth_refresh_failed',
                          'keychain_unavailable', 'dek_missing', 'ciphertext_key_mismatch'}
REFRESH_REJECTED = 'invalidParameter.authCode.notFound'


def status_result(value):
    """Keep status metadata, never the CLI's credential-bearing diagnostic body.

    DWS 1.0.62/1.0.66 flatten MCPTokenExchangeError into message. Recognize
    only its reviewed rejection code in that exact formatter, not free text.
    """
    result = {key: value[key] for key in (
        'success', 'authenticated', 'token_valid', 'refresh_token_valid',
        'user_id', 'corp_id', 'reason', 'category', 'server_error_code',
        'retryable', 'expires_at', 'refresh_expires_at', 'retry_after_seconds',
        'next_retry_at') if key in value}
    if value.get('reason') in ('token_refresh_failed', 'auth_refresh_failed'):
        message = value.get('message', '')
        legacy_code = isinstance(message, str) and re.search(
            r'MCP token exchange failed: ' + re.escape(REFRESH_REJECTED) + r' - ', message[:10000])
        if value.get('server_error_code') == REFRESH_REJECTED or legacy_code:
            result.update(server_error_code=REFRESH_REJECTED,
                          refresh_token_valid=False, retryable=False)
    return result


def credential_revision():
    """Read DWS's public change marker, never the platform credential store."""
    folder = Path(os.environ.get('DWS_CONFIG_DIR') or Path.home()/'.dws')
    try:
        with (folder/'token.json').open('r', encoding='utf-8-sig') as stream:
            marker = json.loads(stream.read(4096))
        revision = marker.get('revision')
        if isinstance(revision, str) and re.fullmatch(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}', revision):
            return revision
    except (OSError, ValueError, AttributeError):
        pass
    return None  # Old/unreadable markers cannot prove credentials unchanged.


def expired(error):
    """Permission errors and identity mismatches are deliberately excluded."""
    if not isinstance(error, dict):return False
    if error.get('reason') in ('permission_denied','forbidden','profile_not_found','in_flight','cooldown','terminal_hold'):return False
    return error.get('reason') in EXPIRY_REASONS or error.get('category') == 'auth'


class AuthRecovery:
    def __init__(self, cfg, check_status, update, alert, stopped):
        self.cfg, self.check_status, self.update, self.alert, self.stopped = cfg, check_status, update, alert, stopped
        self.lock = threading.RLock()
        self.ready = threading.Event()
        self.ready.set()  # Startup explicitly clears this before its first check.
        self.wake = threading.Event()
        self.state = 'checking'
        self.last_refresh_attempt = 0
        self.notice = ''
        self.generation = 0
        self.next_check_at = 0
        self.failures = 0
        self.unauthenticated_checks = 0
        self.diagnostic = {}
        self.rejected_revision = None

    def publish(self, state, detail):
        self.state = state
        self.update(state, detail)
        if state in ('required', 'mismatch') and self.notice != state:
            self.notice = state
            self.alert('钉钉验证需要处理', detail)

    def record_diagnostic(self, value, exception=None):
        # Never persist arbitrary error messages, OAuth output or credentials.
        self.diagnostic = {key: value[key] for key in
                           ('authenticated', 'token_valid', 'refresh_token_valid', 'retryable')
                           if isinstance(value.get(key), bool)}
        for key in ('reason', 'category', 'server_error_code'):
            item = value.get(key)
            if isinstance(item, str) and re.fullmatch(r'[a-zA-Z0-9_.-]{1,80}', item):
                self.diagnostic[key] = item
        if exception:self.diagnostic['exception_type'] = type(exception).__name__
        for key in ('expires_at','refresh_expires_at'):
            item=value.get(key)
            if isinstance(item,str) and re.fullmatch(r'[0-9T:+.Z-]{10,45}',item):self.diagnostic[key]=item

    def defer(self, required=False, error=None, revision=None):
        self.ready.clear()
        self.failures = min(self.failures + 1, 5)
        delay = retry_delay(error or {}, 300) if required else poll_delay(error or {}, self.failures)
        if self.state=='refreshing':
            # A rejected credential may already be undergoing renewal.
            delay=max(60,delay)
        self.next_check_at = time.monotonic() + delay
        self.diagnostic['next_check_seconds'] = delay
        if required:
            if (error or {}).get('server_error_code') == REFRESH_REJECTED:
                self.rejected_revision = revision
                self.diagnostic['waiting_for_local_login'] = revision is not None
                self.publish('required', '钉钉服务端已拒绝当前刷新凭证，自动续期无法恢复。请点击「钉钉验证」重新授权；检测到本机新登录后自动继续。')
            else:
                self.publish('required', '钉钉登录已失效，请点击「钉钉验证」完成一次授权；也会定期检查本机登录态，恢复后自动继续。')
        else:
            self.publish('check_failed', '暂时无法核验钉钉登录状态，后台将自动复查，暂不需要重新授权。')

    def request_refresh(self, error):
        if not expired(error):return False
        with self.lock:
            self.ready.clear()
            if self.state in ('required', 'mismatch', 'login', 'refreshing'):return True
            if self.state == 'check_failed' and time.monotonic() < self.next_check_at:return True
            # Several consumers may reject the same old token concurrently.
            # Coalesce them into one probe; a cooldown is not a login failure.
            self.next_check_at = max(time.monotonic(), self.last_refresh_attempt + 30)
            self.publish('refreshing', '正在检查本机钉钉登录态并自动续期。')
            self.wake.set()
        return True

    def check(self, force=False, login_pending=False):
        with self.lock:
            if self.stopped():return False
            revision = credential_revision()
            if not force:
                if self.state in ('mismatch', 'login'):return False
                if self.rejected_revision is not None:
                    # auth status itself makes a refresh request. Do not keep
                    # presenting the same rejected credential to the server.
                    if revision == self.rejected_revision:return False
                    if revision is not None:self.next_check_at = 0
                if time.monotonic() < self.next_check_at:return False
            self.rejected_revision = None
            self._checked_marker = None
            recovering = self.state == 'refreshing'
            if recovering:self.last_refresh_attempt = time.monotonic()
            try:
                # DWS refreshes only this token slot when necessary. No profile
                # switch, auth reset, recommend scopes or repeated login loop.
                result = self.check_status()
                if self.stopped():return False
                if not isinstance(result, dict):raise ValueError('Invalid auth status response')
                result = status_result(result)
                self.record_diagnostic(result)
                if result.get('authenticated') is False or result.get('token_valid') is False:
                    if login_pending:return False
                    reason = result.get('reason')
                    self.unauthenticated_checks += 1
                    self.defer(required=result.get('retryable') is not True and
                               result.get('refresh_token_valid') is not True and
                               (reason not in STATUS_FAILURE_REASONS or result.get('refresh_token_valid') is False) and
                               (reason in LOGIN_REASONS or result.get('refresh_token_valid') is False or
                                (not reason and (force or self.unauthenticated_checks >= 2))), error=result, revision=revision)
                    return False
                if result.get('authenticated') is not True:raise ValueError('Missing authentication status')
                corp = self.cfg['profile'].split(':')[0]
                if result.get('user_id') != self.cfg['self_user_id'] or result.get('corp_id', corp) != corp:
                    self.ready.clear()
                    self.publish('mismatch', '验证账号与工作台配置不符。请使用本人账号和原组织重新验证。')
                    return False
                if not self.ready.is_set():self.generation += 1
                self.ready.set()
                self.notice = ''
                self.failures = 0
                self.unauthenticated_checks = 0
                self.next_check_at = 0
                self.publish('ready', '钉钉登录有效，自动续期并同步本机登录状态。')
                return True
            except Exception as exc:
                error = error_of(exc)
                if not isinstance(error, dict):error = {}
                error = status_result(error)
                self.unauthenticated_checks = 0
                self.record_diagnostic(error, exc)
                if login_pending:return False
                self.defer(required=(error.get('reason') in LOGIN_REASONS or error.get('refresh_token_valid') is False)
                           and error.get('retryable') is not True,error=error,revision=revision)
                return False

    def wait_ready(self):
        while not self.stopped():
            if self.ready.wait(.25):return not self.stopped()
        return False

    def periodic_check(self):
        # Only scheduled probes may reuse a recent, verified status. Login,
        # reconnect, credential rotation and server rejections bypass this.
        with self.lock:
            marker=credential_revision()
            if (marker and marker==getattr(self,'_checked_marker',None)
                    and self.state=='ready' and self.ready.is_set()
                    and time.monotonic()<self._probe_due):
                return
            self._checked_marker=None
            if not self.check() or not marker:return
            try:
                expiry=dt.datetime.fromisoformat(self.diagnostic['expires_at'].replace('Z','+00:00'))
            except (ValueError,KeyError):return
            if expiry.tzinfo and expiry.timestamp()-time.time()>360:
                self._probe_due=time.monotonic()+175
                self._checked_marker=marker

    def worker(self):
        while not self.stopped():
            self.wake.clear()
            self.periodic_check()
            end = time.monotonic() + 60
            if self.next_check_at > time.monotonic():end = min(end, self.next_check_at)
            while not self.stopped() and time.monotonic() < end:
                if self.wake.wait(.25):break
