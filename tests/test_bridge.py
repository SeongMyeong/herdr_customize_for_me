import importlib.util
import io
import json
import os
from pathlib import Path
import signal
import sys
import tempfile
import unittest
from unittest.mock import patch

MOD = Path(__file__).resolve().parents[1] / 'mods' / 'agent-browser'
sys.path.insert(0, str(MOD))


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec('bridge'), 'bridge entry point is missing')
        import bridge
        self.bridge = bridge

    def test_session_hook_binds_exact_run(self):
        event = {'hook_event_name': 'SessionStart', 'session_id': 'root-b'}
        env = {'HC_TERMINAL_ID': 't3', 'HERDR_BROWSER_RUN': 'run-b'}
        with patch.dict(os.environ, env, clear=True), patch.object(self.bridge, 'labels_for', return_value={'agent-browser.run':'run-b'}), patch.object(self.bridge, 'label') as label:
            self.bridge.hook('codex', event)
            label.assert_called_once_with('t3', {'session.run-b': json.dumps(['codex','run-b','root-b'],separators=(',',':'))})

    def test_session_hook_outside_herdr_does_nothing(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(self.bridge, 'label') as label:
            self.bridge.hook('codex', {'session_id': 'outside', 'hook_event_name':'SessionStart'})
            label.assert_not_called()

    def test_external_adapter_receives_only_requested_session_and_detail(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'my adapter'
            path.write_text('#!' + sys.executable + '\nimport json, sys\nr=json.load(sys.stdin)\nprint(json.dumps({"nodes":[],"detail":[r["session"],r["detail"]]}))\n')
            path.chmod(0o700)
            result = self.bridge.snapshot('external', 'A', 'B', str(path))
            self.assertEqual(result, {'nodes': [], 'detail':['A','B']})

    def test_process_list_uses_agent_ancestry_and_only_its_detached_jobs(self):
        terminal = {'address': 't3', 'state': 'live', 'pid': 50,
                    'foreground': {'pid': 60, 'name': 'codex'},
                    'labels': {'agent-browser.run': 'ab' * 12}}
        table = '\n'.join(f'{pid} {parent} {group} 501 Wed Dec  9 13:06:59 2026 S {command}'
                          for pid, parent, group, command in [
                              (50, 1, 50, '/bin/zsh'), (60, 50, 60, 'codex'),
                              (61, 60, 60, '/opt/codex'), (70, 61, 70, 'npm run dev'),
                              (71, 70, 70, 'node vite'), (80, 50, 80, 'node unrelated-in-same-shell'),
                              (90, 1, 90, 'node orphan-from-this-agent'), (91, 90, 90, 'node worker'),
                              (99, 1, 99, 'node other-agent')])
        import processes
        with patch.object(processes.os, 'geteuid', return_value=501), \
                patch.object(processes, 'process_table', return_value=processes.parse_table(table)), \
                patch.object(processes, 'process_version', side_effect=str), \
                patch.object(processes, 'has_run_token', side_effect=lambda pid, token: pid == 90):
            rows = processes.owned_processes(terminal, 'codex')
        self.assertEqual([(row['pid'], row['command']) for row in rows], [
            (70, 'npm run dev'), (71, 'node vite'), (90, 'node orphan-from-this-agent'), (91, 'node worker')])

    def test_process_list_protects_the_agent_and_launcher_when_wrapped(self):
        import processes
        terminal = {'state': 'live', 'pid': 50, 'foreground': {'pid': 50, 'name': 'npm'},
                    'labels': {'agent-browser.run': 'ab' * 12}}
        table = '\n'.join(f'{pid} {parent} 50 501 Wed Dec  9 13:06:59 2026 S {command}'
                          for pid, parent, command in [(50, 1, 'npm exec @openai/codex'), (60, 50, 'sh -c codex'),
                                                       (70, 60, '/path/to/codex'), (80, 70, 'node vite')])
        with patch.object(processes.os, 'geteuid', return_value=501), \
                patch.object(processes, 'process_table', return_value=processes.parse_table(table)), \
                patch.object(processes, 'process_version', side_effect=str), \
                patch.object(processes, 'has_run_token', return_value=False):
            self.assertEqual([row['pid'] for row in processes.owned_processes(terminal, 'codex')], [80])

    def test_process_stop_checks_ownership_and_pid_identity_before_signaling(self):
        import processes
        terminal = {'address': 't3', 'state': 'live', 'pid': 50, 'foreground': {'pid': 50, 'name': 'codex'}}
        table = processes.parse_table('50 1 50 501 Wed Dec  9 13:06:59 2026 S codex\n'
                                       '70 50 70 501 Wed Dec  9 13:07:59 2026 S node vite\n'
                                       '71 1 71 501 Wed Dec  9 13:07:59 2026 S node other')
        versions = {70: '100'}
        with patch.object(processes.os, 'geteuid', return_value=501), \
                patch.object(processes, 'process_table', return_value=table), \
                patch.multiple(processes, process_version=versions.get, pidfd_open=None), \
                patch.object(processes, 'signal_process') as send:
            owned, = processes.owned_processes(terminal, 'codex')
            for pid, identity in [(71, owned['identity']), (70, 'old-identity'), (50, owned['identity'])]:
                with self.assertRaises(ValueError):
                    processes.stop_process(terminal, 'codex', pid, identity, False)
            versions[70] = '101'
            with self.assertRaises(ValueError):
                processes.stop_process(terminal, 'codex', 70, owned['identity'], False)
            send.assert_not_called()
            versions[70] = '100'
            processes.stop_process(terminal, 'codex', 70, owned['identity'], False)
            processes.stop_process(terminal, 'codex', 70, owned['identity'], True)
            self.assertEqual([call.args for call in send.call_args_list], [
                (70, '100', signal.SIGTERM, None), (70, '100', signal.SIGKILL, None)])

    def test_nested_start_cannot_take_over_parent_or_other_provider(self):
        current = {'agent-browser.run':'abc','agent-browser.session.abc':'["codex","abc","original"]'}
        env = {'HC_TERMINAL_ID':'t3', 'HERDR_BROWSER_RUN':'abc','HERDR_BROWSER_ADAPTER':'codex'}
        with patch.dict(os.environ, env, clear=True), patch.object(self.bridge,'labels_for', return_value=current), patch.object(self.bridge,'label') as label:
            self.bridge.hook('codex', {'hook_event_name':'SessionStart','session_id':'nested','source':'startup'})
            self.bridge.hook('claude', {'hook_event_name':'SessionStart','session_id':'nested-claude'})
            label.assert_not_called()

    def test_claude_preserves_existing_settings_file_and_hook(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'settings with spaces.json'
            path.write_text(json.dumps({'model':'sonnet','hooks':{'SessionStart':[{'hooks':[{'type':'command','command':'echo existing'}]}]}}))
            argv = self.bridge.claude_argv(['claude','--model','other','--settings',str(path),'prompt'])
            self.assertEqual(argv.count('--settings'), 1)
            self.assertEqual(argv[argv.index('--settings')+1], str(path))
            self.assertIn('--plugin-dir', argv)
            self.assertNotIn('sonnet', str(argv))
            self.assertIn('prompt',argv)

    def test_installed_claude_launch_binds_and_reports_without_global_config(self):
        import subprocess
        with tempfile.TemporaryDirectory(prefix='agent browser smoke ') as tmp:
            root = Path(tmp)
            bin_dir = root / 'bin'
            bin_dir.mkdir()
            labels = root / 'labels.json'
            hc = bin_dir / 'hc'
            hc.write_text('#!' + sys.executable + '\n' + """
import json, os, sys
path = os.environ['TEST_LABELS']
try:
    with open(path) as f: labels=json.load(f)
except FileNotFoundError:
    labels={}
if sys.argv[1]=='get':
    print(json.dumps({'labels':labels}))
else:
    labels.update(dict(v.split('=',1) for v in sys.argv[3:]))
    with open(path,'w') as f: json.dump(labels,f)
""")
            hc.chmod(0o700)
            cli = bin_dir / 'sample-claude'
            cli.write_text('#!' + sys.executable + '\n' + """
import json, subprocess, sys
from pathlib import Path
plugin=Path(sys.argv[sys.argv.index('--plugin-dir')+1])
hooks=json.loads((plugin/'hooks/hooks.json').read_text())['hooks']
for name, fields in [('SessionStart',{}),('SubagentStart',{'agent_id':'child','agent_type':'Reviewer'}),
                     ('SubagentStop',{'agent_id':'child','agent_type':'Reviewer','last_assistant_message':'Tests passed'})]:
    record={'session_id':'root-test','hook_event_name':name,**fields}
    subprocess.run(['sh','-c',hooks[name][-1]['hooks'][0]['command']],input=json.dumps(record),
                   text=True,check=True)
""")
            cli.chmod(0o700)
            env = dict(os.environ, HERDR_APP_HOME=str(root / 'app'), HC_TERMINAL_ID='t9',
                       TEST_LABELS=str(labels), PATH=str(bin_dir) + os.pathsep + os.environ['PATH'])
            cmd = [sys.executable, str(MOD / 'bridge.py')]
            subprocess.run(cmd+['launch','claude-work','claude',json.dumps([str(cli)])],
                           env=env,check=True,capture_output=True)
            bound = json.loads(labels.read_text())
            token = bound['agent-browser.run']
            self.assertEqual(json.loads(bound['agent-browser.session.'+token]), ['claude',token,'root-test'])
            self.assertEqual(bound['agent-browser.profile'],'claude-work')
            result = subprocess.run(cmd+['snapshot','claude','root-test','child',''],env=env,
                                    text=True,check=True,capture_output=True)
            data = json.loads(result.stdout)
            self.assertEqual(data['nodes'][0]['status'],'done')
            self.assertIn('Tests passed',str(data['detail']))
