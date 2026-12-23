"""Bind native, directly spawned children to one existing conversation turn.

Only app-server notifications establish lineage. This module performs no RPC,
I/O, tool execution, or authorization refresh based on a child's request.
"""
from __future__ import annotations

import threading


class ChildScopes:
    def __init__(self, root_lookup):
        self.root_lookup = root_lookup
        self.lock = threading.RLock()
        self.roots = {}
        self.children = {}

    @staticmethod
    def _turn(params):
        return params.get('turnId') or (params.get('turn') or {}).get('id')

    @staticmethod
    def _snapshot(session, turn):
        return {
            'turn': turn,
            'revision': session.input_revision,
            'steering': bool(session.steering),
            'reply_generation': session.reply_generation,
            'scope_generation': session.scope_generation,
        }

    @staticmethod
    def _current(binding, session):
        context = binding['context']
        return (session is binding['session']
                and session.thread_id == binding['root']
                and session.turn_id == context['turn']
                and session.input_revision == context['revision']
                and not context['steering'] and not session.steering
                and session.reply_generation == context['reply_generation']
                and session.scope_generation == context['scope_generation'])

    def _register(self, child_id, root_id, turn):
        # Lookups precede the registry lock; the engine may use its own lock.
        session = self.root_lookup(root_id)
        child_is_root = self.root_lookup(child_id) if child_id else None
        if not child_id or child_id == root_id or session is None or child_is_root is not None:
            return
        with self.lock:
            existing = self.children.get(child_id)
            if existing:
                if existing['root'] != root_id or existing['session'] is not session:
                    existing['revoked'] = True
                # Repeated lifecycle notifications never refresh a delegation.
                return
            active_turn = self.roots.get(root_id)
            if not turn or active_turn != turn or session.turn_id != turn or session.steering:
                return
            self.children[child_id] = {
                'root': root_id, 'session': session,
                'context': self._snapshot(session, turn),
                'turn': None, 'active': False, 'revoked': False,
            }

    def observe(self, message):
        """Synchronous reader callback. Only trusted protocol metadata is read."""
        method, params = message.get('method'), message.get('params') or {}
        thread_id = params.get('threadId')
        turn = self._turn(params)
        root = self.root_lookup(thread_id) if thread_id else None
        if method == 'turn/started':
            with self.lock:
                if root is not None:
                    self.roots[thread_id] = turn
                    for binding in self.children.values():
                        if binding['root'] == thread_id and binding['context']['turn'] != turn:
                            binding['revoked'] = True
                else:
                    binding = self.children.get(thread_id)
                    if binding and not binding['revoked'] and self._current(binding, binding['session']):
                        binding['turn'], binding['active'] = turn, bool(turn)
            return
        if method in ('turn/completed', 'thread/closed'):
            with self.lock:
                if method == 'thread/closed' or self.roots.get(thread_id) == turn:
                    self.roots.pop(thread_id, None)
                    for binding in self.children.values():
                        if binding['root'] == thread_id:
                            binding['revoked'] = True
                binding = self.children.get(thread_id)
                if binding and (method == 'thread/closed' or binding['turn'] == turn):
                    binding['active'] = False
                    if method == 'thread/closed':
                        binding['revoked'] = True
            return
        if method in ('item/started', 'item/completed'):
            item = params.get('item') or {}
            if root is not None and item.get('type') == 'subAgentActivity' and item.get('kind') == 'started':
                self._register(item.get('agentThreadId'), thread_id, turn)
            return
        if method == 'thread/started':
            thread = params.get('thread') or {}
            child_id, parent = thread.get('id'), thread.get('parentThreadId')
            source = thread.get('source') or {}
            sub = source.get('subAgent') if isinstance(source, dict) else None
            if sub is not None:
                if not isinstance(sub, dict) or not isinstance(sub.get('thread_spawn'), dict):
                    return
                spawn_parent = sub['thread_spawn'].get('parent_thread_id')
                if parent and parent != spawn_parent:
                    return
                parent = parent or spawn_parent
            if parent:
                with self.lock:
                    active_turn = self.roots.get(parent)
                self._register(child_id, parent, active_turn)

    def request_context(self, params):
        """Return the frozen root context; never substitute current revisions."""
        with self.lock:
            binding = self.children.get(params.get('threadId'))
            if binding is None:
                return None
            return {**binding['context'], '_child_thread': params.get('threadId'),
                    '_child_turn': self._turn(params)}

    def resolve(self, params):
        """Return a root-bound call, None for a non-child, or reject stale work."""
        child_id = params.get('threadId')
        with self.lock:
            binding = self.children.get(child_id)
            if binding is None:
                return None
            binding = {**binding, 'context': dict(binding['context'])}
            root_turn = self.roots.get(binding['root'])
        session = self.root_lookup(binding['root'])
        child_turn = params.get('turnId')
        if (binding['revoked'] or not binding['active'] or not child_turn
                or child_turn != binding['turn'] or root_turn != binding['context']['turn']
                or not self._current(binding, session)):
            raise ValueError('子 Agent 的原会话授权或活动轮次已过期')
        context = binding['context']
        captured = params.get('_send_context')
        if captured is not None:
            if any(captured.get(key) != context[key] for key in ('turn', 'revision', 'steering')):
                raise ValueError('子 Agent 工具的绑定上下文已过期')
            if captured.get('_child_thread', child_id) != child_id or captured.get('_child_turn', child_turn) != child_turn:
                raise ValueError('子 Agent 工具不属于当前子轮次')
        call_id = params.get('callId')
        if params.get('requestMethod') and not call_id:
            # Native approval requests carry itemId instead of dynamic callId.
            # The engine only declines these for children; do not hide that
            # explicit denial behind an unrelated missing-call-id error.
            call_id = 'request:' + str(params.get('itemId') or params['requestMethod'])
        if not isinstance(call_id, str) or not call_id:
            raise ValueError('子 Agent 工具缺少调用标识')
        mapped = {**params, 'turnId': context['turn'],
                  'callId': 'child:' + child_id + ':' + child_turn + ':' + call_id,
                  '_child_thread': child_id, '_child_turn': child_turn,
                  '_send_context': {**context, '_child_thread': child_id, '_child_turn': child_turn}}
        return session, mapped

    def active(self, session):
        with self.lock:
            return [(child_id, binding['turn']) for child_id, binding in self.children.items()
                    if binding['session'] is session and binding['active']]

    def ensure_current(self, session, context):
        """Final execution fence; safe while the caller holds its store lock.

        Do not call root_lookup here: its engine lock would invert the lock
        order used by consultation persistence and final send launch guards.
        """
        with self.lock:
            binding = self.children.get(context.get('_child_thread'))
            if (binding is None or binding['revoked'] or not binding['active']
                    or context.get('_child_turn') != binding['turn']
                    or self.roots.get(binding['root']) != binding['context']['turn']
                    or not self._current(binding, session)
                    or any(context.get(key) != binding['context'][key]
                           for key in ('turn', 'revision', 'steering'))):
                raise ValueError('子 Agent 的原会话授权或活动轮次已过期，未执行操作')

    def revoke(self, session):
        with self.lock:
            for binding in self.children.values():
                if binding['session'] is session:
                    binding['revoked'] = True
