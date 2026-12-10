"""Small stdlib bridge between a Herdr view, CLI sessions and provider adapters."""
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import sys

HERE = Path(__file__).resolve()
KEY = 'agent-browser.'


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def hc_binary():
    return shutil.which('hc') or str(Path.home() / '.local/bin/hc')


def label(address, values):
    args = [KEY + key + '=' + value for key, value in values.items()]
    subprocess.run([hc_binary(), 'label', address, *args], check=True, timeout=3,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def terminal_for(address):
    proc = subprocess.run([hc_binary(), 'get', address, '--json'], check=True, timeout=3,
                          text=True, capture_output=True)
    result = json.loads(proc.stdout)
    return result.get('terminal', result)


def labels_for(address):
    return terminal_for(address).get('labels') or {}


def process_action(address, program, stop=None):
    import processes
    if not re.fullmatch(r't[0-9a-z]+', address) or not program:
        raise ValueError('로컬 에이전트 터미널을 선택하세요.')
    terminal = terminal_for(address)
    if terminal.get('address') != address:
        raise ValueError('에이전트 터미널 주소가 변경되었습니다.')
    if stop is None:
        return {'machine': socket.gethostname(), 'processes': processes.owned_processes(terminal, program)}
    pid, identity, mode = stop
    if mode not in ('term', 'kill'):
        raise ValueError('종료 방식이 올바르지 않습니다.')
    processes.stop_process(terminal, program, int(pid), identity, force=mode == 'kill')


def hook(adapter, event):
    address = os.environ.get('HC_TERMINAL_ID')
    if not address or os.environ.get('HERDR_BROWSER_ADAPTER', adapter) != adapter:
        return
    session = event.get('session_id')
    if not isinstance(session, str) or not session:
        return
    if adapter == 'claude':
        import claude_adapter
        claude_adapter.record(event)
    if event.get('hook_event_name') != 'SessionStart' or event.get('agent_id'):
        return
    # A nested CLI launched via a Codex shell tool inherits its caller's thread ID.
    inside = os.environ.get('CODEX_THREAD_ID')
    if adapter == 'codex' and inside and inside != session:
        return
    token = os.environ.get('HERDR_BROWSER_RUN', '')
    field = 'session.' + token if token else 'session'
    if token:
        labels = labels_for(address)
        if labels.get(KEY + 'run') != token:
            return
        if labels.get(KEY + field) and event.get('source', 'startup') == 'startup':
            return
    label(address, {field: compact([adapter, token, session])})


def claude_argv(argv):
    plugin = HERE.parent / 'claude-hooks'
    return [argv[0], '--plugin-dir', str(plugin), *argv[1:]]


def launch(profile_id, adapter, argv):
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
        raise ValueError('실행 명령 형식이 올바르지 않습니다.')
    if adapter == 'claude':
        os.environ['HERDR_BROWSER_BRIDGE'] = str(HERE)
        os.environ['HERDR_BROWSER_PYTHON'] = sys.executable
        argv = claude_argv(argv)
    token = secrets.token_hex(12)
    os.environ['HERDR_BROWSER_RUN'] = token
    os.environ['HERDR_BROWSER_ADAPTER'] = adapter
    address = os.environ.get('HC_TERMINAL_ID')
    if address:
        try:
            label(address, {'profile': profile_id, 'run': token, 'session': ''})
        except (OSError, subprocess.SubprocessError):
            print('Herdr 세션을 자동 연결하지 못했습니다. 사이드바에서 연결할 수 있습니다.', file=sys.stderr)
    binary = argv[0]
    if '/' not in binary and not shutil.which(binary):
        candidate = Path.home() / '.local' / 'bin' / binary
        if os.access(candidate, os.X_OK):
            binary = str(candidate)
    os.execvp(binary, argv)


def snapshot(adapter, session, detail, executable=''):
    if not session:
        raise ValueError('세션 ID가 필요합니다.')
    if adapter == 'external':
        if not os.path.isabs(executable):
            raise ValueError('어댑터 실행 파일의 절대 경로를 입력하세요.')
        request = {'version': 1, 'session': session, 'detail': detail}
        result = subprocess.run([executable], input=compact(request), text=True,
                                capture_output=True, timeout=9, check=False)
        if result.returncode:
            raise ValueError('외부 어댑터가 종료되었습니다 (코드 %s).' % result.returncode)
        data = json.loads(result.stdout)
    elif adapter == 'codex':
        import codex_adapter
        data = codex_adapter.snapshot(session, detail, executable=executable or 'codex')
    elif adapter == 'claude':
        import claude_adapter
        data = claude_adapter.snapshot(session, detail)
    else:
        raise ValueError('등록되지 않은 어댑터입니다.')
    if not isinstance(data, dict) or not isinstance(data.get('nodes'), list) or not isinstance(data.get('detail'), list):
        raise ValueError('어댑터 응답에는 nodes와 detail 배열이 필요합니다.')
    return data


def main(args):
    os.environ.setdefault('HERDR_APP_HOME', str(HERE.parents[2]))
    action, *args = args
    if action == 'hook':
        hook(args[0], json.load(sys.stdin))
    elif action == 'launch':
        launch(args[0], args[1], json.loads(args[2]))
    elif action == 'snapshot':
        print(compact(snapshot(args[0], args[1], args[2] or None, args[3])))
    elif action == 'process-list':
        print(compact(process_action(*args)))
    elif action == 'process-stop':
        process_action(args[0], args[1], stop=args[2:])
    else:
        raise ValueError('Unknown command: ' + action)


if __name__ == '__main__':
    try:
        main(sys.argv[1:])
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as error:
        print(str(error), file=sys.stderr)
        # A monitoring hook must never interrupt the agent's own session.
        sys.exit(0 if sys.argv[1:2] == ['hook'] else 1)
