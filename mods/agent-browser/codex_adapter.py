"""Read spawned descendants through the Codex 0.174 app-server protocol."""
import asyncio
import base64
import hashlib
import json
import os
import re
import shutil
import signal
import struct
from collections import defaultdict, deque
from contextlib import suppress

from reply_state import asks_for_reply


_MAX_MESSAGE = 8 * 1024 * 1024
_SOURCE_KINDS = ["subAgentThreadSpawn", "subAgent", "subAgentReview", "subAgentCompact", "subAgentOther"]


class RpcError(RuntimeError):
    def __init__(self, method, code):
        # A provider message can contain arbitrary transcript content or a command.
        super().__init__(f"Codex {method} 요청 실패 ({code})")


class _Connection:
    def __init__(self, process, websocket):
        self.process = process
        self.websocket = websocket
        self.reader = process.stdout
        self.writer = process.stdin
        self.request_id = 0

    async def initialize(self):
        if self.websocket:
            # The proxy forwards raw bytes. The local 0.174 daemon uses RFC 6455.
            key = base64.b64encode(os.urandom(16))
            self.writer.write(b"GET / HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\n"
                              b"Connection: Upgrade\r\nSec-WebSocket-Version: 13\r\n"
                              b"Sec-WebSocket-Key: " + key + b"\r\n\r\n")
            await self.writer.drain()
            headers = (await self.reader.readuntil(b"\r\n\r\n")).split(b"\r\n")
            expected = base64.b64encode(hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest())
            fields = {k.lower(): v.strip() for k, v in (h.split(b":", 1) for h in headers[1:] if b":" in h)}
            if headers[0].split()[1:2] != [b"101"] or fields.get(b"sec-websocket-accept") != expected:
                raise ValueError("invalid websocket upgrade")
        await self.request("initialize", {
            "clientInfo": {"name": "herdr_agent_browser", "version": "1"},
            "capabilities": {"experimentalApi": True},
        })
        await self.send({"method": "initialized"})

    def write_frame(self, opcode, data):
        length = len(data)
        mask = os.urandom(4)
        if length < 126:
            header = bytes([0x80 | opcode, 0x80 | length])
        elif length <= 65535:
            header = bytes([0x80 | opcode, 0xfe]) + struct.pack("!H", length)
        else:
            header = bytes([0x80 | opcode, 0xff]) + struct.pack("!Q", length)
        payload = bytes(value ^ mask[i % 4] for i, value in enumerate(data))
        self.writer.write(header + mask + payload)

    async def send(self, message):
        data = json.dumps(message, separators=(",", ":")).encode()
        if self.websocket:
            self.write_frame(1, data)
        else:
            self.writer.write(data + b"\n")
        await self.writer.drain()

    async def receive(self):
        if not self.websocket:
            line = await self.reader.readline()
            if not line:
                raise EOFError()
            return json.loads(line)
        message = bytearray()
        started = False
        while True:
            flags, length = await self.reader.readexactly(2)
            opcode = flags & 0x0f
            if flags & 0x70 or length & 0x80:
                raise ValueError("invalid websocket frame")
            if length == 126:
                length = int.from_bytes(await self.reader.readexactly(2), "big")
            elif length == 127:
                length = int.from_bytes(await self.reader.readexactly(8), "big")
            if len(message) + length > _MAX_MESSAGE:
                raise ValueError("oversized websocket message")
            data = await self.reader.readexactly(length)
            if opcode == 8:
                raise EOFError()
            if opcode in (9, 10):
                if not flags & 0x80 or length > 125:
                    raise ValueError("invalid control frame")
                if opcode == 9:
                    self.write_frame(10, data)
                    await self.writer.drain()
                continue
            if opcode != (0 if started else 1):
                raise ValueError("unexpected websocket opcode")
            message.extend(data)
            if flags & 0x80:
                return json.loads(message)
            started = True

    async def request(self, method, params):
        self.request_id += 1
        await self.send({"id": self.request_id, "method": method, "params": params})
        while True:
            message = await self.receive()
            # Notifications and server-initiated requests belong to other consumers.
            if "method" in message or message.get("id") != self.request_id:
                continue
            if "error" in message:
                code = message["error"].get("code") if isinstance(message["error"], dict) else None
                raise RpcError(method, code if isinstance(code, int) else "?")
            if not isinstance(message.get("result"), dict):
                raise ValueError("invalid RPC response")
            return message["result"]


# Only display public message text and tool names/statuses. Never render raw event
# dictionaries, tool input/output, reasoning, hook prompts or command strings.
_ESCAPE = re.compile(r"\x1b(?:\][^\x07\x1b]*(?:\x07|\x1b\\)|\[[0-?]*[ -/]*[@-~])")
_PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)", re.S)
_SECRET = re.compile(
    r"\bBearer\s+[\w.+/=-]+|\b(?:sk-[a-z\d_-]{8,}|gh[pousr]_[a-z\d_]{10,}|github_pat_[\w]+"
    r"|AKIA[A-Z\d]{16}|xox[baprs]-[\w-]+|eyJ[\w-]+\.eyJ[\w-]+\.[\w-]+)"
    r"|\b[\w.-]*(?:api[_-]?key|access[_-]?key|secret|password|token)\b[\"']?\s*[:=]\s*"
    r"(?:\"[^\"\n]*\"|'[^'\n]*'|[^\s,;}]+)", re.I)


def _display(value, limit=500):
    if not isinstance(value, str):
        return ""
    cleaned = _ESCAPE.sub("", value)
    cleaned = _SECRET.sub("[숨김]", _PRIVATE_KEY.sub("[숨김]", cleaned))
    cleaned = re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]", " ", cleaned)
    cleaned = " ".join(cleaned.split())
    return cleaned if len(cleaned) <= limit else cleaned[:limit - 1] + "…"


def _page(result):
    rows = result.get("data")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise RuntimeError("Codex 응답에서 기록 목록을 읽을 수 없습니다.")
    return rows


def _spawn(thread):
    source = thread.get("source")
    if not isinstance(source, dict) or "subAgent" not in source:
        return None, ""
    sub = source["subAgent"]
    spawn = sub.get("thread_spawn", {}) if isinstance(sub, dict) else {}
    parent = thread.get("parentThreadId")
    recorded = spawn.get("parent_thread_id") if isinstance(spawn, dict) else None
    if parent and recorded and parent != recorded:
        return None, ""
    path = spawn.get("agent_path") if isinstance(spawn, dict) else ""
    return parent or recorded, path.rsplit("/", 1)[-1] if isinstance(path, str) else ""


def _status(thread):
    status = thread.get("status") or {}
    kind = status.get("type")
    if kind == "active":
        if set(status.get("activeFlags", [])) & {"waitingOnApproval", "waitingOnUserInput"}:
            return "blocked"
        return "working"
    return {"idle": "idle", "systemError": "error"}.get(kind, "unknown")


def _agent_text(item):
    moderation = item.get("moderation") or {}
    if moderation.get("moderated") or (moderation.get("display") or {}).get("mode") in ("block", "hide"):
        return ""
    return item.get("text")


def _message(item):
    kind = item.get("type")
    if kind == "agentMessage":
        body = _display(_agent_text(item))
        return f"에이전트 · {body}" if body else ""
    if kind == "userMessage":
        parts = [part.get("text", "") for part in item.get("content", [])
                 if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str)]
        body = _display(" ".join(parts))
        if not body or body.startswith(("<environment_context>", "<subagent_notification>", "<permissions instructions>")):
            return ""
        return f"사용자 · {body}"
    labels = {"commandExecution":"명령", "fileChange":"파일 변경", "webSearch":"웹 검색",
              "imageView":"이미지 열기", "imageGeneration":"이미지 생성", "mcpToolCall":"MCP",
              "dynamicToolCall":"도구", "collabAgentToolCall":"에이전트 도구"}
    if kind not in labels:
        return ""
    parts = [labels[kind]]
    if kind in ("mcpToolCall", "dynamicToolCall", "collabAgentToolCall"):
        parts.append(_display(item.get("tool"), 80))
    parts.append(_display(item.get("status"), 30))
    return " · ".join(part for part in parts if part)


def _assignments(turns, parent, children):
    # A full-context fork can inherit the parent's first user message as its
    # preview. Only an addressed spawn/follow-up is an explicit assignment.
    tasks = {}
    for turn in turns:
        for item in reversed(turn.get("items", [])):
            if (item.get("type") != "collabAgentToolCall" or item.get("tool") not in ("spawnAgent", "followupTask")
                    or item.get("senderThreadId") != parent or item.get("status") == "failed"):
                continue
            prompt = _display(item.get("prompt"), 1000)
            if prompt:
                for ident in item.get("receiverThreadIds") or []:
                    if ident in children:
                        tasks.setdefault(ident, prompt)
    return tasks


def _owned_item(turn, item, created):
    # Forks can inherit earlier turns. Thread and turn times have second
    # precision, but a later completion or a timed item can prove ownership.
    if not isinstance(created, (int, float)):
        return False
    start, finish = turn.get("startedAt") or 0, turn.get("completedAt") or 0
    timestamp = max(item.get("completedAtMs") or 0, item.get("startedAtMs") or 0)
    return start > created or (start == created and finish > created) or timestamp >= (created + 1) * 1000


def _requests_reply(turns, thread):
    if not turns or turns[0].get("status") != "completed" or turns[0].get("error"):
        return False
    turn = turns[0]
    source = thread.get("source")
    may_inherit = (thread.get("parentThreadId") or thread.get("forkedFromId")
                   or (isinstance(source, dict) and "subAgent" in source))
    for item in reversed(turn.get("items", [])):
        kind = item.get("type")
        if kind in ("reasoning", "contextCompaction", "subAgentActivity"):
            continue
        # A later user message or tool action supersedes the question. Older
        # models omit phase, so accept their terminal message in a finished turn.
        if kind != "agentMessage" or item.get("phase") not in (None, "final_answer") or item.get("delivery"):
            return False
        if may_inherit and not _owned_item(turn, item, thread.get("createdAt")):
            return False
        return asks_for_reply(_agent_text(item))
    return False


def _latest_activity(turns, created):
    if not turns or not isinstance(created, (int, float)):
        return ""
    turn = turns[0]
    for item in reversed(turn.get("items", [])):
        if not _owned_item(turn, item, created):
            continue
        if item.get("type") != "userMessage":
            line = _message(item)
            if line:
                return _display(line, 180)
    return ""


async def _descendants(request, session):
    threads = {}
    conflicts = set()
    cursor = None
    cursors = set()
    while True:
        params = {"ancestorThreadId": session, "sourceKinds": _SOURCE_KINDS, "modelProviders": [],
                  "useStateDbOnly": True, "limit": 100, "cursor": cursor}
        result = await request("thread/list", params)
        for thread in _page(result):
            ident = thread.get("id")
            parent, path = _spawn(thread)
            if not (isinstance(ident, str) and ident and ident != session and isinstance(parent, str) and parent):
                continue
            if ident in threads and threads[ident][0] != parent:
                conflicts.add(ident)
            threads[ident] = (parent, path, thread)
        cursor = result.get("nextCursor")
        if cursor is None:
            break
        if not isinstance(cursor, str) or not cursor or cursor in cursors or len(cursors) >= 19:
            raise RuntimeError("Codex 자식 목록의 페이지를 끝까지 읽을 수 없습니다.")
        cursors.add(cursor)

    # Page order is usually newest-first. A grandchild may arrive before its parent.
    by_parent = defaultdict(list)
    for ident, (parent, _, _) in threads.items():
        if ident not in conflicts:
            by_parent[parent].append(ident)
    pending = deque(by_parent[session])
    verified = []
    while pending:
        ident = pending.popleft()
        verified.append(threads[ident])
        pending.extend(by_parent[ident])
    return verified


async def collect(request, session, detail):
    """Collect one snapshot over a single initialized, sequential RPC connection."""
    deadline = asyncio.get_running_loop().time() + 5.7
    verified = await _descendants(request, session)
    nodes = []
    lines = []
    snapshot = {"nodes": nodes, "detail": lines}
    children = defaultdict(dict)
    threads = {}
    recent = {}
    selected_parent = None

    def record_history(thread, turns):
        recent[thread["id"]] = (_latest_activity(turns, thread.get("createdAt")), _requests_reply(turns, thread))

    for parent, path, thread in verified:
        ident = thread["id"]
        label = (thread.get("name") or path or thread.get("agentNickname") or
                 thread.get("agentRole") or thread.get("preview"))
        title = _display(label, 100) or ident
        status = _status(thread)
        selected = ident == detail
        legacy_detail = selected and thread.get("historyMode") == "legacy"
        turns = []
        threads[ident] = thread
        if status == "unknown" or legacy_detail:
            summary = legacy_detail or (len(nodes) < 12 and isinstance(thread.get("createdAt"), (int, float)))
            params = {"threadId": ident, "sortDirection": "desc", "limit": 2 if legacy_detail else 1,
                      "itemsView": "summary" if summary else "notLoaded"}
            try:
                turns = _page(await request("thread/turns/list", params))
            except RpcError:
                if selected:
                    raise
            if summary:
                record_history(thread, turns)
            if turns and status == "unknown":
                status = {"completed":"done", "failed":"error", "interrupted":"idle",
                          "inProgress":"working"}.get(turns[0].get("status"), "unknown")
        node = {"id": ident, "parent": parent, "title": title, "status": status}
        nodes.append(node)
        children[parent][ident] = node
        if selected:
            selected_parent = parent
            preview = _display(thread.get("preview"))
            if preview:
                lines.append("미리보기 · " + preview)
            if legacy_detail:
                items = [item for turn in reversed(turns) for item in turn.get("items", [])]
            else:
                page = await request("thread/items/list", {"threadId":ident, "sortDirection":"desc", "limit":30})
                items = [entry.get("item") for entry in reversed(_page(page))]
            activity = [_message(item) for item in items if isinstance(item, dict)]
            lines.extend([line for line in activity if line][-16:])
    # Give the selected edge priority. A shared parent costs one history read
    # regardless of its child count. Old or slow history cannot hide a valid tree.
    parents = list(children)
    if selected_parent:
        parents.remove(selected_parent)
        parents.insert(0, selected_parent)
    elif detail:
        parents = []
    loop = asyncio.get_running_loop()
    end = min(deadline, loop.time() + 1.6)

    async def optional_request(method, params, report_error=False):
        nonlocal end
        remaining = end - loop.time()
        if remaining <= 0:
            return {}
        try:
            return await asyncio.wait_for(request(method, params), min(0.9, remaining))
        except RpcError as exc:
            if report_error:
                lines.append(str(exc))
        except (asyncio.TimeoutError, EOFError, OSError, ValueError, asyncio.LimitOverrunError):
            end = 0
        return {}

    async def optional_turns(ident, limit, report_error=False):
        params = {"threadId": ident, "sortDirection": "desc", "limit": limit, "itemsView": "summary"}
        page = await optional_request("thread/turns/list", params, report_error)
        try:
            return _page(page)
        except RuntimeError:
            return None

    root = (await optional_request("thread/read", {"threadId": session, "includeTurns": False})).get("thread")
    check_root_turn = False
    if isinstance(root, dict) and root.get("id") == session:
        if _status(root) == "blocked":
            snapshot["rootStatus"] = "blocked"
        check_root_turn = (root.get("status") or {}).get("type") in ("idle", "notLoaded")

    # The root's latest turn shares the page already used for its assignments.
    assignment_parents = parents[:8]
    history_ids = list(assignment_parents)
    if check_root_turn and session not in history_ids:
        history_ids.append(session)
    for parent in history_ids:
        include_tasks = parent in assignment_parents
        turns = await optional_turns(parent, 4 if include_tasks else 1, parent == selected_parent)
        if turns is None:
            continue
        if parent == session and check_root_turn and _requests_reply(turns, root):
            snapshot["rootStatus"] = "blocked"
        if parent in threads:
            record_history(threads[parent], turns)
        if not include_tasks:
            continue
        tasks = _assignments(turns, parent, children[parent])
        for ident, task in tasks.items():
            children[parent][ident]["task"] = _display(task, 180)
            if ident == detail:
                lines.insert(0, "할당 작업 · " + task)

    # Use remaining optional time for an agent's own latest public update.
    # Most unloaded threads already supplied a turn while resolving status.
    lookups = 0
    for node in nodes:
        ident = node["id"]
        thread = threads[ident]
        if ident not in recent:
            needs_history = not node.get("task") or node["status"] in ("idle", "done")
            if (not needs_history or not isinstance(thread.get("createdAt"), (int, float))
                    or (detail and not selected_parent) or end <= loop.time() or lookups == 12):
                continue
            lookups += 1
            turns = await optional_turns(ident, 1)
            if turns is None:
                continue
            record_history(thread, turns)
        activity, waiting = recent[ident]
        if waiting and node["status"] in ("idle", "done"):
            node["status"] = "blocked"
        if activity and not node.get("task"):
            node["activity"] = activity
    return snapshot


async def _close(process):
    # EOF gives a standalone reader a chance to flush and close its own store.
    # A separate process group lets us stop any helpers belonging to this read.
    process.stdin.close()
    with suppress(asyncio.TimeoutError):
        await asyncio.wait_for(process.communicate(), 0.25)
    with suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL)
    with suppress(asyncio.TimeoutError):
        await asyncio.wait_for(process.communicate(), 0.5)


async def _snapshot(session, detail, executable="codex"):
    if executable == "codex":
        executable = shutil.which("codex") or os.path.expanduser("~/.local/bin/codex")
    for websocket in (True, False):
        process = None
        initialized = False
        try:
            process = await asyncio.create_subprocess_exec(
                executable, "app-server", "proxy" if websocket else "--stdio",
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL, limit=_MAX_MESSAGE, start_new_session=True)
            conn = _Connection(process, websocket)
            await asyncio.wait_for(conn.initialize(), 1.5 if websocket else 3)
            initialized = True
            return await asyncio.wait_for(collect(conn.request, session, detail), 6)
        except (EOFError, OSError, ValueError, asyncio.TimeoutError, asyncio.LimitOverrunError, RpcError) as exc:
            if websocket and not initialized:
                continue
            if isinstance(exc, RpcError):
                raise
            if isinstance(exc, FileNotFoundError):
                raise RuntimeError("등록된 Codex CLI 실행 파일을 찾을 수 없습니다.") from exc
            raise RuntimeError("Codex App Server에 연결하거나 기록을 읽을 수 없습니다.") from exc
        finally:
            if process:
                await _close(process)


def snapshot(session, detail=None, executable="codex"):
    if not isinstance(session, str) or not session.strip():
        raise ValueError("Codex 세션 ID가 필요합니다.")
    return asyncio.run(_snapshot(session, detail, executable))
