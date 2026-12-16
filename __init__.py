"""lim-journal — automatic turn log in a daily note.

Every finished turn is appended to the day file (``<vault>/<folder>/YYYY-MM-DD.md``) under
``## Turn log``: time, short session id, what the user asked, what the assistant answered and
which tools ran. Task summaries in the same file stay hand-written; the hook only keeps the
chronology, so the diary never depends on the model remembering to log its own work.
"""
from __future__ import annotations

import fcntl
import logging
import os
import re
import threading
import time
from datetime import datetime
from pathlib import Path

log = logging.getLogger(__name__)

WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
SECTION = "## Turn log"
MAX_USER, MAX_REPLY = 220, 420
STALE_SECONDS = 900

_lock = threading.Lock()
_tools: dict[tuple, list] = {}  # (session_id, turn_id) -> tool names of the running turn
_seen: dict[tuple, float] = {}  # the same keys -> when the turn was first seen
_SECRET = re.compile(
    r"(?i)\b(?:sk|ghp|gho|xox[abp]|hf|glpat|AKIA|tvly)[-_][A-Za-z0-9_\-]{16,}"  # API keys and bot tokens
    r"|Bearer\s+[A-Za-z0-9._\-]{20,}"  # bearer credentials
    r"|\b\d{6,}:[A-Za-z0-9_\-]{30,}"  # bot API tokens of the <id>:<secret> shape
)
_WRAPPER = re.compile(r"\A\s*\[OUT-OF-BAND USER MESSAGE[^\n]*\]\s*\n(.*?)\n\s*\[/OUT-OF-BAND USER MESSAGE\]\s*\Z", re.S)


def _text(value) -> str:
    """Hook texts come as str or as a list of multimodal parts; lone UTF-16 surrogates would break a strict write."""
    if isinstance(value, str):
        text = value
    elif isinstance(value, (list, tuple)):
        text = "\n".join(str(part.get("text", "")) for part in value if isinstance(part, dict))
    else:
        text = "" if value is None else str(value)
    return text.encode("utf-8", "replace").decode("utf-8")


_MARKDOWN = re.compile(r"!?\[([^\]]*)\]\([^)]*\)|^#{1,6}\s+|[*_`>]+|^\s*[-•]\s+", re.M)


def _one_line(text: str, limit: int) -> str:
    flat = " ".join(_MARKDOWN.sub(lambda match: match.group(1) or "", re.sub(r"^\|.*$", "", text, flags=re.M)).split())
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip(" ,;:…") + "…"


def _kind(user: str, reply: str) -> str | None:
    """Turns that are not a conversation: notifications, compaction, restated requests."""
    head = user.lstrip()
    if head.startswith("[ASYNC DELEGATION BATCH COMPLETE"):
        return "subagent results arrived"
    if head.startswith("[IMPORTANT"):
        return "background task results arrived"
    if head.startswith("[CONTEXT COMPACTION") or reply.lstrip().startswith("[CONTEXT COMPACTION"):
        return "context compaction"
    return None


def _strip_prologue(user: str) -> str:
    """A request restated after a compaction arrives behind a service marker; the request itself is what was asked."""
    return re.sub(r"\A\s*\[STILL IN PROGRESS[^\n]*\]\s*", "", user).strip()


def _entry(now: datetime, session_id: str, user: str, reply: str, tools: list, platform: str) -> str:
    head = f"- **{now:%H:%M}** `{session_id[-6:]}`".replace(" ``", "")
    kind = _kind(user, reply)
    if kind:
        line = f"{head} — {kind}"
    elif user:
        line = f'{head} — user: "{_one_line(user, MAX_USER)}"'
    else:
        line = f"{head} — turn without user text ({platform or '?'})"
    if reply and kind != "context compaction":
        line += f"\n  assistant: {_one_line(reply, MAX_REPLY)} · tools: {', '.join(tools) or '—'}"
    return line + "\n"


def _template(now: datetime) -> str:
    return (
        f"---\ndate: {now:%Y-%m-%d}\ntags:\n  - diary\n---\n\n"
        f"# {now:%Y-%m-%d}, {WEEKDAYS[now.weekday()]}\n\n"
        f"## Day summary\n\n_(filled in at the end of the day)_\n\n## Tasks\n\n## Open\n\n{SECTION}\n"
    )


def _append(note: Path, block: str, now: datetime) -> None:
    """Put the entry at the end of the chronology section; several gateway sessions may share the day file."""
    note.parent.mkdir(parents=True, exist_ok=True)
    with open(note.with_name(note.name + ".lock"), "w") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        try:
            text = note.read_text(encoding="utf-8") if note.exists() else _template(now)
            heading = re.search(rf"^{re.escape(SECTION)}\s*$", text, re.M)
            if not heading:
                text, heading = text.rstrip() + f"\n\n{SECTION}\n", None
            if heading:
                following = re.search(r"^## ", text[heading.end():], re.M)
                cut = heading.end() + following.start() if following else len(text)
                before, after = text[:cut].rstrip() + "\n", text[cut:]
            else:
                before, after = text, ""
            if block.rstrip() in before:  # a plugin reload can wire the same hook twice: one turn, one entry
                return
            updated = before + block.rstrip() + "\n" + (("\n" + after.lstrip("\n")) if after.strip() else "")
            tmp = note.with_name(f".{note.name}.{os.getpid()}.tmp")
            tmp.write_text(updated, encoding="utf-8")
            os.replace(tmp, note)
        finally:
            fcntl.flock(lock_file, fcntl.LOCK_UN)


def _clean(ctx, text: str) -> str:
    """The hook payload is not redacted by the dispatcher, and the diary leaves Hermes' own stores."""
    try:
        redacted = ctx.redact_text(text, force=True)
        if redacted:
            return redacted
    except Exception:  # noqa: BLE001
        pass
    return _SECRET.sub("[secret]", text)


def register(ctx) -> None:
    def settings() -> tuple[str, str]:
        vault = str(ctx.get_config("vault_path") or "").strip()
        folder = str(ctx.get_config("folder") or "journal").strip().strip("/")
        return vault, folder

    def on_tool_start(tool_name=None, turn_id="", session_id="", **kwargs) -> None:
        key = (session_id or "", turn_id or "")
        with _lock:
            _tools.setdefault(key, []).append(tool_name or "?")
            _seen.setdefault(key, time.monotonic())
            for stale, first_seen in list(_seen.items()):  # a turn that never finishes leaves no tail behind
                if time.monotonic() - first_seen > STALE_SECONDS:
                    _tools.pop(stale, None)
                    _seen.pop(stale, None)

    def on_post_llm_call(session_id="", turn_id="", user_message=None, assistant_response=None, model="", platform="", **kwargs) -> None:
        try:
            if ctx.in_delegated_child():
                return  # turns of delegated children keep their own session and are not part of the day's story
            vault, folder = settings()
            if not vault:
                log.warning("lim-journal: vault_path is not set - turn not written")
                return
            with _lock:
                tools = list(dict.fromkeys(_tools.pop((session_id or "", turn_id or ""), [])))
                _seen.pop((session_id or "", turn_id or ""), None)
            now = datetime.now().astimezone()
            user = _strip_prologue(_WRAPPER.sub(r"\1", _text(user_message)))
            reply = _text(assistant_response).strip()
            note = Path(vault).expanduser() / folder / f"{now:%Y-%m-%d}.md"
            _append(note, _entry(now, session_id, _clean(ctx, user), _clean(ctx, reply), tools, platform), now)
        except Exception as exc:  # noqa: BLE001  the diary must never break a turn
            log.warning("lim-journal: turn not written: %s", exc)

    def on_session_end(session_id="", turn_id="", completed=True, failed=False, interrupted=False, **kwargs) -> None:
        if failed or interrupted:  # such a turn never reaches post_llm_call
            with _lock:
                _tools.pop((session_id or "", turn_id or ""), None)
                _seen.pop((session_id or "", turn_id or ""), None)

    for name, callback in (("on_tool_start", on_tool_start), ("post_llm_call", on_post_llm_call), ("on_session_end", on_session_end)):
        ctx.register_hook(name, callback)
