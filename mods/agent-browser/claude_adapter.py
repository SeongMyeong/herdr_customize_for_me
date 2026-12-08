"""Read Claude Code's session-scoped public transcript and lifecycle hooks."""

import fcntl
import json
import os
import re
import tempfile
import time
from collections import deque
from pathlib import Path
from typing import Optional

from reply_state import asks_for_reply

HOOK_EVENTS = ['SessionStart', 'SubagentStart', 'SubagentStop', 'PostToolUse', 'PreToolUse',
               'PostToolUseFailure', 'PermissionRequest', 'UserPromptSubmit', 'Stop', 'StopFailure']
_INTERACTIVE = ('AskUserQuestion', 'ExitPlanMode')
_IDENTIFIER = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,191}')
_TRANSCRIPT_CONTEXT = re.compile(
    r'<(system-reminder|local-command-(?:stdout|stderr|caveat))>.*?(?:</\1>|\Z)', re.DOTALL)
_MAX_DETAIL = 80


def _id(value):
    return value if isinstance(value, str) and _IDENTIFIER.fullmatch(value) else None


def _text(value, limit=4000):
    if not isinstance(value, str):
        return ''
    return ' '.join(''.join(c if c.isprintable() else ' ' for c in value[:limit]).split())


def _state_path(session):
    home = Path(os.environ.get('HERDR_APP_HOME', '~/.config/herdr-app')).expanduser()
    return home / 'data' / 'agent-browser' / 'claude' / (session + '.json')


def _read_state(path):
    try:
        with path.open(encoding='utf8') as stream:
            return json.load(stream)
    except FileNotFoundError:
        return {'agents': {}}


def _project(event, session):
    value = event.get('transcript_path')
    if isinstance(value, str) and value and '\x00' not in value:
        path = Path.home() / value[2:] if value.startswith('~/') else Path(value)
        if (path.is_absolute() and path.name == session + '.jsonl'
                and path.parent.parent.name == 'projects' and '..' not in path.parts):
            return str(path.parent)
    return None


def _event_fields(event, session):
    name = event['hook_event_name']
    agent = _id(event.get('agent_id'))
    if name == 'UserPromptSubmit':
        return agent or session, {'status': 'working'}
    if name in ('Stop', 'StopFailure'):
        return agent or session, {'status': 'done' if name == 'Stop' else 'error'}
    if name in ('SubagentStart', 'SubagentStop'):
        fields = {'kind': _text(event.get('agent_type'), 160),
                  'status': 'working' if name == 'SubagentStart' else 'done'}
        if name == 'SubagentStop':
            fields['final'] = _text(event.get('last_assistant_message'))
        return agent, fields

    tool = event.get('tool_name')
    if name == 'PermissionRequest' or (name == 'PreToolUse' and tool in _INTERACTIVE):
        if _text(tool, 160):
            return agent or session, {'request': _text(tool, 160)}
        return None, {}
    if (name == 'PostToolUseFailure' and _text(tool, 160)) or (name == 'PostToolUse' and tool in _INTERACTIVE):
        return agent or session, {'answered': tool}
    args = event.get('tool_input')
    if not isinstance(args, dict):
        return None, {}
    if name != 'PostToolUse':
        return None, {}
    if tool == 'SubagentHandback':
        return agent, {'report': _text(args.get('message'))}
    response = event.get('tool_response')
    if tool not in ('Agent', 'Task') or not isinstance(response, dict):
        return None, {}
    child = _id(response.get('agentId'))
    if response.get('status') not in ('async_launched', 'completed') or not child or child in (agent, session):
        return None, {}
    status = 'done' if response['status'] == 'completed' else 'working'
    fields = {'parent': agent or session, 'task': _text(args.get('description'), 240),
              'kind': _text(args.get('subagent_type'), 160), 'status': status}
    if status == 'done' and isinstance(response.get('content'), list):
        fields['result'] = _text(' '.join(_text(b.get('text')) for b in response['content']
                                          if isinstance(b, dict) and b.get('type') == 'text'))
    return child, fields


def _merge(agent, fields, event, path, actor):
    # prompt_id identifies a resumed turn. Within one turn a delayed launch
    # acknowledgement or repeated start must not reopen a finished worker.
    turns = agent.setdefault('turns', [])
    prompt = _id(event.get('prompt_id'))
    new_turn = prompt and (not turns or prompt != turns[-1])
    if new_turn:
        if prompt in turns:
            return
        for key in ('status', 'pending', 'reply'):
            agent.pop(key, None)
        turns.append(prompt)

    name = event['hook_event_name']
    session = event['session_id']
    request = fields.pop('request', None)
    answered = fields.pop('answered', None)
    if agent.get('status') in ('done', 'error') and name != 'UserPromptSubmit':
        if request or answered:
            return
        if fields.get('status') == 'working':
            fields.pop('status')
    finished = fields.get('status') in ('done', 'error')
    if name == 'Stop' and actor is None:
        final = event.get('last_assistant_message')
        if isinstance(final, str):
            agent['reply'] = asks_for_reply(final)
        else:
            _, agent['reply'] = _reply_state(path, session, actor, agent)
    elif finished or name == 'UserPromptSubmit' or request:
        agent.pop('reply', None)
    if new_turn or finished or name == 'UserPromptSubmit' or request or answered:
        # The transcript can still end with a preceding turn at hook time.
        agent['offset'] = path.stat().st_size if path and path.is_file() else 0
    if finished or name == 'UserPromptSubmit':
        agent.pop('pending', None)
    if request or answered:
        pending = agent.setdefault('pending', {})
        call = _id(event.get('tool_use_id'))
        if request:
            if not call:
                call = _matching_call(path, session, actor, request, event.get('tool_input'))
            if call or request not in pending.values():
                pending[call or '?' + request] = request
        else:
            pending.pop(call, None)
            pending.pop('?' + answered, None)
        agent.setdefault('status', 'working')
    if actor and (request or fields.get('status') == 'working'):
        agent['activeAt'] = time.time_ns()
    agent.update((k, v) for k, v in fields.items() if v)


def record(event: dict):
    """Persist only the documented fields needed to identify and display work."""
    if not isinstance(event, dict) or event.get('hook_event_name') not in HOOK_EVENTS:
        return
    session = _id(event.get('session_id'))
    if not session:
        return
    project = _project(event, session)
    agent, fields = None, {}
    if event['hook_event_name'] != 'SessionStart':
        agent, fields = _event_fields(event, session)
        if (not agent or (event.get('agent_id') is not None and
                          (not _id(event['agent_id']) or event['agent_id'] == session))):
            return
    elif not project:
        return

    path = _state_path(session)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = os.open(path.with_suffix('.lock'), os.O_WRONLY | os.O_CREAT, 0o600)
    with os.fdopen(lock, 'w') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        state = _read_state(path)
        if project:
            state['project'] = project
        if agent:
            actor = None if agent == session else agent
            if event['hook_event_name'] == 'PostToolUseFailure':
                existing = state['agents'].get(actor, {}) if actor else state.get('root', {})
                if fields.get('answered') not in existing.get('pending', {}).values():
                    return
            entry = state['agents'].setdefault(actor, {}) if actor else state.setdefault('root', {})
            transcript = None
            if state.get('project'):
                directory = Path(state['project'])
                if not actor:
                    transcript = directory / (session + '.jsonl')
                else:
                    transcript = next((p for a, p in _transcripts(directory, session) if a == actor), None)
            _merge(entry, fields, event, transcript, actor)
        # Readers always see a complete snapshot, including during parallel hooks.
        with tempfile.NamedTemporaryFile('w', dir=path.parent, delete=False, encoding='utf8') as tmp:
            try:
                json.dump(state, tmp, ensure_ascii=False)
                tmp.flush()
                os.replace(tmp.name, path)
            finally:
                Path(tmp.name).unlink(missing_ok=True)


def _find_project(state, session):
    if state.get('project'):
        return Path(state['project'])
    config = Path(os.environ.get('CLAUDE_CONFIG_DIR', '~/.claude')).expanduser()
    projects = config / 'projects'
    try:
        matches = [p for p in projects.iterdir() if not p.is_symlink() and
                   ((p / session).is_dir() or (p / (session + '.jsonl')).is_file())]
    except OSError:
        return None
    return matches[0] if len(matches) == 1 else None


def _metadata(path):
    meta = path.with_suffix('.meta.json')
    if not meta.is_symlink() and meta.is_file():
        try:
            with meta.open('rb') as stream:
                value = json.loads(stream.read(65536))
                if isinstance(value, dict):
                    value['mtime'] = os.fstat(stream.fileno()).st_mtime_ns
                    return value
        except (OSError, ValueError):
            pass
    return {}


def _rows(path, session, agent, head=False, minimum=0):
    """Read a bounded window, allowing incomplete last lines and large tool results."""
    if not path or path.is_symlink() or not path.is_file():
        return
    try:
        with path.open('rb') as stream:
            size = stream.seek(0, os.SEEK_END)
            limit = 65536 if head else 1024 * 1024
            offset = 0 if head else max(minimum, size - limit)
            stream.seek(offset)
            data = stream.read(limit)
        if offset > minimum:
            first, sep, data = data.partition(b'\n')
            offset += len(first) + len(sep)
    except OSError:
        return
    for line in data.splitlines(keepends=True):
        start = offset
        offset += len(line)
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if (not isinstance(row, dict) or row.get('sessionId') != session
                or row.get('agentId') != agent or row.get('isMeta') or row.get('isCompactSummary')
                or (agent is None and row.get('isSidechain'))):
            continue
        role = row.get('type')
        message = row.get('message')
        if role not in ('user', 'assistant') or not isinstance(message, dict) or message.get('role') != role:
            continue
        blocks = message.get('content')
        if isinstance(blocks, str):
            blocks = [{'type': 'text', 'text': blocks}]
        if not isinstance(blocks, list):
            continue
        yield start, role, message, [b for b in blocks if isinstance(b, dict)]


def _messages(path, session, agent, head=False):
    for _, role, _, blocks in _rows(path, session, agent, head):
        for block in blocks:
            if block.get('type') == 'text':
                raw = block.get('text')
                if role == 'user' and isinstance(raw, str):
                    raw = _TRANSCRIPT_CONTEXT.sub('', raw)
                body = _text(raw)
                if body:
                    yield role, body
            elif role == 'assistant' and block.get('type') == 'tool_use':
                name = _text(block.get('name'), 160)
                if name == 'SubagentHandback' and isinstance(block.get('input'), dict):
                    body = _text(block['input'].get('message'))
                    if body:
                        yield 'assistant', body
                elif name:
                    yield 'tool', name


def _matching_call(path, session, agent, tool, args):
    # PermissionRequest omits tool_use_id. Only bind it to a matching open call.
    matches = {}
    for _, role, _, blocks in _rows(path, session, agent):
        for b in blocks:
            if (role == 'assistant' and b.get('type') == 'tool_use'
                    and b.get('name') == tool and b.get('input') == args):
                call = _id(b.get('id'))
                if call:
                    matches[call] = True
            elif role == 'user' and b.get('type') == 'tool_result':
                matches.pop(_id(b.get('tool_use_id')), None)
    return next(reversed(matches), None)


def _reply_state(path, session, actor, entry):
    pending = dict(entry.get('pending', {}))
    reply = entry.get('reply', False)
    offset = entry.get('offset', 0)
    names = {}
    for start, role, message, blocks in _rows(path, session, actor, minimum=0 if pending else offset):
        current = start >= offset
        public = []
        for block in blocks:
            kind = block.get('type')
            if role == 'assistant' and kind == 'tool_use':
                call, name = _id(block.get('id')), block.get('name')
                if call and isinstance(name, str):
                    names[call] = name
                    if current and name in _INTERACTIVE:
                        pending[call] = name
                if current:
                    reply = False
            elif role == 'user' and kind == 'tool_result':
                call = _id(block.get('tool_use_id'))
                pending.pop(call, None)
                if current and call in names:
                    pending.pop('?' + names[call], None)
            elif current and kind == 'text' and isinstance(block.get('text'), str):
                public.append(block['text'])
        if role == 'user' and _TRANSCRIPT_CONTEXT.sub('', ' '.join(public)).strip():
            pending.clear()
            reply = False
        elif role == 'assistant' and public:
            if message.get('stop_reason') == 'end_turn':
                pending.clear()
                reply = actor is None and asks_for_reply('\n'.join(public))
            else:
                reply = False
    return bool(pending), reply


def _transcripts(project, session):
    session_dir = project / session
    subagents = session_dir / 'subagents'
    if session_dir.is_symlink() or subagents.is_symlink():
        return
    # Workflow agents can have an extra directory under subagents/.
    for path in sorted(subagents.rglob('agent-*.jsonl')):
        agent = _id(path.stem[6:])
        if agent and agent != session and not path.is_symlink() and path.is_file():
            yield agent, path


def snapshot(session: str, detail: Optional[str] = None) -> dict:
    """Return children for this session and public activity for the selected id."""
    result = {'nodes': [], 'detail': []}
    if not _id(session):
        return result
    state = _read_state(_state_path(session))
    project = _find_project(state, session)
    agents = state['agents']
    paths = {}
    if project is not None:
        for agent, path in _transcripts(project, session):
            paths[agent] = path
            entry = agents.setdefault(agent, {})
            meta = _metadata(path)
            task = _text(meta.get('description'), 240)
            if not task and not entry.get('task'):
                task = next((v[:240] for role, v in _messages(path, session, agent, True)
                             if role == 'user'), '')
            if task:
                entry['task'] = task
            entry['parent'] = _id(meta.get('parentAgentId')) or entry.get('parent') or session
            entry['kind'] = _text(meta.get('agentType'), 160) or entry.get('kind')
            if meta.get('finished') is True and meta['mtime'] >= entry.get('activeAt', 0):
                entry['status'] = 'done'

    root_path = project / (session + '.jsonl') if project else None
    if any(_reply_state(root_path, session, None, state.get('root', {}))):
        result['rootStatus'] = 'blocked'
    for agent, entry in agents.items():
        status = entry.get('status', 'unknown')
        if status not in ('done', 'error') and any(_reply_state(paths.get(agent), session, agent, entry)):
            status = 'blocked'
        result['nodes'].append({'id': agent, 'parent': entry.get('parent', session),
                                'title': entry.get('task') or entry.get('kind') or agent,
                                'status': status})
    if not detail or (detail != session and detail not in agents):
        return result
    entry = agents.get(detail, {})
    path = paths.get(detail)
    if detail == session:
        path = root_path
    messages = deque(maxlen=_MAX_DETAIL)
    if path:
        agent = None if detail == session else detail
        messages.extend(_messages(path, session, agent))
    for key in ('report', 'result', 'final'):
        body = entry.get(key)
        if body and ('assistant', body) not in messages:
            messages.append(('assistant', body))
    labels = {'user': '요청', 'assistant': 'Claude', 'tool': '도구'}
    if entry.get('task'):
        result['detail'].append('작업 · ' + entry['task'])
    result['detail'].extend(f'{labels[role]} · {body}' for role, body in messages)
    return result
