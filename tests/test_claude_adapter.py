import concurrent.futures
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'mods' / 'agent-browser'))


class ClaudeAdapterTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec('claude_adapter'), 'Claude adapter missing')
        import claude_adapter
        self.adapter = claude_adapter
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.project = self.home / '.claude' / 'projects' / '-work'
        self.project.mkdir(parents=True)
        env = patch.dict(os.environ, {'HERDR_APP_HOME': str(self.home / 'herdr'),
                                      'CLAUDE_CONFIG_DIR': str(self.home / '.claude')})
        env.start()
        self.addCleanup(env.stop)

    def event(self, hook, session='s', **fields):
        return dict(session_id=session, transcript_path=str(self.project / (session + '.jsonl')),
                    cwd='/work', permission_mode='default', hook_event_name=hook, **fields)

    def test_concurrent_hooks_isolate_colliding_ids_and_preserve_completion(self):
        stop = self.event('SubagentStop', agent_id='worker', agent_type='Explore',
                          stop_hook_active=False, last_assistant_message='Found two callers.')
        start = self.event('SubagentStart', agent_id='worker', agent_type='Explore')
        sibling = self.event('SubagentStart', agent_id='worker', agent_type='Plan', session='other')
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(self.adapter.record, [stop, sibling, start, start, sibling, stop] * 3))
        result = self.adapter.snapshot('s', 'worker')
        self.assertEqual(result['nodes'], [dict(id='worker', parent='s', title='Explore', status='done')])
        self.assertEqual(sum('Found two callers.' in row for row in result['detail']), 1)
        other = self.adapter.snapshot('other', 'worker')
        self.assertEqual(other['nodes'], [dict(id='worker', parent='other', title='Plan', status='working')])
        self.assertNotIn('Found two callers.', str(other['detail']))

    def test_agent_launch_records_real_parent_description_and_explicit_handback(self):
        self.adapter.record(self.event('SubagentStart', agent_id='lead', agent_type='Plan'))
        launch = self.event('PostToolUse', tool_name='Agent', tool_use_id='toolu_1', agent_id='lead',
                            tool_input={'description': 'Trace callers', 'prompt': 'DETAIL_TO_AVOID',
                                        'subagent_type': 'Explore'},
                            tool_response={'status': 'async_launched', 'agentId': 'worker',
                                           'outputFile': 'PRIVATE_PATH'})
        self.adapter.record(launch)
        self.adapter.record(self.event('PostToolUse', agent_id='worker', tool_name='SubagentHandback',
                                       tool_use_id='toolu_2', tool_input={'message': 'Two call sites.'}))
        self.adapter.record(self.event('PostToolUse', agent_id='worker', tool_name='Bash',
                                       tool_use_id='toolu_3', tool_input={'command': 'SECRET_CMD'},
                                       tool_response={'stdout': 'SECRET_OUTPUT'}))
        result = self.adapter.snapshot('s', 'worker')
        self.assertIn(dict(id='worker', parent='lead', title='Trace callers', status='working'),
                      result['nodes'])
        self.assertIn('Two call sites.', str(result['detail']))
        launch['tool_response'] = {'status': 'completed', 'agentId': 'worker',
                                   'content': [{'type': 'text', 'text': 'Finished inspection.'}]}
        self.adapter.record(launch)
        result = self.adapter.snapshot('s', 'worker')
        self.assertIn(dict(id='worker', parent='lead', title='Trace callers', status='done'),
                      result['nodes'])
        self.assertIn('Finished inspection.', str(result['detail']))
        files = [p for p in (self.home / 'herdr').rglob('*') if p.is_file()]
        self.assertTrue(files)
        for file in files:
            self.assertEqual(file.stat().st_mode & 0o077, 0)
            data = file.read_bytes()
            for hidden in [b'DETAIL_TO_AVOID', b'PRIVATE_PATH', b'SECRET_CMD', b'SECRET_OUTPUT']:
                self.assertNotIn(hidden, data)

    def test_existing_transcripts_offer_session_scoped_messages_metadata_and_tools(self):
        sub = self.project / 's' / 'subagents'
        sub.mkdir(parents=True)
        def write(path, *records):
            path.write_text(''.join(json.dumps(r) + '\n' for r in records) + '{"partial":')
        def message(role, content, agent='leaf', session='s', **fields):
            return dict(type=role, sessionId=session, isSidechain=bool(agent), agentId=agent,
                        message={'role': role, 'content': content}, **fields)

        write(self.project / 's.jsonl', message('user', 'Root assignment', agent=None),
              message('assistant', 'Root progress', agent=None))
        write(sub / 'agent-lead.jsonl', message('user', 'Lead assignment', agent='lead'))
        write(sub / 'agent-leaf.jsonl', message('user', 'Inspect two packages.'),
              message('assistant', [{'type': 'thinking', 'thinking': 'PRIVATE_THOUGHT'},
                                    {'type': 'text', 'text': 'Reading the packages.'},
                                    {'type': 'tool_use', 'name': 'Read', 'input': {'file_path': 'SECRET_PATH'}}]),
              message('user', [{'type': 'tool_result', 'content': 'SECRET_FILE'}]),
              message('user', 'PRIVATE_SYSTEM', isMeta=True),
              message('assistant', 'OTHER_AGENT', agent='lead'),
              message('assistant', 'OTHER_SESSION', session='s2'))
        (sub / 'agent-leaf.meta.json').write_text(json.dumps(
            {'agentType': 'Explore', 'description': 'Inspect packages', 'parentAgentId': 'lead',
             'spawnDepth': 2, 'finished': True}))
        expected = dict(id='leaf', parent='lead', title='Inspect packages', status='done')
        result = self.adapter.snapshot('s', 'leaf')
        self.assertIn(expected, result['nodes'])
        self.assertIn('Inspect two packages.', str(result['detail']))
        self.assertIn('Reading the packages.', str(result['detail']))
        self.assertIn('Read', str(result['detail']))
        for hidden in ['PRIVATE_', 'SECRET_', 'OTHER_', 'Root progress', 'Lead assignment']:
            self.assertNotIn(hidden, str(result['detail']))
        self.assertIn('Root progress', str(self.adapter.snapshot('s', 's')['detail']))
        self.assertEqual(self.adapter.snapshot('s2', 'leaf'), {'nodes': [], 'detail': []})
        self.assertEqual(self.adapter.snapshot('../../*', 'leaf'), {'nodes': [], 'detail': []})

    def test_session_hook_remembers_custom_config_after_launcher_environment_changes(self):
        self.adapter.record(self.event('SessionStart', source='startup', model='claude-sonnet'))
        sub = self.project / 's' / 'subagents'
        sub.mkdir(parents=True)
        (sub / 'agent-z.jsonl').touch()
        (sub / 'agent-z.meta.json').write_text('{"description":"Investigate hang","agentType":"Explore"}')
        with patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': str(self.home / 'other')}):
            self.assertIn(dict(id='z', parent='s', title='Investigate hang', status='unknown'),
                          self.adapter.snapshot('s')['nodes'])

    def test_resumed_agent_works_again_and_old_completion_cannot_close_it(self):
        stop = self.event('SubagentStop', agent_id='worker', agent_type='Explore',
                          prompt_id='first', last_assistant_message='First result.')
        self.adapter.record(stop)
        self.adapter.record(self.event('SubagentStart', agent_id='worker', agent_type='Explore',
                                       prompt_id='second'))
        self.adapter.record(stop)
        self.assertEqual(self.adapter.snapshot('s')['nodes'][0]['status'], 'working')

    def test_finished_sidecar_and_transcript_handback_recover_missing_stop_hook(self):
        self.adapter.record(self.event('SubagentStart', agent_id='worker', agent_type='Explore'))
        sub = self.project / 's' / 'subagents'
        sub.mkdir(parents=True)
        handback = {'type': 'tool_use', 'id': 'toolu_2', 'name': 'SubagentHandback',
                    'input': {'message': 'All callers updated.', 'internal': 'UNSHARED'}}
        message = {'type': 'assistant', 'sessionId': 's', 'agentId': 'worker', 'isSidechain': True,
                   'message': {'role': 'assistant', 'content': [handback]}}
        (sub / 'agent-worker.jsonl').write_text(json.dumps(message))
        (sub / 'agent-worker.meta.json').write_text('{"agentType":"Explore","finished":true}')
        result = self.adapter.snapshot('s', 'worker')
        self.assertEqual(result['nodes'][0]['status'], 'done')
        self.assertIn('All callers updated.', str(result['detail']))
        self.assertNotIn('UNSHARED', str(result))

    def test_malformed_hook_data_and_unrelated_detail_ids_are_ignored(self):
        for bad in [self.event('PostToolUse', tool_name='Agent', tool_input={},
                               tool_response={'status': [], 'agentId': 'worker'}),
                    self.event('SubagentStop', agent_id='../../x', agent_type='Plan'),
                    self.event('SubagentStart', session='../../x', agent_id='worker')]:
            self.adapter.record(bad)
        self.assertEqual(self.adapter.snapshot('s', 'another'), {'nodes': [], 'detail': []})

    def test_root_worker_detail_filters_legacy_sidechains_and_local_command_output(self):
        def message(body, **fields):
            return dict(type='user', sessionId='s', message={'role': 'user', 'content': body}, **fields)
        records = (message('Public request', isSidechain=False),
                   message('LEGACY_BRANCH', isSidechain=True),
                   message('<local-command-stdout>PRIVATE_OUTPUT</local-command-stdout>'),
                   message('Check imports. <system-reminder>PRIVATE_CONTEXT</system-reminder>'))
        (self.project / 's.jsonl').write_text(''.join(json.dumps(m) + '\n' for m in records))
        result = str(self.adapter.snapshot('s', 's')['detail'])
        self.assertIn('Public request', result)
        self.assertIn('Check imports.', result)
        self.assertNotIn('LEGACY_BRANCH', result)
        self.assertNotIn('PRIVATE_', result)

    def test_question_hooks_wait_for_the_matching_answer_or_failure(self):
        start = self.event('PreToolUse', tool_name='AskUserQuestion', tool_use_id='ask1',
                           tool_input={}, agent_id='worker', prompt_id='first')
        self.adapter.record(start)
        self.adapter.record(self.event('SubagentStart', agent_id='worker', prompt_id='first'))
        self.assertEqual(self.adapter.snapshot('s')['nodes'][0]['status'], 'blocked')
        self.assertNotIn('rootStatus', self.adapter.snapshot('s'))
        self.assertEqual(self.adapter.snapshot('other')['nodes'], [])
        for hook in ['PostToolUse', 'PostToolUseFailure']:
            self.adapter.record(start)
            other = {**start, 'hook_event_name': hook, 'tool_use_id': 'different'}
            self.adapter.record(other)
            self.assertEqual(self.adapter.snapshot('s')['nodes'][0]['status'], 'blocked')
            self.adapter.record({**other, 'tool_use_id': 'ask1'})
            self.assertEqual(self.adapter.snapshot('s')['nodes'][0]['status'], 'working')
        self.adapter.record(self.event('SubagentStop', agent_id='worker', prompt_id='first'))
        self.adapter.record(start)
        self.assertEqual(self.adapter.snapshot('s')['nodes'][0]['status'], 'done')

    def test_permission_without_hook_call_id_resolves_from_matching_transcript_result(self):
        path = self.project / 's.jsonl'
        def append(role, block, session='s'):
            with path.open('a') as stream:
                row = dict(type=role, sessionId=session, message=dict(role=role, content=[block]))
                stream.write(json.dumps(row) + '\n')
        append('assistant', dict(type='tool_use', name='Bash', id='cmd', input={'command': 'private'}))
        append('assistant', dict(type='tool_use', name='Read', id='read', input={}))
        event = self.event('PermissionRequest', tool_name='Bash', tool_input={'command': 'private'})
        self.adapter.record(event)
        self.assertEqual(self.adapter.snapshot('s').get('rootStatus'), 'blocked')
        append('user', dict(type='tool_result', tool_use_id='cmd', content='private output'), 'other')
        append('user', dict(type='tool_result', tool_use_id='read', content='private output'))
        self.assertEqual(self.adapter.snapshot('s').get('rootStatus'), 'blocked')
        append('user', dict(type='tool_result', tool_use_id='cmd', is_error=True, content='denied'))
        self.assertNotIn('rootStatus', self.adapter.snapshot('s'))
        # A failure hook can arrive before its result is appended to the file.
        append('assistant', dict(type='tool_use', name='Bash', id='retry', input={'command': 'private'}))
        self.adapter.record(event)
        self.assertEqual(self.adapter.snapshot('s').get('rootStatus'), 'blocked')
        self.adapter.record(self.event('PostToolUseFailure', tool_name='Bash', tool_use_id='retry',
                                       tool_input={'command': 'private'}, is_interrupt=True))
        self.assertNotIn('rootStatus', self.adapter.snapshot('s'))

    def test_stop_question_clears_on_prompt_or_failure_and_ignores_old_turn_hooks(self):
        ask = self.event('Stop', prompt_id='one', last_assistant_message='Which option should I use?')
        self.adapter.record(ask)
        self.assertEqual(self.adapter.snapshot('s').get('rootStatus'), 'blocked')
        self.adapter.record(self.event('UserPromptSubmit', prompt_id='two', prompt='Option A'))
        self.adapter.record(ask)
        self.assertNotIn('rootStatus', self.adapter.snapshot('s'))
        self.adapter.record(self.event('PermissionRequest', prompt_id='two', tool_name='Bash', tool_input={}))
        self.assertEqual(self.adapter.snapshot('s').get('rootStatus'), 'blocked')
        self.adapter.record(self.event('StopFailure', prompt_id='two', error='server_error'))
        self.assertNotIn('rootStatus', self.adapter.snapshot('s'))

    def test_only_latest_public_final_transcript_response_can_require_a_reply(self):
        path = self.project / 's.jsonl'
        def append(role, text, stop=None, **extra):
            with path.open('a') as stream:
                row = dict(type=role, sessionId='s', message=dict(role=role, content=text, stop_reason=stop),
                           **extra)
                stream.write(json.dumps(row) + '\n')
        append('assistant', 'Which option should I use?', 'tool_use')
        self.assertNotIn('rootStatus', self.adapter.snapshot('s'))
        append('assistant', 'Which option should I use?', 'end_turn')
        append('assistant', 'Task complete.', 'end_turn', isSidechain=True)
        self.assertEqual(self.adapter.snapshot('s').get('rootStatus'), 'blocked')
        self.adapter.record(self.event('Stop'))
        self.assertEqual(self.adapter.snapshot('s').get('rootStatus'), 'blocked')
        self.adapter.record(self.event('UserPromptSubmit', prompt_id='two', prompt='Option A'))
        self.assertNotIn('rootStatus', self.adapter.snapshot('s'))
        append('user', 'Option A')
        append('assistant', 'Finished.', 'end_turn')
        self.assertNotIn('rootStatus', self.adapter.snapshot('s'))

    def test_old_sidecar_and_old_transcript_wait_do_not_override_resumed_worker(self):
        sub = self.project / 's' / 'subagents'
        sub.mkdir(parents=True)
        path = sub / 'agent-w.jsonl'
        row = dict(type='assistant', sessionId='s', agentId='w',
                   message=dict(role='assistant', stop_reason='tool_use',
                                content=[dict(type='tool_use', id='old', name='AskUserQuestion')]))
        path.write_text(json.dumps(row) + '\n')
        meta = path.with_suffix('.meta.json')
        meta.write_text('{"finished":true}')
        self.adapter.record(self.event('SubagentStop', agent_id='w', prompt_id='one'))
        self.adapter.record(self.event('SubagentStart', agent_id='w', prompt_id='two'))
        self.assertEqual(self.adapter.snapshot('s')['nodes'][0]['status'], 'working')
        self.adapter.record(self.event('PreToolUse', agent_id='w', prompt_id='two', tool_input={},
                                       tool_use_id='new', tool_name='AskUserQuestion'))
        self.adapter.record(self.event('SubagentStop', agent_id='w', prompt_id='one'))
        self.assertEqual(self.adapter.snapshot('s')['nodes'][0]['status'], 'blocked')
        self.adapter.record(self.event('SubagentStop', agent_id='w', prompt_id='two'))
        self.assertEqual(self.adapter.snapshot('s')['nodes'][0]['status'], 'done')
