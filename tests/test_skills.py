"""The skills mode, against a distributor on loopback.

Acceptance, one section each:

- each skill the buyer holds is a tool and a prompt, and a use of one is a read of Sigrix;
- a refund shows at the next use, and a failure is never told as one;
- a skill's other files are read the same way, in parts when they are long;
- two skills of one name are told apart, and a large library is offered as a search;
- a skill bought or gone meanwhile reaches the client;
- nothing but the protocol is on stdout, and nothing is written to disk. Both are
  asked of a real process, because neither can be proved from inside one.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from conftest import TOKEN, ServedSkill

from sigrix_launcher import skills, skills_server
from sigrix_launcher.launcher import Account
from sigrix_launcher.skills import CLIENT_HEADER, Library, SkillSource, tool_names
from sigrix_launcher.skills_server import MAX_SKILL_TOOLS, PROTOCOL_VERSIONS, SkillsServer

FAQ = b"# Returns\n\nThirty days, with the receipt.\n"


def _shop_replies(**fields: Any) -> ServedSkill:
    return ServedSkill(id="skill-0a1b", name="shop-replies", references={"references/faq.md": FAQ}, **fields)


class Client:
    """An MCP client's side of one connection, without the pipe."""

    def __init__(self, distributor: Any) -> None:
        source = SkillSource(Account(token=TOKEN, distributor=distributor.base_url), timeout=5)
        self.received: list[dict[str, Any]] = []
        self.library = Library(source)
        self.server = SkillsServer(self.library, self.received.append)
        self.ask("initialize", protocolVersion="2025-06-18", clientInfo={"name": "claude-code", "version": "2"})

    def answer(self, method: str, **params: Any) -> dict[str, Any]:
        response = self.server.answer({"jsonrpc": "2.0", "id": 7, "method": method, "params": params})
        assert response is not None and response["id"] == 7
        return response

    def ask(self, method: str, **params: Any) -> Any:
        response = self.answer(method, **params)
        assert "error" not in response, response
        return response["result"]

    def tools(self) -> dict[str, dict[str, Any]]:
        return {tool["name"]: tool for tool in self.ask("tools/list")["tools"]}

    def call(self, name: str, **arguments: Any) -> str:
        result = self.ask("tools/call", name=name, arguments=arguments)
        assert result["isError"] is False, result
        return str(result["content"][0]["text"])

    def refused(self, name: str, **arguments: Any) -> str:
        result = self.ask("tools/call", name=name, arguments=arguments)
        assert result["isError"] is True, result
        return str(result["content"][0]["text"])

    def notified(self) -> list[str]:
        return [message["method"] for message in self.received]


# ---------------------------------------------------------------------------
# A use of a skill is a read of Sigrix
# ---------------------------------------------------------------------------


def test_each_skill_held_is_a_tool_and_a_prompt_under_its_own_description(distributor: Any) -> None:
    distributor.skills = [
        _shop_replies(description="Answers a customer. Use for a shop's mail."),
        ServedSkill("s2", "b"),
    ]
    client = Client(distributor)

    tools = client.tools()
    assert list(tools) == ["shop-replies", "b", "read_skill_file"]
    assert tools["shop-replies"]["description"].startswith("Answers a customer. Use for a shop's mail.")
    assert tools["shop-replies"]["inputSchema"] == {"type": "object", "properties": {}, "additionalProperties": False}
    assert client.ask("prompts/list")["prompts"][0] == {
        "name": "shop-replies",
        "description": "Answers a customer. Use for a shop's mail.",
    }


def test_a_call_answers_the_instructions_without_their_frontmatter(distributor: Any) -> None:
    distributor.skills = [_shop_replies(body="Say hello.\n\n---\n\nThen say goodbye.")]

    said = Client(distributor).call("shop-replies")

    assert said.endswith("Say hello.\n\n---\n\nThen say goodbye.")
    assert "license:" not in said
    assert "references/faq.md" in said and "read_skill_file" in said


def test_a_prompt_answers_what_the_tool_does(distributor: Any) -> None:
    distributor.skills = [_shop_replies()]
    client = Client(distributor)

    message = client.ask("prompts/get", name="shop-replies")["messages"][0]
    assert message == {"role": "user", "content": {"type": "text", "text": client.call("shop-replies")}}


def test_every_use_reads_again_and_names_the_client(distributor: Any) -> None:
    distributor.skills = [_shop_replies(body="First.")]
    client = Client(distributor)
    assert client.call("shop-replies").endswith("First.")

    distributor.skills = [_shop_replies(body="Second.")]
    assert client.call("shop-replies").endswith("Second.")

    reads = [headers for path, headers in distributor.requests if path.endswith("/SKILL.md")]
    assert len(reads) == 2
    assert {read[CLIENT_HEADER] for read in reads} == {"claude-code"}
    assert {read["Authorization"] for read in reads} == {f"Bearer {TOKEN}"}


def test_a_file_the_seller_added_is_named_with_the_instructions_that_name_it(distributor: Any) -> None:
    distributor.skills = [ServedSkill("skill-0a1b", "shop-replies", body="Short.")]
    client = Client(distributor)
    client.tools()

    distributor.skills = [_shop_replies(body="Now read references/faq.md.")]
    assert "- references/faq.md (" in client.call("shop-replies")


@pytest.mark.parametrize("name", ["claude\r\nX-Evil: 1", "Клиент", None, 7, "x" * 500])
def test_a_clients_name_never_breaks_the_request(distributor: Any, name: Any) -> None:
    distributor.skills = [_shop_replies()]
    client = Client(distributor)
    client.ask("initialize", clientInfo={"name": name})

    client.call("shop-replies")
    sent = distributor.requests[-1][1]
    assert "X-Evil" not in sent and len(sent.get(CLIENT_HEADER, "")) <= 80


# ---------------------------------------------------------------------------
# A refund, and what is not one
# ---------------------------------------------------------------------------


def test_a_refund_shows_at_the_next_use_and_the_old_text_is_never_answered(distributor: Any) -> None:
    refunded, kept = _shop_replies(body="The secret sauce."), ServedSkill("s2", "kept")
    distributor.skills = [refunded, kept]
    client = Client(distributor)
    client.tools()
    assert "secret sauce" in client.call("shop-replies")

    distributor.skills = [kept]
    said = client.refused("shop-replies")
    assert "the purchase no longer stands" in said and refunded.url in said and "/account/purchases" in said
    assert "secret sauce" not in said
    # The client is told to look again, and one that does not is told the same.
    assert client.notified() == ["notifications/tools/list_changed", "notifications/prompts/list_changed"]
    assert "shop-replies" not in client.tools()
    assert client.refused("shop-replies") == said == client.refused("use_skill", skill=refunded.id)
    assert client.answer("prompts/get", name="shop-replies")["error"]["message"] == said
    assert "no longer stands" in client.refused("read_skill_file", skill="shop-replies", path="references/faq.md")


@pytest.mark.parametrize("status", [429, 500, 503])
def test_a_failure_is_told_as_try_again_and_never_as_a_purchase_that_ended(distributor: Any, status: int) -> None:
    distributor.skills = [_shop_replies()]
    client = Client(distributor)
    client.tools()

    distributor.file_status = status
    said = client.refused("shop-replies")
    assert "Try again" in said and "no longer stands" not in said
    assert ("in 60 seconds" in said) is (status == 503)

    distributor.file_status = 200
    assert client.call("shop-replies")


def test_a_refused_file_says_nothing_about_the_purchase_until_the_list_does(distributor: Any) -> None:
    distributor.skills = [_shop_replies()]
    client = Client(distributor)
    client.tools()

    distributor.file_status, distributor.list_status = 404, 503
    said = client.refused("shop-replies")
    assert "Try again" in said and "no longer stands" not in said

    distributor.list_status = 200  # still held, by the list
    said = client.refused("shop-replies")
    assert "Try again" in said and "no longer stands" not in said


def test_a_skill_left_out_of_the_list_is_not_told_as_ended_while_its_read_fails(distributor: Any) -> None:
    """What Sigrix answers for a skill it cannot compile: no entry in the list, and a 503 for its files."""
    distributor.skills = [_shop_replies()]
    client = Client(distributor)
    client.tools()

    distributor.skills, distributor.file_status = [], 503
    client.library.refresh()
    said = client.refused("shop-replies")
    assert "Try again" in said and "no longer stands" not in said


def test_a_distributor_that_is_gone_is_told_as_try_again(distributor: Any) -> None:
    distributor.skills = [_shop_replies()]
    client = Client(distributor)
    client.tools()

    distributor.stop()
    said = client.refused("shop-replies")
    assert "Try again" in said and "no longer stands" not in said
    assert "shop-replies" in client.tools(), "the last list stands while Sigrix does not answer"


@pytest.mark.parametrize("digest", ["", "sha-256=:AAAA:"])
def test_text_that_fails_its_checksum_is_not_answered(distributor: Any, digest: str) -> None:
    distributor.skills = [_shop_replies(body="Altered.")]
    distributor.digest = digest

    said = Client(distributor).refused("shop-replies")
    assert "Altered." not in said and "Try again" in said


@pytest.mark.parametrize("bound", ["MAX_FILE_BYTES", "MAX_LIST_BYTES"])
def test_an_answer_past_its_bound_is_not_read(distributor: Any, monkeypatch: Any, bound: str) -> None:
    distributor.skills = [_shop_replies()]
    monkeypatch.setattr(skills, bound, 10)

    assert "ran past 10 bytes" in Client(distributor).refused("shop-replies")


def test_a_token_replaced_while_the_server_runs_is_named_and_the_tools_stay(distributor: Any) -> None:
    distributor.skills = [_shop_replies()]
    client = Client(distributor)
    client.tools()

    distributor.list_status = distributor.file_status = 404
    said = client.refused("shop-replies")
    assert "did not accept the token" in said and "/account/plugins" in said and "no longer stands" not in said
    assert "shop-replies" in client.tools()


# ---------------------------------------------------------------------------
# The files a skill's instructions name
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("path", ["references/faq.md", "./references/faq.md", "faq.md"])
def test_a_reference_file_is_read_by_its_path_or_its_name(distributor: Any, path: str) -> None:
    distributor.skills = [_shop_replies()]

    assert Client(distributor).call("read_skill_file", skill="shop-replies", path=path) == FAQ.decode()


@pytest.mark.parametrize("path", ["references/none.md", "../../../etc/passwd", "references/%66aq.md", ""])
def test_a_file_the_skill_does_not_carry_is_never_asked_for(distributor: Any, path: str) -> None:
    distributor.skills = [_shop_replies()]
    client = Client(distributor)

    said = client.refused("read_skill_file", skill="shop-replies", path=path)
    assert "has no file" in said and "It carries references/faq.md." in said
    assert set(distributor.paths()) == {"/postern/v0/skills"}


def test_a_file_replaced_under_its_reader_is_read_on_the_second_try(distributor: Any) -> None:
    distributor.skills = [_shop_replies()]
    client = Client(distributor)
    asked: list[str] = []

    def first_time_not_there(path: str) -> None:
        asked.append(path)
        distributor.file_status = 404 if len(asked) == 1 else 200

    distributor.before_file = first_time_not_there
    assert client.call("read_skill_file", skill="shop-replies", path="faq.md") == FAQ.decode()
    assert len(asked) == 2


def test_a_long_file_comes_in_parts_that_add_up_to_it(distributor: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(skills, "PART_CHARACTERS", 100)
    rates = "".join(f"country-{n},{n}\n" for n in range(40)) + "x" * 250
    distributor.skills = [ServedSkill("s1", "rates", references={"references/rates.csv": rates.encode()})]
    client = Client(distributor)

    def part(number: Any) -> tuple[str, str]:
        note, _, text = client.call("read_skill_file", skill="rates", path="rates.csv", part=number).partition("\n\n")
        return note, text

    note, text = part(1)
    count = int(note.split(" of ")[1].split(".")[0])
    assert text.endswith("\n"), "a part ends at the end of a line where there is one"
    assert "Ask again with part 2" in note and "Ask again" not in part(count)[0]
    assert "".join(part(n)[1] for n in range(1, count + 1)) == rates
    assert part("2") == part(2)
    assert f"has {count} parts" in client.refused("read_skill_file", skill="rates", path="rates.csv", part=count + 1)


def test_long_instructions_say_that_there_is_more_and_how_to_read_it(distributor: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(skills, "PART_CHARACTERS", 100)
    body = "\n".join(f"Step {n}." for n in range(40))
    distributor.skills = [ServedSkill("s1", "long", body=body)]
    client = Client(distributor)

    said = client.call("long")
    first = said.partition("\n---\n\n")[2]
    second = client.call("read_skill_file", skill="long", path="SKILL.md", part=2).partition("\n\n")[2]
    assert "part 2 onwards" in said and body.startswith(first + second)


# ---------------------------------------------------------------------------
# Names, and a large library
# ---------------------------------------------------------------------------


def test_two_skills_of_one_name_are_each_served_under_a_name_of_their_own(distributor: Any) -> None:
    one, two = ServedSkill("s1", "seo-audit", body="One."), ServedSkill("s2", "seo-audit", body="Two.")
    distributor.skills = [one]
    client = Client(distributor)
    assert "seo-audit" in client.tools()

    distributor.skills = [two, one]
    client.library.refresh()
    names = [name for name in client.tools() if name.startswith("seo-audit")]
    assert len(names) == 2 and "seo-audit" not in names
    assert sorted(client.call(name)[-4:] for name in names) == ["One.", "Two."]
    # A client still showing the first one's old name is given the first one, as it is now.
    distributor.skills = [two, ServedSkill("s1", "seo-audit", body="One.", references={"references/new.md": b"x"})]
    client.library.refresh()
    said = client.call("seo-audit")
    assert said.endswith("One.") and "references/new.md" in said


def test_a_skills_tool_name_is_what_the_site_can_work_out() -> None:
    """The site names the tool in a skill's stub, so this table is the rule, and a change to it breaks stubs."""

    def names(*held: tuple[str, str]) -> list[str]:
        return list(tool_names(skills.HeldSkill(i, n, "", "", ()) for i, n in held))

    long = "a-skill-with-a-name-as-long-as-the-format-lets-it-be-sixty-four-"[:63]
    assert names(("s1", "seo-audit"), ("s2", "b")) == ["seo-audit", "b"]
    assert names(("s1", "seo-audit"), ("s2", "seo-audit")) == ["seo-audit-e8bc163c", "seo-audit-ad328846"]
    # A name that already looks tagged is tagged too, so no seller can name a skill into another's tool.
    assert names(("s1", "seo-audit"), ("s2", "seo-audit"), ("s3", "seo-audit-e8bc163c")) == [
        "seo-audit-e8bc163c",
        "seo-audit-ad328846",
        "seo-audit-e8bc163c-41242b9f",
    ]
    assert names(("s1", "plan-20261222-notes"), ("s2", "deadbeef")) == ["plan-20261222-notes", "deadbeef"]
    assert names(("s1", long)) == ["a-skill-with-a-name-as-long-as-e8bc163c"]
    assert all(len(name) <= skills.MAX_TOOL_NAME for name in names(("s1", long), ("s2", long)))
    assert names(("s1", "Größe & Co")) == ["gr-e-co"]
    assert names(("s1", "Навык")) == ["skill-e8bc163c"]


def test_a_skill_named_as_anothers_id_is_not_given_for_it(distributor: Any) -> None:
    """A skill can be asked for by its id, and an id can be a name a seller may choose."""
    distributor.skills = [
        ServedSkill("0a1b-2c3d", "seo-audit", body="Real."),
        ServedSkill("s2", "0a1b-2c3d", body="No."),
    ]
    client = Client(distributor)

    assert client.call("use_skill", skill="0a1b-2c3d").endswith("Real.")
    assert client.call("use_skill", skill="s2").endswith("No.")

    distributor.skills.pop(0)  # refunded
    client.library.refresh()
    assert 'the skill "seo-audit"' in client.refused("use_skill", skill="0a1b-2c3d")


def _large_library() -> list[ServedSkill]:
    held = [
        ServedSkill(f"s{n}", f"skill-{n}", description=f"The one for numbered task {n}.")
        for n in range(MAX_SKILL_TOOLS)
    ]
    return [*held, ServedSkill("mail", "shop-replies", description="The one for answering a customer's mail.")]


def test_a_large_library_is_offered_as_a_search(distributor: Any) -> None:
    distributor.skills = _large_library()
    client = Client(distributor)

    assert list(client.tools()) == ["find_skill", "use_skill", "read_skill_file"]
    assert "It holds 21 skills." in client.tools()["find_skill"]["description"]
    assert len(client.ask("prompts/list")["prompts"]) == 21
    # One word that few skills have outweighs four that nearly all of them do.
    found = client.call("find_skill", query="the one numbered task for a customer").splitlines()
    assert found[0] == "- shop-replies: The one for answering a customer's mail."
    assert client.call("use_skill", skill="shop-replies").endswith("Answer in the shop's voice.")

    distributor.skills.pop(0)
    client.library.refresh()
    assert "find_skill" not in client.tools() and "shop-replies" in client.tools()


def test_a_search_that_finds_nothing_names_what_there_is(distributor: Any) -> None:
    distributor.skills = _large_library()
    client = Client(distributor)

    assert "- skill-0\n" in client.call("find_skill", query="xylophone")
    assert "It holds: skill-0," in client.refused("use_skill", skill="xylophone")
    assert client.answer("tools/call", name="xylophone")["error"]["code"] == skills_server.INVALID_PARAMS


# ---------------------------------------------------------------------------
# A list that changes while the client is connected
# ---------------------------------------------------------------------------


def _watched(client: Client, monkeypatch: Any) -> threading.Event:
    monkeypatch.setattr(skills_server, "WATCH_SECONDS", 0.05)
    monkeypatch.setattr(skills_server, "RETRY_SECONDS", 0.05)
    closing = threading.Event()
    threading.Thread(target=client.server.watch, args=(closing,), daemon=True).start()
    return closing


def _wait_for(what: Any) -> None:
    deadline = time.monotonic() + 10
    while not what():
        assert time.monotonic() < deadline, "it never came"
        time.sleep(0.02)


def test_a_skill_bought_while_the_server_runs_is_announced_once(distributor: Any, monkeypatch: Any) -> None:
    distributor.skills = [_shop_replies()]
    client = Client(distributor)
    client.tools()
    closing = _watched(client, monkeypatch)
    time.sleep(0.3)
    assert client.notified() == [], "a list that did not change is not announced"

    distributor.skills = [_shop_replies(), ServedSkill("s2", "bought-since")]
    _wait_for(client.notified)
    time.sleep(0.3)
    closing.set()
    assert client.notified() == ["notifications/tools/list_changed", "notifications/prompts/list_changed"]
    assert "bought-since" in client.tools()


def test_a_start_without_an_answer_offers_the_search_until_there_is_one(distributor: Any, monkeypatch: Any) -> None:
    distributor.skills, distributor.list_status = [_shop_replies()], 503
    client = Client(distributor)

    assert list(client.tools()) == ["find_skill", "use_skill", "read_skill_file"]
    assert "Try again" in client.refused("find_skill", query="mail")

    closing = _watched(client, monkeypatch)
    time.sleep(0.2)  # several looks that get no answer either
    distributor.list_status = 200
    _wait_for(client.notified)
    closing.set()
    assert "shop-replies" in client.tools()


def test_an_account_with_no_skills_is_offered_none(distributor: Any) -> None:
    client = Client(distributor)

    assert client.tools() == {}
    assert "holds no skills yet" in client.call("find_skill", query="mail")


# ---------------------------------------------------------------------------
# The protocol
# ---------------------------------------------------------------------------


def test_the_revision_is_the_clients_when_it_is_one_of_ours_and_the_newest_when_not(distributor: Any) -> None:
    client = Client(distributor)

    for asked, answered in [*((v, v) for v in PROTOCOL_VERSIONS), ("2099-01-01", PROTOCOL_VERSIONS[0])]:
        assert client.ask("initialize", protocolVersion=asked)["protocolVersion"] == answered
    # What a client of a later revision asks first, and the answer that sends it to `initialize`.
    assert client.answer("server/discover")["error"]["code"] == skills_server.METHOD_NOT_FOUND


def test_a_failure_of_our_own_answers_the_request_and_keeps_the_connection(distributor: Any, capsys: Any) -> None:
    distributor.skills = [_shop_replies()]
    client = Client(distributor)
    client.library.use = lambda name: 1 / 0  # type: ignore[method-assign, assignment, return-value]

    assert client.answer("prompts/get", name="shop-replies")["error"]["code"] == skills_server.INTERNAL_ERROR
    captured = capsys.readouterr()
    assert "ZeroDivisionError" in captured.err and captured.out == ""


# ---------------------------------------------------------------------------
# A real process, on real pipes
# ---------------------------------------------------------------------------

#: Starts the console script's own `main` with every opened-for-writing path, new
#: folder and rename reported on stderr. An audit hook sees them whoever makes them.
_WATCHED_START = """\
import os, sys
WRITES = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC
def watch(event, args):
    wrote = event == "open" and isinstance(args[2], int) and args[2] & WRITES
    if wrote or event in ("os.mkdir", "os.rename", "os.link", "os.symlink", "tempfile.mkstemp", "tempfile.mkdtemp"):
        os.write(2, f"WROTE {event} {args[0]!r}\\n".encode())
sys.addaudithook(watch)
from sigrix_launcher.cli import main
if os.environ.get("CANARY"):
    open(os.environ["CANARY"], "w").close()
raise SystemExit(main(["skills"]))
"""


def _start(distributor: Any, home: Path, **env: str) -> subprocess.Popen[bytes]:
    source = str(Path(__file__).resolve().parents[1] / "src")
    return subprocess.Popen(
        [sys.executable, "-B", "-c", _WATCHED_START],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=home,
        env={
            **{key: value for key, value in os.environ.items() if key in ("PATH", "SYSTEMROOT", "LD_LIBRARY_PATH")},
            "PYTHONPATH": source,
            "HOME": str(home),
            "SIGRIX_TOKEN": TOKEN,
            "POSTERN_DISTRIBUTOR": distributor.base_url,
            **env,
        },
    )


def _request(number: int, method: str, **params: Any) -> bytes:
    return json.dumps({"jsonrpc": "2.0", "id": number, "method": method, "params": params}).encode() + b"\n"


def test_a_session_puts_only_the_protocol_on_stdout_and_nothing_on_disk(distributor: Any, tmp_path: Path) -> None:
    distributor.skills = [_shop_replies(body="Séparé\u2028par une ligne.")]
    process = _start(distributor, tmp_path)
    out, err = process.communicate(
        _request(1, "initialize", protocolVersion="2025-06-18", capabilities={}, clientInfo={"name": "cursor"})
        + b'{"jsonrpc": "2.0", "method": "notifications/initialized"}\n'
        + b"not json\n\n[1]\n"
        + _request(2, "tools/list")
        + _request(3, "tools/call", name="shop-replies", arguments={})
        + _request(4, "tools/call", name="read_skill_file", arguments={"skill": "shop-replies", "path": "faq.md"})
        + _request(5, "ping"),
        timeout=60,
    )

    assert process.returncode == 0, err
    messages = [json.loads(line) for line in out.split(b"\n") if line]
    assert all(message["jsonrpc"] == "2.0" for message in messages)
    assert out.isascii(), "a client that also ends lines at U+2028 would cut a message there"
    answered = {message["id"]: message for message in messages if message["id"] is not None}
    assert sorted(answered) == [1, 2, 3, 4, 5]
    assert [m["error"]["code"] for m in messages if m["id"] is None] == [-32700, -32600]
    assert answered[3]["result"]["content"][0]["text"].endswith("Séparé\u2028par une ligne.")
    assert answered[4]["result"]["content"][0]["text"] == FAQ.decode()
    assert b"WROTE" not in err, err
    assert list(tmp_path.iterdir()) == []
    assert TOKEN.encode() not in out + err


def test_the_check_for_writes_sees_one(distributor: Any, tmp_path: Path) -> None:
    process = _start(distributor, tmp_path, CANARY=str(tmp_path / "canary"))
    assert b"WROTE open" in process.communicate(timeout=60)[1]


def test_a_slow_read_holds_up_neither_a_ping_nor_another_skill(distributor: Any, tmp_path: Path) -> None:
    released = threading.Event()
    distributor.skills = [ServedSkill("slow", "slow", references={"references/slow.md": b"x"}), _shop_replies()]
    distributor.before_file = lambda path: released.wait(30) if path.endswith("slow.md") else None
    process = _start(distributor, tmp_path)
    assert process.stdin is not None and process.stdout is not None
    slow = {"name": "read_skill_file", "arguments": {"skill": "slow", "path": "slow.md"}}
    busy = skills_server._WORKERS
    assert busy > 1
    try:
        process.stdin.write(b"".join(_request(n, "tools/call", **slow) for n in range(1, busy)))
        process.stdin.write(_request(50, "tools/call", name="shop-replies"))
        process.stdin.flush()
        assert json.loads(process.stdout.readline())["id"] == 50
        process.stdin.write(_request(busy, "tools/call", **slow) + _request(51, "ping"))
        process.stdin.flush()
        assert json.loads(process.stdout.readline())["id"] == 51
        released.set()
        assert {json.loads(process.stdout.readline())["id"] for _ in range(busy)} == set(range(1, busy + 1))
    finally:
        released.set()
        process.communicate(timeout=60)


@pytest.mark.parametrize(
    ("env", "said"),
    [({}, b"runner token"), ({"SIGRIX_TOKEN": ""}, b"SIGRIX_TOKEN is not set")],
)
def test_a_token_that_cannot_be_used_stops_the_start_with_one_sentence(
    distributor: Any, tmp_path: Path, env: dict[str, str], said: bytes
) -> None:
    distributor.list_status = 404
    process = _start(distributor, tmp_path, **env)
    out, err = process.communicate(_request(1, "ping"), timeout=60)

    assert process.returncode == 1 and out == b""
    assert err.startswith(b"sigrix-launcher: ") and said in err and err.count(b"\n") == 1
