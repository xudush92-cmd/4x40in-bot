"""Conservative parsing and deduplication for user-supplied Telegram groups.

Invite hashes are access tokens. Callers may retain them only for the active
join flow and must never log or echo a target's raw value.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from urllib.parse import parse_qs, urlsplit


MAX_GROUP_JOIN_LINKS = 100
_URL_RE = re.compile(
    r"(?i)(?<![a-z0-9_.:/-])(?:(?:https?://)?(?:www\.)?)?"
    r"(?:t\.me|telegram\.me|telegram\.dog)/[^\s<>\"'`]+"
)
_TG_RESOLVE_RE = re.compile(r"(?i)tg://resolve\?[^\s<>\"'`]+")
_USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{4,31}$")
_MENTION_RE = re.compile(
    r"(?<![A-Za-z0-9_])@([A-Za-z][A-Za-z0-9_]{4,31})(?![A-Za-z0-9_])"
)
_INVITE_RE = re.compile(r"^[A-Za-z0-9_-]{4,128}$")
_TRAILING_URL_PUNCTUATION = ".,;:!?)]}>»”'\"`*"
_RESERVED_PATHS = {
    "addemoji", "addlist", "addstickers", "boost", "c", "confirmphone",
    "folder", "gift", "giftcode", "joinchat", "login", "passport",
    "proxy", "resolve", "share", "socks", "stories",
}
_ALLOWED_HOSTS = {"t.me", "telegram.me", "telegram.dog"}


@dataclass(frozen=True)
class GroupJoinTarget:
    kind: str  # "username" or "invite"
    value: str  # username without @, or private invite hash
    key: str  # canonical duplicate key; invite keys are secret, never log them

    @property
    def display(self) -> str:
        if self.kind == "username":
            return "@" + self.value
        return "🔒 Yopiq taklif havolasi"

    def as_state(self) -> dict[str, str]:
        """FSM uchun; maxfiy invite qiymat faqat xotirada qoladi."""
        return {"kind": self.kind, "value": self.value, "key": self.key}


@dataclass(frozen=True)
class GroupLinkParseResult:
    targets: tuple[GroupJoinTarget, ...]
    duplicates: int
    invalid_lines: int
    overflow: int


def _target_from_username(value: str) -> GroupJoinTarget | None:
    if not _USERNAME_RE.fullmatch(value):
        return None
    normalized = value.casefold()
    return GroupJoinTarget("username", normalized, "username:" + normalized)


def _target_from_invite(value: str) -> GroupJoinTarget | None:
    if not _INVITE_RE.fullmatch(value):
        return None
    # Invite hashes are case-sensitive; do not lowercase them.
    return GroupJoinTarget("invite", value, "invite:" + value)


def _trim_url_punctuation(raw_url: str) -> str:
    candidate = raw_url.strip()
    while candidate and candidate[-1] in _TRAILING_URL_PUNCTUATION:
        candidate = candidate[:-1]
    return candidate


def _parse_telegram_url(raw_url: str) -> GroupJoinTarget | None:
    candidate = _trim_url_punctuation(raw_url)
    if not candidate:
        return None
    if not re.match(r"(?i)^https?://", candidate):
        candidate = "https://" + candidate
    try:
        parsed = urlsplit(candidate)
    except ValueError:
        return None
    host = (parsed.hostname or "").casefold()
    if host not in _ALLOWED_HOSTS:
        return None

    parts = [part for part in parsed.path.split("/") if part]
    if not parts:
        return None
    first = parts[0]
    if first.startswith("+"):
        return _target_from_invite(first[1:]) if len(parts) == 1 else None
    if first.casefold() == "joinchat":
        return _target_from_invite(parts[1]) if len(parts) == 2 else None
    if first.casefold() == "s":
        if len(parts) < 2:
            return None
        parts = parts[1:]
        first = parts[0]
    if first.casefold() in _RESERVED_PATHS:
        return None
    target = _target_from_username(first)
    if target is None:
        return None
    # A public message link (t.me/name/123) still identifies the group.
    if len(parts) == 1 or (len(parts) == 2 and parts[1].isdigit()):
        return target
    return None


def _parse_tg_resolve(raw_url: str) -> GroupJoinTarget | None:
    candidate = _trim_url_punctuation(raw_url)
    try:
        query = parse_qs(urlsplit(candidate).query)
    except ValueError:
        return None
    domains = query.get("domain") or []
    return _target_from_username(domains[0]) if domains else None


def _line_index(text: str, offset: int) -> int:
    return text.count("\n", 0, offset)


def parse_group_link_batch(
    texts: str | list[str] | tuple[str, ...],
    *,
    max_links: int = MAX_GROUP_JOIN_LINKS,
) -> GroupLinkParseResult:
    """Extract joinable usernames/invite links, normalize and deduplicate.

    Supported forms include @username, bare username (one per line), Telegram
    public links, private invite links, and tg://resolve usernames. Display names
    alone are not guessed because they are not unique searchable identifiers.
    """
    if not isinstance(max_links, int) or isinstance(max_links, bool) or max_links < 0:
        raise ValueError("max_links must be a non-negative integer")
    if isinstance(texts, str):
        combined = texts
    else:
        combined = "\n".join(str(text) for text in texts)

    candidates: list[tuple[int, GroupJoinTarget]] = []
    valid_line_numbers: set[int] = set()
    url_spans: list[tuple[int, int]] = []

    def add(target: GroupJoinTarget | None, offset: int) -> None:
        if target is None:
            return
        valid_line_numbers.add(_line_index(combined, offset))
        candidates.append((offset, target))

    for match in _URL_RE.finditer(combined):
        url_spans.append(match.span())
        add(_parse_telegram_url(match.group(0)), match.start())

    for match in _TG_RESOLVE_RE.finditer(combined):
        url_spans.append(match.span())
        add(_parse_tg_resolve(match.group(0)), match.start())

    for match in _MENTION_RE.finditer(combined):
        if any(start <= match.start() < end for start, end in url_spans):
            continue
        add(_target_from_username(match.group(1)), match.start())

    # Bare usernames are accepted only when the whole line is a username after
    # removing common numbering/bullet/emoji/punctuation wrappers.
    line_offset = 0
    for index, line_with_ending in enumerate(combined.splitlines(keepends=True)):
        line = line_with_ending.rstrip("\r\n")
        if index not in valid_line_numbers:
            clean = re.sub(r"^\s*(?:(?:\d{1,3}\s*[.)])|[-*•])\s*", "", line)
            clean = re.sub(r"^[^A-Za-z0-9@]+", "", clean)
            clean = clean.strip(" \t`'\"<>[](){}.,;:!?✅✔️☑️➕➡️")
            if clean.startswith("@"):
                clean = clean[1:]
            target = _target_from_username(clean)
            if target:
                valid_line_numbers.add(index)
                candidates.append((line_offset, target))
        line_offset += len(line_with_ending)

    parsed_targets: list[GroupJoinTarget] = []
    seen: set[str] = set()
    duplicate_count = 0
    for _offset, target in sorted(candidates, key=lambda item: item[0]):
        if target.key in seen:
            duplicate_count += 1
            continue
        seen.add(target.key)
        parsed_targets.append(target)

    invalid_lines = sum(
        1
        for index, line in enumerate(combined.splitlines())
        if line.strip() and index not in valid_line_numbers
    )
    overflow = max(0, len(parsed_targets) - max_links)
    return GroupLinkParseResult(
        targets=tuple(parsed_targets[:max_links]),
        duplicates=duplicate_count,
        invalid_lines=invalid_lines,
        overflow=overflow,
    )
