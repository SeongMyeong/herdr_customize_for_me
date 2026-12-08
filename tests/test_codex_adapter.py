import asyncio
import os
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mods" / "agent-browser"))
import codex_adapter


def child(thread_id, parent, status="idle", **fields):
    spawn = {"parent_thread_id": parent, "agent_path": "/root/" + thread_id}
    return {"id": thread_id, "parentThreadId": parent, "preview": "",
            "source": {"subAgent": {"thread_spawn": spawn}},
            "status": {"type": status}, **fields}


class CodexAdapterTests(unittest.TestCase):
    def collect(self, replies, detail=None):
        calls = []
        async def request(method, params):
            if method == "thread/read":
                self.assertEqual(params, {"threadId":"root", "includeTurns":False})
                return {"thread":{"id":"root", "status":{"type":"active", "activeFlags":[]}}}
            calls.append((method, params))
            return replies[len(calls) - 1]
        result = asyncio.run(codex_adapter.collect(request, "root", detail))
        return result, calls

    def status_snapshot(self, root, rows=(), history=None):
        async def request(method, params):
            if method == "thread/list":
                return {"data":list(rows)}
            if method == "thread/read":
                self.assertEqual(params, {"threadId":"root", "includeTurns":False})
                return {"thread":root}
            if method == "thread/turns/list":
                self.assertEqual(params["sortDirection"], "desc")
                turns = (history or {}).get(params["threadId"], [])
                return {"data":turns[:params["limit"]]}
            self.fail(f"Unexpected {method}")
        return asyncio.run(codex_adapter.collect(request, "root", None))

    def test_only_an_exact_live_root_wait_sets_root_status(self):
        for flag in ["waitingOnApproval", "waitingOnUserInput"]:
            with self.subTest(flag=flag):
                active = {"type":"active", "activeFlags":[flag]}
                root = {"id":"root", "status":active}
                self.assertEqual(self.status_snapshot(root).get("rootStatus"), "blocked")
                self.assertNotIn("rootStatus", self.status_snapshot({**root, "id":"another"}))
                row = child("child", "root")
                row["status"] = active
                snap = self.status_snapshot({"id":"root", "status":{"type":"idle"}}, [row])
                self.assertNotIn("rootStatus", snap)
                self.assertEqual(snap["nodes"][0]["status"], "blocked")

    def test_root_wait_requires_an_unanswered_public_final_in_latest_completed_turn(self):
        question = {"type":"agentMessage", "phase":"final_answer", "text":"Which branch should I use?"}
        turn = {"status":"completed", "startedAt":100, "completedAt":102, "items":[question]}
        for state, items, outcome, expected in [
            ("idle", [question], "completed", "blocked"),
            ("notLoaded", [{**question, "phase":None}], "completed", "blocked"),
            ("active", [question], "completed", None),
            ("systemError", [question], "completed", None),
            ("idle", [question], "interrupted", None),
            ("notLoaded", [question], "failed", None),
            ("notLoaded", [question], "inProgress", None),
            ("idle", [question, {"type":"userMessage", "content":[{"type":"text","text":"main"}]}], "completed", None),
            ("idle", [question, {**question, "text":"Changes are ready."}], "completed", None),
            ("idle", [{**question, "phase":"commentary"}], "completed", None),
            ("idle", [{**question, "phase":"partial_answer"}], "completed", None),
            ("idle", [{**question, "phase":None, "delivery":"async"}], "completed", None),
            ("idle", [{**question, "moderation":{"display":{"mode":"hide"}}}], "completed", None),
            ("idle", [{"type":"reasoning", "content":[question["text"]]}], "completed", None),
            ("idle", [{"type":"dynamicToolCall", "tool":"request_user_input", "status":"completed",
                       "arguments":{"question":question["text"]}, "contentItems":[{"text":"answered"}]}], "completed", None),
        ]:
            with self.subTest(state=state, items=items, outcome=outcome):
                root = {"id":"root", "status":{"type":state}}
                latest = {**turn, "status":outcome, "items":items}
                snapshot = self.status_snapshot(root, history={"root":[latest, turn]})
                self.assertEqual(snapshot.get("rootStatus"), expected)
                self.assertEqual(snapshot["detail"], [])

    def test_child_or_fork_wait_requires_its_own_turn_even_with_an_assignment(self):
        question = {"type":"agentMessage", "phase":"final_answer", "text":"Which branch should I use?"}
        turn = {"status":"completed", "startedAt":101, "completedAt":102, "items":[question]}
        inherited = {**turn, "startedAt":90, "completedAt":99}
        rows = [child("assigned", "root", createdAt=100),
                child("inherited", "root", "notLoaded", createdAt=100),
                child("complete", "root", "notLoaded", createdAt=100),
                child("unloaded", "root", "notLoaded", createdAt=100)]
        spawn = {"type":"collabAgentToolCall", "tool":"spawnAgent", "senderThreadId":"root",
                 "receiverThreadIds":["assigned"], "prompt":"Test export"}
        history = {"root":[inherited, {"items":[spawn]}], "assigned":[turn], "inherited":[inherited],
                   "complete":[{**turn, "items":[{**question, "text":"The export passed."}]}], "unloaded":[turn]}
        root = {"id":"root", "forkedFromId":"previous", "createdAt":100, "status":{"type":"idle"}}
        snap = self.status_snapshot(root, rows, history)
        self.assertNotIn("rootStatus", snap)
        self.assertEqual(snap["nodes"][0].get("task"), "Test export")
        self.assertEqual([row["status"] for row in snap["nodes"]], ["blocked", "done", "done", "blocked"])

    def test_only_reachable_spawned_descendants_across_pages_can_be_opened(self):
        root = child("root", "root")
        first = [root, child("grandchild", "child", "active", name="Nested task"),
                 child("distant", "another"), child("cycle", "cycle")]
        second = [child("child", "root", "active", name="Specific task",
                        preview="inherited preview"),
                  child("unrelated", "root", source="cli")]
        second[0]["status"]["activeFlags"] = ["waitingOnApproval"]
        result, calls = self.collect([{"data":first, "nextCursor":"page2"},
                                      {"data":second, "nextCursor":None}], "distant")
        self.assertEqual(result, {"nodes":[
            {"id":"child", "parent":"root", "title":"Specific task", "status":"blocked"},
            {"id":"grandchild", "parent":"child", "title":"Nested task", "status":"working"}],
            "detail":[]})
        for method, params in calls:
            self.assertEqual(method, "thread/list")
            self.assertEqual(params["ancestorThreadId"], "root")
            self.assertIn("subAgentThreadSpawn", params["sourceKinds"])
            self.assertTrue(params["useStateDbOnly"])
        self.assertEqual(calls[1][1]["cursor"], "page2")

    def test_disagreement_between_parent_fields_excludes_child_and_its_branch(self):
        mismatch = child("liar", "other")
        mismatch["parentThreadId"] = "root"
        page = {"data":[mismatch, child("nested", "liar")], "nextCursor":None}
        result, calls = self.collect([page], "liar")
        self.assertEqual(result, {"nodes":[], "detail":[]})
        self.assertEqual(len(calls), 1)

    def test_details_show_recent_public_messages_and_tool_status_without_raw_payloads(self):
        c = child("child", "root", "systemError", preview="Inspect the export")
        items = [
            {"type":"agentMessage", "text":"Finished the export"},
            {"type":"agentMessage", "text":"restricted", "moderation":{"moderated":True}},
            {"type":"commandExecution", "command":"secret command", "aggregatedOutput":"secret output", "status":"completed"},
            {"type":"mcpToolCall", "tool":"export", "status":"inProgress", "arguments":{"secret":"secret arguments"}},
            {"type":"reasoning", "summary":["private reasoning"], "content":["private thought"]},
            {"type":"userMessage", "content":[{"type":"text","text":"Review authorization: Bearer eyJsecretABCDEF0123456789"}]},
        ]
        result, calls = self.collect([{"data":[c]}, {"data":[{"item":x} for x in items]}, {"data":[]}], "child")
        message = "\n".join(result["detail"])
        self.assertIn("Inspect the export", message)
        self.assertIn("Finished the export", message)
        self.assertIn("completed", message.lower())
        self.assertIn("export", message)
        self.assertIn("Review", message)
        for sensitive in ["secret","private","restricted","eyJ"]:
            self.assertNotIn(sensitive, message)
        self.assertEqual(result["nodes"][0]["status"], "error")
        self.assertEqual(calls[1][0], "thread/items/list")
        self.assertEqual(calls[1][1]["threadId"], "child")
        self.assertEqual(calls[1][1]["sortDirection"], "desc")

    def test_legacy_child_detail_reads_recent_turns(self):
        c = child("old", "root", "notLoaded", historyMode="legacy")
        turns = [{"status":"completed", "items":[{"type":"agentMessage", "text":"Legacy result"}]}]
        result, calls = self.collect([{"data":[c]}, {"data":turns}, {"data":[]}], "old")
        self.assertIn("Legacy result", "\n".join(result["detail"]))
        self.assertEqual(result["nodes"][0]["status"], "done")
        self.assertEqual(calls[-1][0], "thread/turns/list")
        self.assertEqual(calls[1][1]["threadId"], "old")

    def test_assignment_from_parent_must_match_sender_and_exact_receiver(self):
        selected = child("child", "root", preview="inherited conversation", historyMode="legacy")
        spawn = {"type":"collabAgentToolCall", "tool":"spawnAgent", "senderThreadId":"root",
                 "receiverThreadIds":["child"], "prompt":"Review the export schema"}
        parent_turn = {"items":[spawn, {**spawn, "senderThreadId":"foreign", "prompt":"wrong author"},
                               {**spawn, "receiverThreadIds":["sibling"], "prompt":"sibling task"},
                               {"type":"agentMessage", "text":"private parent history"}]}
        result, calls = self.collect([{"data":[selected]}, {"data":[]}, {"data":[parent_turn]}], "child")
        text = "\n".join(result["detail"])
        self.assertIn("Review the export schema", text)
        self.assertNotIn("wrong author", text)
        self.assertNotIn("sibling task", text)
        self.assertNotIn("private parent history", text)
        self.assertEqual(calls[-1][0], "thread/turns/list")
        self.assertEqual(calls[-1][1]["threadId"], "root")

    def test_sidebar_tasks_use_one_verified_parent_lookup_for_siblings(self):
        selected = [child("alpha", "root"), child("beta", "root")]
        spawn = {"type":"collabAgentToolCall", "tool":"spawnAgent", "senderThreadId":"root"}
        events = [{**spawn, "receiverThreadIds":[ident], "prompt":prompt} for ident,prompt in
                  [("alpha", "Summarize results"), ("beta", "Check compatibility"), ("foreign", "Invisible")]]
        result, calls = self.collect([{"data":selected}, {"data":[{"items":events}]}])
        self.assertEqual([node.get("task") for node in result["nodes"]], ["Summarize results", "Check compatibility"])
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1][1]["threadId"], "root")
        self.assertEqual(result["detail"], [])

    def test_sidebar_activity_shows_verified_child_work_when_assignment_is_unavailable(self):
        rows = [child("owned", "root", createdAt=100),
                child("inherited", "root", createdAt=100)]
        def turn(start, text):
            return {"data":[{"startedAt":start,"items":[{"type":"agentMessage","text":text},
                            {"type":"reasoning", "content":["private thought"]}]}]}
        result, calls = self.collect([{"data":rows}, {"data":[]}, turn(101, "Reviewing totals"),
                                      turn(80, "parent's old work")])
        self.assertIn("Reviewing totals", result["nodes"][0].get("activity", ""))
        self.assertNotIn("activity", result["nodes"][1])
        self.assertEqual([call[1]["threadId"] for call in calls[1:]], ["root", "owned", "inherited"])

    def test_working_child_with_assignment_skips_activity_lookup(self):
        row = child("busy", "root", "active", createdAt=100)
        spawn = {"type":"collabAgentToolCall","tool":"spawnAgent","senderThreadId":"root",
                 "receiverThreadIds":["busy"],"prompt":"Inspect export"}
        result, calls = self.collect([{"data":[row]}, {"data":[{"items":[spawn]}]}])
        self.assertEqual(result["nodes"][0]["task"], "Inspect export")
        self.assertNotIn("activity", result["nodes"][0])
        self.assertEqual(len(calls), 2)

    def test_optional_assignment_failure_keeps_the_tree(self):
        async def request(method, params):
            if method == "thread/list":
                return {"data":[child("known", "root", preview="inherited text")]}
            raise codex_adapter.RpcError(method, -32603)
        result = asyncio.run(codex_adapter.collect(request, "root", None))
        self.assertEqual([row["id"] for row in result["nodes"]], ["known"])
        self.assertNotIn("task", result["nodes"][0])

    def test_denied_parent_history_preserves_already_read_child_wait(self):
        async def request(method, params):
            if method == "thread/list":
                return {"data":[child("nested-parent", "root", "notLoaded", createdAt=100),
                                child("leaf", "nested-parent", "active")]}
            if params.get("threadId") == "nested-parent" and params.get("limit") == 1:
                return {"data":[{"status":"completed", "startedAt":102, "items":[
                    {"type":"agentMessage", "phase":"final_answer", "text":"Which file should I use?"}]}]}
            raise codex_adapter.RpcError(method, -32603)
        result = asyncio.run(codex_adapter.collect(request, "root", None))
        self.assertEqual([row["status"] for row in result["nodes"]], ["blocked", "working"])
        self.assertNotIn("rootStatus", result)

    def test_unloaded_child_uses_latest_persisted_turn_for_list_status(self):
        c = child("active-child", "root", "notLoaded")
        result, calls = self.collect([{"data":[c]}, {"data":[{"status":"inProgress"}]}, {"data":[]}])
        self.assertEqual(result["nodes"][0]["status"], "working")
        self.assertEqual(calls[1], ("thread/turns/list",
                         {"threadId":"active-child", "sortDirection":"desc", "limit":1, "itemsView":"notLoaded"}))

    def test_repeated_cursor_reports_incomplete_history(self):
        with self.assertRaises(RuntimeError):
            self.collect([{"data":[], "nextCursor":"same"}, {"data":[], "nextCursor":"same"}])

    def test_failing_server_reports_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / "codex"
            binary.write_text("#!/bin/sh\nexit 1\n")
            binary.chmod(stat.S_IRWXU)
            with patch.dict(os.environ, {"PATH": tmp}):
                with self.assertRaises(RuntimeError):
                    codex_adapter.snapshot("root")

    def test_stdio_fallback_performs_experimental_handshake_and_scoped_list(self):
        script = """import sys, json
if sys.argv[-1] == 'proxy':
    sys.exit(1)
def receive(): return json.loads(sys.stdin.readline())
def send(value): print(json.dumps(value), flush=True)
init = receive()
assert init['method'] == 'initialize' and init['params']['capabilities']['experimentalApi']
send({'id':init['id'], 'result':{}})
assert receive()['method'] == 'initialized'
query = receive()
assert query['method'] == 'thread/list' and query['params']['ancestorThreadId'] == 'root'
send({'method':'thread/started', 'params':{}})
send({'id':query['id'], 'result':{'data':[], 'nextCursor':None}})
"""
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / "codex"
            binary.write_text("#!" + sys.executable + "\n" + script)
            binary.chmod(stat.S_IRWXU)
            with patch.dict(os.environ, {"PATH":tmp}):
                self.assertEqual(codex_adapter.snapshot("root"), {"nodes":[], "detail":[]})

    def test_uses_the_registered_cli_for_apps_outside_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / "custom codex"
            binary.write_text("#!" + sys.executable + "\n" + """import json, sys
if sys.argv[-1] == "proxy": sys.exit(1)
for line in sys.stdin:
    message = json.loads(line)
    if "id" in message:
        print(json.dumps({"id":message["id"],"result":{"data":[]}}),flush=True)
""")
            binary.chmod(stat.S_IRWXU)
            with patch.dict(os.environ, {"PATH":tmp}):
                self.assertEqual(codex_adapter.snapshot("root", executable=str(binary)), {"nodes":[], "detail":[]})

    def test_exiting_reader_cleans_up_helpers_it_started(self):
        script = r"""import json, os, sys, time
if sys.argv[-1] == "proxy": sys.exit(1)
if os.fork() == 0:
    os.close(0); os.close(1); os.close(2)
    time.sleep(.65)
    open(os.environ["READER_HELPER_MARKER"], "w").close()
    os._exit(0)
for line in sys.stdin:
    m = json.loads(line)
    if "id" in m:
        result = {"data":[]} if m["method"] == "thread/list" else {}
        print(json.dumps({"result":result, "id":m["id"]}),flush=True)
"""
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "leaked"
            binary = Path(tmp) / "codex"
            binary.write_text("#!" + sys.executable + "\n" + script)
            binary.chmod(stat.S_IRWXU)
            with patch.dict(os.environ, {"PATH":tmp, "READER_HELPER_MARKER":str(marker)}):
                codex_adapter.snapshot("root")
            time.sleep(.75)
            self.assertFalse(marker.exists(), "a helper survived the read-only snapshot")

    def test_live_proxy_uses_websocket_upgrade_and_handles_fragmented_notifications(self):
        script = r"""import sys, json, struct, hashlib, base64
assert sys.argv[-1] == "proxy"
reader, writer = sys.stdin.buffer, sys.stdout.buffer
def receive():
    a, b = reader.read(2)
    assert b & 128
    size = b & 127
    if size == 126: size = int.from_bytes(reader.read(2), 'big')
    mask = reader.read(4)
    payload = bytes(c ^ mask[i % 4] for i, c in enumerate(reader.read(size)))
    return a & 15, payload
def send(opcode, data):
    n = len(data)
    writer.write(bytes([opcode, n]) + data if n < 126 else bytes([opcode,126]) + struct.pack('!H', n) + data)
    writer.flush()
assert reader.readline().startswith(b"GET / HTTP/1.1")
headers = {}
while True:
    line = reader.readline().strip()
    if not line: break
    k,v = line.split(b':', 1)
    headers[k.lower()] = v.strip()
key = headers[b'sec-websocket-key'] + b'258EAFA5-E914-47DA-95CA-C5AB0DC85B11'
accept = base64.b64encode(hashlib.sha1(key).digest())
writer.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: "+accept+b"\r\n\r\n")
writer.flush()
op,data = receive()
init = json.loads(data)
assert op == 1 and init["method"] == "initialize"
send(0x81, json.dumps({"id":init["id"], "result":{}}).encode())
assert json.loads(receive()[1])["method"] == "initialized"
query = json.loads(receive()[1])
send(0x01,b'{"method":')
send(0x89,b'health')
assert receive() == (10, b'health')
send(0x80, b'"thread/started"}')
send(0x81,json.dumps({"id":query["id"],"result":{"data":[],"nextCursor":None}}).encode())
"""
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / "codex"
            binary.write_text("#!" + sys.executable + "\n" + script)
            binary.chmod(stat.S_IRWXU)
            with patch.dict(os.environ, {"PATH":tmp}):
                self.assertEqual(codex_adapter.snapshot("root"), {"nodes":[], "detail":[]})


if __name__ == "__main__":
    unittest.main()
