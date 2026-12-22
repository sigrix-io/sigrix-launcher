"""The skills mode's MCP server: a buyer's skills, over this process's stdio.

A skill is offered as a tool, whose description is the skill's own and whose
answer is its instructions, and as a prompt, which clients put in their slash
menu. Past :data:`MAX_SKILL_TOOLS` skills, one tool to search them and one to
load the one found take the place of a tool each, because every description is
text the model carries through the whole conversation.

The protocol is the part of MCP this needs, on the standard library: one JSON
message a line. A client that asks first for a later revision
(``server/discover``) is told there is no such method, which is what tells it to
connect with ``initialize``.

Requests that may ask Sigrix are answered by a few threads, so one slow read
holds up neither a ping nor another skill. A last thread reads the list again
from time to time, and tells the client when a skill was bought or has gone.
"""

from __future__ import annotations

import json
import queue
import threading
import time
from collections.abc import Callable, Mapping
from typing import Any, BinaryIO

from sigrix_launcher import __version__
from sigrix_launcher.launcher import say
from sigrix_launcher.skills import READ_FILE_TOOL, HeldSkill, Library, NoSuchSkill, SkillError

SERVER_NAME = "sigrix-skills"
FIND_TOOL = "find_skill"
USE_TOOL = "use_skill"

#: The revisions this speaks, newest first. What it uses of them reads the same in each.
PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")

#: A tool for each skill up to this many, and a search past it.
MAX_SKILL_TOOLS = 20

#: How often the list is read again for a skill bought or gone meanwhile, and how
#: often while Sigrix has not answered at all yet.
WATCH_SECONDS = 300.0
RETRY_SECONDS = 30.0
#: A client that asks for the tools is answered from a list no older than this.
FRESH_SECONDS = 30.0

_WORKERS = 4
#: How long a client that closed the connection is still answered what it had asked.
_CLOSING_SECONDS = 20.0

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

INSTRUCTIONS = (
    "These tools are the skills the user got on Sigrix. A skill is written instructions for one kind of task, and its "
    "description says when to use it. When a request matches a skill's description, call that skill's tool before you "
    f"start, and follow the instructions it returns. If the tools are {FIND_TOOL} and {USE_TOOL}, look for a skill with "
    f"{FIND_TOOL} before a task that one may cover, and load it with {USE_TOOL}. Read a file that a skill's "
    f"instructions name with {READ_FILE_TOOL}."
)

#: Claude Code leaves an MCP server's tools out of the conversation until the
#: model searches for them. A skill is used because its description was read, so
#: these ask to stay in. A client that does not know the key passes over it.
_TOOL_META = {"anthropic/alwaysLoad": True}
_ANNOTATIONS = {"readOnlyHint": True, "openWorldHint": False}

Json = dict[str, Any]


class RpcError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


class SkillsServer:
    """Answers one client. ``send`` puts one message on the connection, whole."""

    def __init__(self, library: Library, send: Callable[[Json], None]) -> None:
        self.library = library
        self.send = send
        #: What the client was last given, by :func:`_listing`. Only read once it has asked.
        self._told: dict[str, str] | None = None
        self._asked = False
        self._telling = threading.Lock()

    def answer(self, message: Json) -> Json | None:
        """The response to one request, or ``None`` for a message that gets none."""
        if "method" not in message or "id" not in message:
            return None  # a notification, or a response to something this never asks
        reply: Json = {"jsonrpc": "2.0", "id": message["id"]}
        params = message.get("params")
        try:
            return {**reply, "result": self._result(str(message["method"]), params if isinstance(params, dict) else {})}
        except RpcError as exc:
            return {**reply, "error": {"code": exc.code, "message": str(exc)}}
        except Exception as exc:  # one failed request must not end the connection
            say(f"Could not answer {message['method']}: {type(exc).__name__}: {exc}")
            return {**reply, "error": {"code": INTERNAL_ERROR, "message": "The launcher could not answer this."}}

    def _result(self, method: str, params: Json) -> Json:
        match method:
            case "initialize":
                return self._initialize(params)
            case "ping":
                return {}
            case "tools/list":
                return {"tools": tools_for(self._list_for_client())}
            case "tools/call":
                return self._call(str(params.get("name") or ""), params.get("arguments"))
            case "prompts/list":
                offered = self._list_for_client() or {}
                return {"prompts": [{"name": name, "description": s.description} for name, s in offered.items()]}
            case "prompts/get":
                return self._prompt(str(params.get("name") or ""))
        raise RpcError(METHOD_NOT_FOUND, f"There is no method {method!r} here.")

    def _initialize(self, params: Json) -> Json:
        client = params.get("clientInfo")
        self.library.source.name_client(client.get("name") if isinstance(client, dict) else "")
        asked = params.get("protocolVersion")
        return {
            "protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
            "capabilities": {"tools": {"listChanged": True}, "prompts": {"listChanged": True}},
            "serverInfo": {"name": SERVER_NAME, "title": "Sigrix skills", "version": __version__},
            "instructions": INSTRUCTIONS,
        }

    # --- Tools ---------------------------------------------------------------

    def _call(self, name: str, arguments: Any) -> Json:
        given = arguments if isinstance(arguments, Mapping) else {}
        try:
            if name == FIND_TOOL:
                text = self.library.search(str(given.get("query") or ""))
            elif name == USE_TOOL:
                text = self.library.use(str(given.get("skill") or ""))
            elif name == READ_FILE_TOOL:
                text = self.library.read_file(
                    str(given.get("skill") or ""), str(given.get("path") or ""), _part_number(given.get("part"))
                )
            else:
                text = self._use_by_name(name)
        except SkillError as exc:
            return {"content": [{"type": "text", "text": str(exc)}], "isError": True}
        finally:
            # A call reads the list again when it does not know the skill, or was refused it.
            self.tell_what_changed()
        return {"content": [{"type": "text", "text": text}], "isError": False}

    def _use_by_name(self, name: str) -> str:
        try:
            return self.library.use(name)
        except NoSuchSkill as exc:
            raise RpcError(INVALID_PARAMS, str(exc)) from exc

    def _prompt(self, name: str) -> Json:
        try:
            text = self.library.use(name)
        except NoSuchSkill as exc:
            raise RpcError(INVALID_PARAMS, str(exc)) from exc
        except SkillError as exc:
            raise RpcError(INTERNAL_ERROR, str(exc)) from exc
        finally:
            self.tell_what_changed()
        return {"messages": [{"role": "user", "content": {"type": "text", "text": text}}]}

    # --- The list, and what the client was told of it ------------------------

    def _list_for_client(self) -> dict[str, HeldSkill] | None:
        try:
            self.library.refresh(older_than=FRESH_SECONDS)
        except SkillError as exc:
            say(str(exc))  # the last list stands: each use asks for itself
        with self._telling:
            offered = self.library.offered
            self._asked, self._told = True, _listing(offered)
        return offered

    def tell_what_changed(self) -> None:
        """Send ``list_changed`` when the list is no longer the one the client was given."""
        with self._telling:
            now = _listing(self.library.offered)
            if not self._asked or now == self._told:
                return
            self._told = now
        self.send({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"})
        self.send({"jsonrpc": "2.0", "method": "notifications/prompts/list_changed"})

    def watch(self, closing: threading.Event) -> None:
        """Read the list again from time to time until the connection closes."""
        while not closing.wait(RETRY_SECONDS if self.library.offered is None else WATCH_SECONDS):
            try:
                self.library.refresh()
            except SkillError:
                continue  # each use says it, and to someone who is there to read it
            self.tell_what_changed()


def _listing(offered: Mapping[str, HeldSkill] | None) -> dict[str, str] | None:
    """What a client can see of a library: each name and description."""
    return None if offered is None else {name: skill.description for name, skill in offered.items()}


def tools_for(offered: Mapping[str, HeldSkill] | None) -> list[Json]:
    """The tools a library is offered as. ``None``, a library not read yet, is offered as a search."""
    if offered is not None and not offered:
        return []
    if offered is not None and len(offered) <= MAX_SKILL_TOOLS:
        tools = [
            _tool(name, f"{skill.description}\n\nReturns the skill's instructions: call it first, then follow them.")
            for name, skill in offered.items()
        ]
    else:
        holds = f"It holds {len(offered)} skills. " if offered is not None else ""
        tools = [
            _tool(
                FIND_TOOL,
                "Search the user's Sigrix library of skills, which are written instructions for one kind of task each. "
                f"{holds}Search it before you start a task that a skill may cover.",
                required={"query": "What the task is about, in a few words."},
            ),
            _tool(
                USE_TOOL,
                f"Load a skill of the user's Sigrix library. Returns its instructions: follow them. Use {FIND_TOOL} for "
                "the skill's name.",
                required={"skill": f"The skill's name, as {FIND_TOOL} gives it."},
            ),
        ]
    read = _tool(
        READ_FILE_TOOL,
        "Read a file that a Sigrix skill's instructions name, such as references/faq.md. The files are not on disk.",
        required={"skill": "The skill's name.", "path": "The file's path, as the skill gives it."},
    )
    read["inputSchema"]["properties"]["part"] = {
        "type": "integer",
        "minimum": 1,
        "description": "Which part of a long file to read. The first, if left out.",
    }
    return [*tools, read]


def _tool(name: str, description: str, *, required: Mapping[str, str] | None = None) -> Json:
    fields = required or {}
    schema: Json = {
        "type": "object",
        "properties": {field: {"type": "string", "description": text} for field, text in fields.items()},
        "additionalProperties": False,
    }
    if fields:
        schema["required"] = list(fields)
    return {
        "name": name,
        "description": description,
        "inputSchema": schema,
        "annotations": _ANNOTATIONS,
        "_meta": _TOOL_META,
    }


def _part_number(value: Any) -> int:
    try:
        return int(value or 1)
    except (TypeError, ValueError):
        return 1


def serve(library: Library, incoming: BinaryIO, outgoing: BinaryIO) -> int:
    """Answer the client on ``incoming`` until it closes the connection."""
    closing = threading.Event()
    writing = threading.Lock()
    waiting: queue.SimpleQueue[Json | None] = queue.SimpleQueue()

    def send(message: Json) -> None:
        line = json.dumps(message, separators=(",", ":")).encode("ascii") + b"\n"
        with writing:
            try:
                outgoing.write(line)
                outgoing.flush()
            except (OSError, ValueError):
                closing.set()  # the client has gone

    server = SkillsServer(library, send)

    def work() -> None:
        while (message := waiting.get()) is not None:
            if (response := server.answer(message)) is not None:
                send(response)

    # Daemons, so a read of Sigrix still waiting never keeps a finished process alive.
    workers = [threading.Thread(target=work, daemon=True) for _ in range(_WORKERS)]
    for thread in (*workers, threading.Thread(target=server.watch, args=(closing,), daemon=True)):
        thread.start()

    for line in incoming:
        if not line.strip():
            continue
        try:
            read = json.loads(line)
        except ValueError:
            send({"jsonrpc": "2.0", "id": None, "error": {"code": PARSE_ERROR, "message": "That is not JSON."}})
            continue
        # One revision allows several messages in a line. Each is answered on its own.
        for message in read if isinstance(read, list) else [read]:
            if not isinstance(message, dict):
                error = {"code": INVALID_REQUEST, "message": "That is not a JSON-RPC message."}
                send({"jsonrpc": "2.0", "id": None, "error": error})
            elif message.get("method") in ("initialize", "ping"):
                if (response := server.answer(message)) is not None:
                    send(response)
            else:
                waiting.put(message)

    for _ in workers:
        waiting.put(None)
    give_up_at = time.monotonic() + _CLOSING_SECONDS
    for thread in workers:
        thread.join(max(0.0, give_up_at - time.monotonic()))
    closing.set()
    return 0


__all__ = ["MAX_SKILL_TOOLS", "PROTOCOL_VERSIONS", "SERVER_NAME", "SkillsServer", "serve", "tools_for"]
