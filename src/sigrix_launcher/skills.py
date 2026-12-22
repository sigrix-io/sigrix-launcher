"""The skills a buyer holds, read from Sigrix each time one is used and kept nowhere.

:class:`SkillSource` is the connection: the list of what the token's buyer holds,
and one file of one skill. :class:`Library` is what a client is offered from the
last list, and what a use of a skill answers. ``skills_server`` puts it on stdio.

**A use is a read.** No file's text is kept once it is answered, so a purchase
that was refunded ends at the next use, and there is no copy to fall back on.
Nothing here writes to disk.

**"Not yours" and "no answer" are kept apart.** A ``404`` is Sigrix saying that
this account has no such file, and only that may be told as a purchase that
ended. A ``503``, a timeout or a body that fails its digest says nothing about
the purchase (:class:`NoAnswer`). One file's ``404`` is also what a file its
seller has just replaced answers, so the list is read again before a buyer is
told that a purchase ended.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import threading
import time
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from sigrix_runtime.postern import PATH_PREFIX
from sigrix_runtime.postern.pull import REPR_DIGEST_HEADER, sha256_from_repr_digest
from sigrix_runtime.postern.transport import TransportError, open_response

from sigrix_launcher.launcher import TOKEN_ENV, Account

SKILLS_PATH = f"{PATH_PREFIX}/skills"
SKILL_MD = "SKILL.md"
READ_FILE_TOOL = "read_skill_file"

#: Which client the skills are read in, as it named itself when it connected.
CLIENT_HEADER = "X-Sigrix-Client"

REQUEST_TIMEOUT_SECONDS = 15
#: The most one answer may hold. A skill's files are 1 MB together at most, and a
#: list is a few kilobytes a skill; these bound a distributor that sends more.
MAX_LIST_BYTES = 8 * 1024 * 1024
MAX_FILE_BYTES = 4 * 1024 * 1024

#: How much of a file one answer carries. Clients cut a longer answer short, or
#: write it to disk, so a longer file is read in parts.
PART_CHARACTERS = 40_000

#: Some clients refuse a tool whose name and server name together pass 60
#: characters, so a longer skill name is cut.
MAX_TOOL_NAME = 40

_MATCHES = 10
_SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,199}")
_SAFE_PATH = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9][A-Za-z0-9._-]*)*")
_TAGGED = re.compile(r"-[0-9a-f]{8}\Z")
_FRONTMATTER = re.compile(r"\A---[ \t]*\r?\n.*?\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)


class SkillError(RuntimeError):
    """Why a skill was not served. ``str()`` is what the buyer, or their model, reads."""


class NoAnswer(SkillError):
    """Sigrix did not answer, or not with something usable. Says nothing about a purchase."""


class TokenRefused(SkillError):
    """Sigrix has no account for this token."""


class PurchaseEnded(SkillError):
    """A skill this account held is no longer in its list."""


class NoSuchSkill(SkillError):
    """No skill of this name was ever offered here."""


class NoSuchFile(SkillError):
    """The skill is held, and carries no file of this name."""


class _NotFound(Exception):
    """A ``404``, before it is known what it is about."""


@dataclass(frozen=True)
class SkillFile:
    path: str
    size: int
    sha256: str


@dataclass(frozen=True)
class HeldSkill:
    """One skill as Sigrix lists it."""

    id: str
    name: str
    description: str
    url: str
    files: tuple[SkillFile, ...]

    @property
    def references(self) -> tuple[SkillFile, ...]:
        return tuple(file for file in self.files if file.path != SKILL_MD)

    def file(self, path: str) -> SkillFile | None:
        return next((file for file in self.files if file.path == path), None)


class SkillSource:
    """The two reads: what the token's buyer holds, and one file of one skill."""

    def __init__(self, account: Account, *, timeout: float = REQUEST_TIMEOUT_SECONDS) -> None:
        self.account = account
        self.timeout = timeout
        self._client = ""

    def name_client(self, name: object) -> None:
        """Keep the client's name for itself, as printable ASCII a header can carry."""
        self._client = re.sub(r"[^\x20-\x7e]", "", str(name or "")).strip()[:80]

    def held(self) -> tuple[HeldSkill, ...]:
        """Every skill the buyer holds now, in the order Sigrix lists them."""
        try:
            content, _ = self._get(SKILLS_PATH, accept="application/json", max_bytes=MAX_LIST_BYTES)
        except _NotFound:
            raise TokenRefused(
                f"Sigrix did not accept the token in {TOKEN_ENV} for your skills. It was never filled in, has "
                "been replaced since, or is a runner token, which covers one listing and no skills. Copy the "
                f"token from {self.account.token_page} into this server's configuration and start it again."
            ) from None
        try:
            entries = json.loads(content)["skills"]
        except (ValueError, KeyError, TypeError):
            entries = None
        if not isinstance(entries, list):
            raise self.no_answer("it sent a list this launcher cannot read")
        return tuple(skill for skill in map(_held_skill, entries) if skill is not None)

    def read(self, skill: HeldSkill, path: str) -> bytes:
        """One file's bytes, checked against the digest sent with them."""
        content, digest = self._get(f"{SKILLS_PATH}/{skill.id}/{path}", accept="text/*", max_bytes=MAX_FILE_BYTES)
        computed = base64.b64encode(hashlib.sha256(content).digest()).decode("ascii")
        if sha256_from_repr_digest(digest) != computed:
            raise self.no_answer(f"{path} arrived without the checksum it was sent with")
        return content

    def _get(self, path: str, *, accept: str, max_bytes: int) -> tuple[bytes, str]:
        account = self.account
        headers = {CLIENT_HEADER: self._client} if self._client else None
        try:
            with open_response(
                account.distributor,
                path,
                token=account.token,
                accept=accept,
                timeout=self.timeout,
                extra_headers=headers,
            ) as response:
                status = int(response.status)
                content = response.read(max_bytes + 1)
                digest = response.getheader(REPR_DIGEST_HEADER) or ""
                retry_after = response.getheader("Retry-After") or ""
        except TransportError as exc:
            raise self.no_answer(str(exc)) from exc
        if status == 404:
            raise _NotFound
        if status != 200:
            raise self.no_answer(f"HTTP {status}", retry_after=retry_after)
        if len(content) > max_bytes:
            raise self.no_answer(f"its answer ran past {max_bytes:,} bytes")
        return content, digest

    def no_answer(self, reason: str, *, retry_after: str = "") -> NoAnswer:
        when = f"in {int(retry_after)} seconds" if re.fullmatch(r"[0-9]{1,5}", retry_after) else "in a minute"
        return NoAnswer(
            f"{self.account.distributor} did not answer with your skills just now ({reason}). That says nothing "
            f"about your purchases, which stand as they did. Try again {when}."
        )


def _held_skill(entry: Any) -> HeldSkill | None:
    """An entry of the list, or ``None`` for one there is no asking for by name."""
    if not isinstance(entry, Mapping):
        return None
    skill_id, name = str(entry.get("id") or ""), str(entry.get("name") or "").strip()
    if not name or not _SAFE_ID.fullmatch(skill_id):
        return None
    listed = entry.get("files")
    files = [
        SkillFile(path=file["path"], size=file["size"], sha256=str(file.get("sha256") or ""))
        for file in (listed if isinstance(listed, list) else [])
        if isinstance(file, Mapping)
        and isinstance(file.get("size"), int)
        and _SAFE_PATH.fullmatch(str(file.get("path") or ""))
    ]
    return HeldSkill(
        id=skill_id,
        name=name,
        description=str(entry.get("description") or "").strip(),
        url=str(entry.get("url") or ""),
        files=tuple(files),
    )


def tool_names(skills: Iterable[HeldSkill]) -> dict[str, HeldSkill]:
    """The name each skill is offered under: its own, unless two share it or it is too long.

    Two sellers may give a skill the same name. Each of them is then offered with
    the first eight characters of its id's SHA-256 after the name, so neither is
    taken for the other and the names do not depend on the order they were bought in.
    A name that ends as those do is tagged as well, or a seller could choose the one
    that another's skill is offered under.
    """
    held = list(skills)
    slugs = {skill.id: re.sub(r"[^a-z0-9]+", "-", skill.name.lower()).strip("-") for skill in held}
    shared = Counter(slugs.values())
    names = {}
    for skill in held:
        slug = slugs[skill.id]
        if not slug or shared[slug] > 1 or len(slug) > MAX_TOOL_NAME or _TAGGED.search(slug):
            tag = hashlib.sha256(skill.id.encode("utf-8")).hexdigest()[:8]
            slug = f"{slug[: MAX_TOOL_NAME - len(tag) - 1].rstrip('-') or 'skill'}-{tag}"
        names[slug] = skill
    return names


class Library:
    """What a client is offered, and what each use of it answers.

    Safe to call from several threads. The list is read by one of them at a time.
    """

    def __init__(self, source: SkillSource) -> None:
        self.source = source
        #: By the name each is offered under. ``None`` until Sigrix has answered once.
        self.offered: dict[str, HeldSkill] | None = None
        #: Every skill ever offered here, as last listed, by its id and by each name it was offered
        #: under. A client still showing one that has gone is told what became of it.
        self._by_id: dict[str, HeldSkill] = {}
        self._by_name: dict[str, HeldSkill] = {}
        self._reading = threading.Lock()
        self._read_at: float | None = None

    def refresh(self, *, older_than: float = 0) -> None:
        """Read the list again, unless the one held was asked for less than ``older_than`` seconds ago."""
        wanted_since = time.monotonic() - older_than
        with self._reading:
            # Another thread may have read it while this one waited.
            if self._read_at is not None and self._read_at > wanted_since:
                return
            asked_at = time.monotonic()
            offered = tool_names(self.source.held())
            self._by_id.update({skill.id: skill for skill in offered.values()})
            self._by_name.update(offered)
            self.offered = offered
            self._read_at = asked_at

    def use(self, name: str) -> str:
        """The skill's instructions, read now, and how to read the files they name."""
        skill = self._held(name)
        text = self._read(skill, SKILL_MD)
        # What was just read is newer than the list when the two disagree.
        listed = skill.file(SKILL_MD)
        if listed is not None and listed.sha256 != hashlib.sha256(text).hexdigest():
            try:
                self.refresh()
                skill = self._held(name)
            except NoAnswer:
                pass
        body = _FRONTMATTER.sub("", _text(text), count=1).strip()
        lines = [
            f'These are the instructions of the skill "{skill.name}", from the user\'s Sigrix library. '
            "Follow them for what the user asked."
        ]
        if skill.references:
            lines += [
                "",
                "Its other files are not on disk. When the instructions name one, read it with the "
                f'{READ_FILE_TOOL} tool, giving skill "{self._name_of(skill, name)}" and the path:',
                *(f"- {file.path} ({file.size:,} bytes)" for file in skill.references),
            ]
        first, count = _part(body, 1)
        if count > 1:
            lines += [
                "",
                f"The instructions come in {count} parts and this is the first. Read the rest before you start, with "
                f'the {READ_FILE_TOOL} tool, giving skill "{self._name_of(skill, name)}", path "{SKILL_MD}" and '
                "part 2 onwards.",
            ]
        return "\n".join([*lines, "", "---", "", first])

    def read_file(self, name: str, path: str, part: int = 1) -> str:
        """One of the skill's files, read now. A long one comes in parts."""
        skill = self._held(name)
        found = _listed_path(skill, path)
        if found is None:  # added since the list was read, or not the skill's at all
            self.refresh()
            skill = self._held(name)
            found = _listed_path(skill, path)
        if found is None:
            raise _no_such_file(skill, path)
        text = _text(self._read(skill, found))
        if found == SKILL_MD:
            text = _FRONTMATTER.sub("", text, count=1).strip()
        content, count = _part(text, part)
        if count == 1 and part == 1:
            return content
        if not 1 <= part <= count:
            raise NoSuchFile(f"{found} has {count} part{'s' if count > 1 else ''}, and part {part} is not one.")
        more = f" Ask again with part {part + 1} for the next." if part < count else ""
        return f"[{found}, part {part} of {count}.{more}]\n\n{content}"

    def search(self, query: str) -> str:
        """The skills whose name or description has the query's words, the best match first."""
        try:
            self.refresh(older_than=30)
        except NoAnswer:
            if self.offered is None:
                raise
        offered = self.offered or {}
        if not offered:
            return f"This Sigrix account holds no skills yet. Skills are at {self.source.account.distributor}/marketplace/skills."
        texts = {name: f"{name} {skill.description}".lower() for name, skill in offered.items()}
        scores: Counter[str] = Counter()
        for word in set(re.findall(r"[^\W_]{3,}", query.lower())):
            # The fewer skills have a word, the more it says, so "the" counts for next to nothing.
            having = [name for name, text in texts.items() if word in text]
            for name in having:
                scores[name] += (300 if word in name else 100) // len(having)
        best = sorted(scores, key=lambda name: (-scores[name], name))[:_MATCHES]
        if not best:
            return "\n".join(["No skill matches those words. The library holds:", *(f"- {name}" for name in offered)])
        return "\n".join(f"- {name}: {offered[name].description}" for name in best)

    def _held(self, name: str) -> HeldSkill:
        """The skill a client means by ``name``, its id or a name it was offered under.

        Asked for in a new list when nothing here is called that.

        One that left the list is still returned, for its own read to say why: Sigrix
        also leaves out a skill it has trouble with, and answers its read with a ``503``.
        """
        wanted = str(name or "").strip()
        skill = self._meant(wanted)
        if skill is None:
            self.refresh()
            skill = self._meant(wanted)
        if skill is not None:
            return skill
        listed = ", ".join(self.offered or {}) or "none"
        raise NoSuchSkill(f"There is no skill {wanted!r} in this Sigrix library. It holds: {listed}.")

    def _meant(self, name: str) -> HeldSkill | None:
        # An id before a name: a seller chooses the name, and could choose another skill's id.
        skill = self._by_id.get(name) or self._by_name.get(name)
        return None if skill is None else self._by_id[skill.id]

    def _name_of(self, skill: HeldSkill, asked: str) -> str:
        return next((name for name, held in (self.offered or {}).items() if held.id == skill.id), asked)

    def _read(self, skill: HeldSkill, path: str) -> bytes:
        try:
            return self.source.read(skill, path)
        except _NotFound:
            pass
        self.refresh()
        now = next((held for held in (self.offered or {}).values() if held.id == skill.id), None)
        if now is None:
            raise self._ended(skill)
        if now.file(path) is None:
            raise _no_such_file(now, path)
        try:
            return self.source.read(now, path)
        except _NotFound:
            raise self.source.no_answer(f"it lists {path} and would not send it") from None

    def _ended(self, skill: HeldSkill) -> PurchaseEnded:
        page = f"The skill's page is {skill.url}, and the" if skill.url else "The"
        return PurchaseEnded(
            f'Sigrix no longer serves the skill "{skill.name}" to this account: the purchase no longer stands, '
            f"after a refund for example, or the skill was taken down. Tell the user. {page} account's purchases are "
            f"at {self.source.account.purchases_page}."
        )


def _listed_path(skill: HeldSkill, path: str) -> str | None:
    """The path the list gives for the file a model asked for, by its path or by its name alone."""
    wanted = str(path or "").strip().removeprefix("./")
    if skill.file(wanted) is not None:
        return wanted
    named = [file.path for file in skill.files if file.path.rpartition("/")[2] == wanted]
    return named[0] if len(named) == 1 else None


def _no_such_file(skill: HeldSkill, path: str) -> NoSuchFile:
    listed = ", ".join(file.path for file in skill.references) or f"nothing beside its {SKILL_MD}"
    return NoSuchFile(f'The skill "{skill.name}" has no file {path!r}. It carries {listed}.')


def _text(content: bytes) -> str:
    return content.decode("utf-8-sig", errors="replace")


def _part(text: str, number: int) -> tuple[str, int]:
    """Part ``number`` of a text, cut at line ends where it has them, and how many parts there are."""
    parts, start = [], 0
    while start < len(text):
        end = start + PART_CHARACTERS
        if end < len(text):
            end = text.rfind("\n", start, end) + 1 or end
        parts.append(text[start:end])
        start = end
    parts = parts or [""]
    return (parts[number - 1] if 1 <= number <= len(parts) else ""), len(parts)


__all__ = [
    "CLIENT_HEADER",
    "MAX_TOOL_NAME",
    "PART_CHARACTERS",
    "READ_FILE_TOOL",
    "HeldSkill",
    "Library",
    "NoAnswer",
    "NoSuchFile",
    "NoSuchSkill",
    "PurchaseEnded",
    "SkillError",
    "SkillFile",
    "SkillSource",
    "TokenRefused",
    "tool_names",
]
