"""lim-journal: entry formatting, text cleaning, secret masking, appending to the day file and the
hook wiring (stdlib ``unittest`` only).

``load_plugin`` imports the plugin the way ``hermes_cli/plugins_loader._load_directory_module``
does: the plugin folder becomes a package whose ``__path__`` is that folder. ``Context`` is the
part of Hermes' ``PluginContext`` the plugin touches. Fake credentials are assembled at run time
from pieces, so this file holds no literal that a secret scanner would flag.
"""
import fcntl
import importlib.util
import re
import sys
import tempfile
import threading
import time
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

sys.dont_write_bytecode = True

PLUGIN_DIR = Path(__file__).resolve().parent.parent
MODULE = "hermes_plugins.lim_journal"
PREFIX, DASH, BODY = "sk", "-", "A1b2C3d4E5f6G7h8"  # joined at run time: 32 characters after the prefix


def fake_token():
    return PREFIX + DASH + BODY + BODY


def load_plugin():
    if "hermes_plugins" not in sys.modules:  # the namespace parent the loader installs first
        parent = types.ModuleType("hermes_plugins")
        parent.__path__ = []  # type: ignore[attr-defined]
        sys.modules["hermes_plugins"] = parent
    for name in [n for n in sys.modules if n == MODULE or n.startswith(MODULE + ".")]:
        del sys.modules[name]
    spec = importlib.util.spec_from_file_location(
        MODULE, PLUGIN_DIR / "__init__.py", submodule_search_locations=[str(PLUGIN_DIR)])
    module = importlib.util.module_from_spec(spec)
    module.__package__ = MODULE
    module.__path__ = [str(PLUGIN_DIR)]
    sys.modules[MODULE] = module
    spec.loader.exec_module(module)
    return module


class Context:
    """The three PluginContext methods the plugin calls; ``redact`` of None means no redactor."""

    def __init__(self, settings=None, child=False, redact=None):
        self.settings = settings or {}
        self.child = child
        self.redact = redact
        self.hooks = {}

    def get_config(self, key, default=None):
        return self.settings.get(key, default)

    def in_delegated_child(self, **kwargs):
        return self.child

    def redact_text(self, text, *, force=False):
        if self.redact is None:
            raise RuntimeError("no redactor in this build")
        return self.redact(text)

    def register_hook(self, name, callback, **kwargs):
        self.hooks[name] = callback


def broken_redactor(text):
    raise RuntimeError("redactor broken")


class JournalCase(unittest.TestCase):
    plugin = None

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        if JournalCase.plugin is None:
            JournalCase.plugin = load_plugin()
        self.plugin = JournalCase.plugin
        self.plugin._tools.clear()
        self.plugin._seen.clear()
        self.addCleanup(self.plugin._tools.clear)
        self.addCleanup(self.plugin._seen.clear)
        self.now = datetime(2026, 12, 16, 14, 5)  # a Wednesday
        self.session = "sess-abcdef123456"

    def block(self, minute, text):
        return self.plugin._entry(self.now.replace(minute=minute), self.session, text, "ok", ["terminal"], "cli")

    def day_file(self, vault, folder="journal"):
        return vault / folder / f"{datetime.now().astimezone():%Y-%m-%d}.md"


class EntryTests(JournalCase):
    def test_user_turn(self):
        line = self.plugin._entry(self.now, self.session, "What is the weather?", "Sunny today.", ["terminal", "read_file"], "cli")
        self.assertEqual(line, '- **14:05** `123456` — user: "What is the weather?"\n  assistant: Sunny today. · tools: terminal, read_file\n')

    def test_session_id_is_cut_to_six_characters(self):
        self.assertTrue(self.plugin._entry(self.now, "ab", "Hi", "", [], "cli").startswith('- **14:05** `ab` — user: "Hi"\n'))
        self.assertTrue(self.plugin._entry(self.now, "", "Hi", "Hello", [], "cli").startswith('- **14:05** — user: "Hi"\n'))

    def test_turn_without_user_text(self):
        line = self.plugin._entry(self.now, self.session, "", "Done.", ["terminal"], "gateway")
        self.assertEqual(line, '- **14:05** `123456` — turn without user text (gateway)\n  assistant: Done. · tools: terminal\n')
        self.assertEqual(self.plugin._entry(self.now, self.session, "", "", [], ""), '- **14:05** `123456` — turn without user text (?)\n')

    def test_no_reply_and_no_tools(self):
        self.assertEqual(self.plugin._entry(self.now, "s" * 8, "Hi", "", [], "cli"), '- **14:05** `ssssss` — user: "Hi"\n')
        self.assertEqual(self.plugin._entry(self.now, "s" * 8, "Hi", "Hello", [], "cli"), '- **14:05** `ssssss` — user: "Hi"\n  assistant: Hello · tools: —\n')

    def test_service_turns(self):
        entry = self.plugin._entry
        line = entry(self.now, self.session, "[ASYNC DELEGATION BATCH COMPLETE] 2 results", "Here are the results.", ["delegate_task"], "cli")
        self.assertEqual(line, '- **14:05** `123456` — subagent results arrived\n  assistant: Here are the results. · tools: delegate_task\n')
        line = entry(self.now, self.session, "[IMPORTANT] Background task finished", "Report ready.", [], "cli")
        self.assertEqual(line, '- **14:05** `123456` — background task results arrived\n  assistant: Report ready. · tools: —\n')
        for user, reply in (("[CONTEXT COMPACTION] summary", "Continue."), ("  Continue.", "[CONTEXT COMPACTION] summary")):
            line = entry(self.now, self.session, user, reply, ["terminal"], "cli")
            self.assertEqual(line, '- **14:05** `123456` — context compaction\n')
        self.assertIsNone(self.plugin._kind("ordinary question", "ordinary answer"))

    def test_long_texts_are_cut(self):
        line = self.plugin._entry(self.now, "s" * 8, "x" * 300, "y" * 500, [], "cli")
        user_part = line.split('user: "', 1)[1].split('"', 1)[0]
        reply_part = line.split("assistant: ", 1)[1].split(" · tools:", 1)[0]
        self.assertEqual((len(user_part), len(reply_part)), (self.plugin.MAX_USER, self.plugin.MAX_REPLY))
        self.assertTrue(user_part.endswith("…") and reply_part.endswith("…"))


class TextTests(JournalCase):
    def test_text_from_parts_and_surrogates(self):
        _text = self.plugin._text
        self.assertEqual(_text("plain"), "plain")
        self.assertEqual(_text([{"type": "text", "text": "a"}, {"type": "image"}, "b", {"text": "c"}]), "a\n\nc")
        self.assertEqual(_text(("x", "y")), "")  # only dict parts carry text
        self.assertEqual(_text(None), "")
        self.assertEqual(_text(42), "42")
        self.assertEqual(_text("bad \ud800 char"), "bad ? char")  # a lone UTF-16 surrogate becomes a question mark
        self.assertEqual(_text([{"text": "a\ud800b"}]), "a?b")

    def test_one_line_flattens_markdown(self):
        one = self.plugin._one_line
        self.assertEqual(one("## Heading\n**bold** and _italic_ `code`\n- item one\n- item two", 200),
                         "Heading bold and italic code item one item two")
        self.assertEqual(one("see [Docs](https://example.com/x) now", 200), "see Docs now")
        self.assertEqual(one("![pic](a.png) after", 200), "pic after")
        self.assertEqual(one("| a | b |\n|---|---|\nkeep", 200), "keep")
        self.assertEqual(one("line\n\n   line\ttwo  ", 200), "line line two")
        self.assertEqual(one("> quoted text", 200), "quoted text")

    def test_one_line_cut(self):
        one = self.plugin._one_line
        text = "word " * 60
        flat = " ".join(text.split())
        self.assertEqual(len(flat), 299)
        self.assertEqual(one(text, 50), flat[:49] + "…")
        self.assertTrue(one(text, 50).endswith("word…"))
        self.assertEqual(len(one(text, 50)), 50)
        self.assertEqual(one("short", 50), "short")
        self.assertEqual(one("abcdef", 6), "abcdef")  # at the limit: no cut

    def test_prologue_and_wrapper(self):
        strip, wrapper = self.plugin._strip_prologue, self.plugin._WRAPPER
        # the frame compaction puts in front of a still-running request (session_rules/turns.py)
        frame = ("[STILL IN PROGRESS — this is the active request, restated after the compaction boundary because it "
                 "was not finished yet. Continue it; do not start over.]\n")
        self.assertEqual(strip(frame + "Real request"), "Real request")
        self.assertEqual(strip("  " + frame + "\n\n  Real request  "), "Real request")
        self.assertEqual(strip("  plain request  "), "plain request")
        wrapped = "[OUT-OF-BAND USER MESSAGE — note]\nInner text\n[/OUT-OF-BAND USER MESSAGE]"
        self.assertEqual(wrapper.sub(r"\1", wrapped), "Inner text")
        self.assertEqual(wrapper.sub(r"\1", wrapped + "\ntrailing"), wrapped + "\ntrailing")  # not the whole message: kept as is
        self.assertEqual(wrapper.sub(r"\1", "no wrapper"), "no wrapper")

    def test_template(self):
        text = self.plugin._template(self.now)
        self.assertTrue(text.startswith("---\ndate: 2026-12-16\ntags:\n  - diary\n---\n\n# 2026-12-16, Wednesday\n\n"))
        self.assertTrue(text.endswith("## Day summary\n\n_(filled in at the end of the day)_\n\n## Tasks\n\n## Open\n\n## Turn log\n"))
        order = [text.index(h) for h in ("## Day summary", "## Tasks", "## Open", self.plugin.SECTION)]
        self.assertEqual(order, sorted(order))
        self.assertEqual(len(self.plugin.WEEKDAYS), 7)
        self.assertEqual(self.plugin.WEEKDAYS[self.now.weekday()], "Wednesday")

    def test_manifest_declares_the_wired_hooks(self):
        manifest = (PLUGIN_DIR / "plugin.yaml").read_text(encoding="utf-8")
        self.assertIn("name: lim-journal\n", manifest)
        self.assertIn("license: MIT\n", manifest)
        for hook in ("on_tool_start", "post_llm_call", "on_session_end"):
            self.assertIn(f"\n  - {hook}\n", manifest)


class CleanTests(JournalCase):
    def test_own_regex_when_the_host_has_no_redactor(self):
        text = f"call with {fake_token()} and Bearer {'q' * 24} and {123456789}:{'z' * 35}"
        masked = self.plugin._clean(Context(), text)
        self.assertEqual(masked, "call with [secret] and [secret] and [secret]")
        for piece in (fake_token(), "q" * 24, "z" * 35):
            self.assertNotIn(piece, masked)

    def test_own_regex_leaves_short_and_ordinary_text_alone(self):
        ctx = Context()
        for text in ("sk-short and task-123456789012345678", "Bearer token-in-prose", "an ordinary sentence, 12:30"):
            self.assertEqual(self.plugin._clean(ctx, text), text)

    def test_host_redactor_wins(self):
        ctx = Context(redact=lambda text: text.replace(fake_token(), "[redacted by host]"))
        self.assertEqual(self.plugin._clean(ctx, f"x {fake_token()} y"), "x [redacted by host] y")
        ctx = Context(redact=lambda text: "")  # an empty result falls back to the plugin's own regex
        self.assertEqual(self.plugin._clean(ctx, f"x {fake_token()} y"), "x [secret] y")
        ctx = Context(redact=broken_redactor)  # a raising redactor too
        self.assertEqual(self.plugin._clean(ctx, f"x {fake_token()} y"), "x [secret] y")


class AppendTests(JournalCase):
    def setUp(self):
        super().setUp()
        self.vault = self.tmp / "vault"
        self.note = self.vault / "journal" / "2026-12-16.md"
        self.plugin._append(self.note, self.block(5, "first"), self.now)

    def read(self):
        return self.note.read_text(encoding="utf-8")

    def test_new_file_from_the_template(self):
        text = self.read()
        self.assertTrue(text.startswith(self.plugin._template(self.now).rstrip("\n") + "\n"))
        self.assertTrue(text.endswith('- **14:05** `123456` — user: "first"\n  assistant: ok · tools: terminal\n'))
        self.assertEqual(sorted(p.name for p in self.note.parent.iterdir()), ["2026-12-16.md", "2026-12-16.md.lock"])  # no tmp file left behind

    def test_turns_grow_at_the_end_of_the_section(self):
        self.plugin._append(self.note, self.block(7, "second"), self.now)
        self.plugin._append(self.note, self.block(9, "third"), self.now)
        text = self.read()
        positions = [text.index(f'user: "{t}"') for t in ("first", "second", "third")]
        self.assertEqual(positions, sorted(positions))
        self.assertEqual(text.count("- **"), 3)
        self.assertIn("## Open\n\n## Turn log\n- **14:05**", text)

    def test_following_sections_stay_after_the_chronology(self):
        self.note.write_text('# Day\n\n## Turn log\n- **10:00** `abc` — user: "early"\n\n## Notes\n\nhandwritten\n', encoding="utf-8")
        self.plugin._append(self.note, self.block(11, "later"), self.now)
        self.assertTrue(self.read().endswith('user: "later"\n  assistant: ok · tools: terminal\n\n## Notes\n\nhandwritten\n'))

    def test_section_is_added_to_a_file_without_it(self):
        self.note.write_text("# Day\n\n## Notes\n\nhandwritten\n", encoding="utf-8")
        self.plugin._append(self.note, self.block(12, "added"), self.now)
        text = self.read()
        self.assertTrue(text.startswith("# Day\n\n## Notes\n\nhandwritten\n\n## Turn log\n- **14:12** `123456` — user: \"added\"\n"))
        self.assertTrue(text.endswith("tools: terminal\n"))

    def test_identical_block_is_written_once(self):
        before = self.read()
        self.plugin._append(self.note, self.block(5, "first"), self.now)
        self.assertEqual(self.read(), before)

    def test_empty_block_changes_nothing(self):
        before = self.read()
        for empty in ("", "   \n\n"):
            self.plugin._append(self.note, empty, self.now)
        self.assertEqual(self.read(), before)
        fresh = self.vault / "fresh" / "2026-12-16.md"
        self.plugin._append(fresh, "", self.now)
        self.assertFalse(fresh.exists())  # an empty block does not create a day file

    def test_parallel_appends_keep_every_entry(self):
        blocks = [self.block(13, f"turn {i}") for i in range(12)]
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(lambda b: self.plugin._append(self.note, b, self.now), blocks))
        text = self.read()
        self.assertEqual(text.count("- **"), 13)
        for i in range(12):
            self.assertIn(f'user: "turn {i}"', text)
        self.assertEqual(sorted(p.name for p in self.note.parent.iterdir()), ["2026-12-16.md", "2026-12-16.md.lock"])


class HookTests(JournalCase):
    def wire(self, settings=None, **ctx_kwargs):
        ctx = Context(settings, **ctx_kwargs)
        self.plugin.register(ctx)
        self.assertEqual(sorted(ctx.hooks), ["on_session_end", "on_tool_start", "post_llm_call"])
        return ctx

    def test_turn_is_written_with_tools_and_masking(self):
        vault = self.tmp / "vault"
        hooks = self.wire({"vault_path": str(vault)}).hooks
        for turn, tool in (("t1", "terminal"), ("t1", "read_file"), ("t1", "terminal"), ("other", "web_search")):
            hooks["on_tool_start"](tool_name=tool, turn_id=turn, session_id=self.session, args={})
        hooks["post_llm_call"](session_id=self.session, turn_id="t1", user_message=f"Use {fake_token()} please",
                               assistant_response="**Done** for now", model="m", platform="cli")
        text = self.day_file(vault).read_text(encoding="utf-8")
        self.assertRegex(text, r"- \*\*\d\d:\d\d\*\* `123456` — user: \"Use \[secret\] please\"\n  assistant: Done for now · tools: terminal, read_file\n")
        self.assertNotIn(fake_token(), text)
        self.assertEqual(self.plugin._tools, {(self.session, "other"): ["web_search"]})  # the other turn is still running
        self.assertEqual(sorted(self.plugin._seen), [(self.session, "other")])

    def test_folder_setting(self):
        vault = self.tmp / "vault"
        ctx = self.wire({"vault_path": str(vault), "folder": "/notes/days/"})
        ctx.hooks["post_llm_call"](session_id="s" * 8, turn_id="t", user_message="Hi", assistant_response="Hello", platform="cli")
        self.assertTrue((vault / "notes" / "days" / f"{datetime.now():%Y-%m-%d}.md").exists())

    def test_no_vault_no_file(self):
        ctx = self.wire({})
        with self.assertLogs(MODULE, level="WARNING") as logs:
            ctx.hooks["post_llm_call"](session_id="s", turn_id="t", user_message="Hi", assistant_response="Hello", platform="cli")
        self.assertEqual(len(logs.output), 1)
        self.assertIn("vault_path is not set", logs.output[0])
        self.assertEqual(list(self.tmp.iterdir()), [])

    def test_delegated_child_turn_is_skipped(self):
        ctx = self.wire({"vault_path": str(self.tmp / "vault")}, child=True)
        ctx.hooks["on_tool_start"](tool_name="terminal", turn_id="t", session_id="s")
        ctx.hooks["post_llm_call"](session_id="s", turn_id="t", user_message="Hi", assistant_response="Hello", platform="cli")
        self.assertFalse((self.tmp / "vault").exists())

    def test_write_failure_never_raises(self):
        vault = self.tmp / "not-a-directory"
        vault.write_text("", encoding="utf-8")  # mkdir over a file fails
        ctx = self.wire({"vault_path": str(vault)})
        with self.assertLogs(MODULE, level="WARNING") as logs:
            ctx.hooks["post_llm_call"](session_id="s", turn_id="t", user_message="Hi", assistant_response="Hello", platform="cli")
        self.assertEqual(len(logs.output), 1)
        self.assertIn("turn not written", logs.output[0])
        self.assertEqual(vault.read_text(encoding="utf-8"), "")
        self.assertNotIn(("s", "t"), self.plugin._tools)

        class Unreadable(Context):
            def get_config(self, key, default=None):
                raise RuntimeError("config unreadable")

        ctx = Unreadable({"vault_path": str(self.tmp / "vault2")})
        self.plugin.register(ctx)
        with self.assertLogs(MODULE, level="WARNING"):
            ctx.hooks["post_llm_call"](session_id="s", turn_id="t", user_message="Hi", assistant_response="Hello", platform="cli")
        self.assertFalse((self.tmp / "vault2").exists())

    def test_empty_and_multimodal_inputs(self):
        vault = self.tmp / "vault"
        hooks = self.wire({"vault_path": str(vault)}).hooks
        hooks["post_llm_call"](session_id="sess-1", turn_id="t1", user_message=None, assistant_response=None, platform="cli")
        hooks["post_llm_call"](session_id="sess-2", turn_id="t2", user_message=[{"type": "text", "text": "**Part** one"}, {"type": "image"}],
                               assistant_response=[{"type": "text", "text": "multimodal reply"}], platform="gateway", extra="ignored")
        text = self.day_file(vault).read_text(encoding="utf-8")
        self.assertEqual(text.count("- **"), 2)
        self.assertIn("`sess-1` — turn without user text (cli)\n- **", text)  # no assistant line for an empty reply
        self.assertIn("`sess-2` — user: \"Part one\"\n  assistant: multimodal reply · tools: —\n", text)

    def test_service_markers_in_the_hook_flow(self):
        vault = self.tmp / "vault"
        hooks = self.wire({"vault_path": str(vault)}).hooks
        frame = ("[STILL IN PROGRESS — this is the active request, restated after the compaction boundary because it "
                 "was not finished yet. Continue it; do not start over.]")
        hooks["post_llm_call"](session_id="s" * 8, turn_id="t", user_message=frame + "\n\ncontinue please",
                               assistant_response="ok", platform="cli")
        hooks["post_llm_call"](session_id="s" * 8, turn_id="w", user_message="[OUT-OF-BAND USER MESSAGE — note]\nthe real request\n[/OUT-OF-BAND USER MESSAGE]",
                               assistant_response="ok", platform="cli")
        hooks["post_llm_call"](session_id="s" * 8, turn_id="x", user_message="[IMPORTANT] Background task finished",
                               assistant_response="Report ready.", platform="cli")
        text = self.day_file(vault).read_text(encoding="utf-8")
        self.assertIn('user: "continue please"', text)
        self.assertIn('user: "the real request"', text)
        self.assertIn("— background task results arrived\n  assistant: Report ready. · tools: —\n", text)
        self.assertNotIn("OUT-OF-BAND", text)
        self.assertNotIn("STILL IN PROGRESS", text)

    def test_failed_or_interrupted_turn_drops_its_tools(self):
        ctx = self.wire({"vault_path": str(self.tmp / "vault")})
        key = ("s", "t")
        for flags in ({"failed": True}, {"interrupted": True}, {"failed": True, "interrupted": True}):
            ctx.hooks["on_tool_start"](tool_name="terminal", turn_id="t", session_id="s")
            self.assertIn(key, self.plugin._tools)
            ctx.hooks["on_session_end"](session_id="s", turn_id="t", completed=False, **flags)
            self.assertNotIn(key, self.plugin._tools)
            self.assertNotIn(key, self.plugin._seen)
        self.assertFalse((self.tmp / "vault").exists())
        ctx.hooks["on_tool_start"](tool_name="terminal", turn_id="t", session_id="s")
        ctx.hooks["on_session_end"](session_id="s", turn_id="t", completed=True)  # a completed turn leaves the state alone
        self.assertIn(key, self.plugin._tools)

    def test_unnamed_tool_and_stale_turn(self):
        vault = self.tmp / "vault"
        ctx = self.wire({"vault_path": str(vault)})
        ctx.hooks["on_tool_start"](turn_id="t", session_id="s")  # no tool name
        stale = ("old", "turn")
        self.plugin._tools[stale] = ["x"]
        self.plugin._seen[stale] = time.monotonic() - self.plugin.STALE_SECONDS - 1
        ctx.hooks["on_tool_start"](tool_name="terminal", turn_id="t2", session_id="s")
        self.assertNotIn(stale, self.plugin._tools)
        self.assertNotIn(stale, self.plugin._seen)
        ctx.hooks["post_llm_call"](session_id="s", turn_id="t", user_message="Hi", assistant_response="ok", platform="cli")
        self.assertIn("tools: ?", self.day_file(vault).read_text(encoding="utf-8"))

    def test_hook_ignores_unknown_keyword_arguments(self):
        vault = self.tmp / "vault"
        hooks = self.wire({"vault_path": str(vault)}).hooks
        hooks["on_tool_start"](tool_name="terminal", turn_id="t", session_id="s", args={"command": "ls"}, tool_call_id="c1", task_id="t_0a1b2c3d")
        hooks["post_llm_call"](session_id="s", turn_id="t", user_message="Hi", assistant_response="ok", model="m", platform="cli",
                               conversation_history=[], side_question_token=None, review_signals={})
        hooks["on_session_end"](session_id="s", turn_id="t", completed=True, model="m", platform="cli")
        self.assertIn('user: "Hi"', self.day_file(vault).read_text(encoding="utf-8"))

    def test_writer_waits_for_a_held_lock(self):
        """Another holder of the day file's lock delays the write; nothing interleaves and nothing is lost."""
        note = self.tmp / "vault" / "journal" / "2026-12-16.md"
        lock_path = note.with_name(note.name + ".lock")
        note.parent.mkdir(parents=True)  # the plugin does this itself; the external holder has to
        held, release, state = threading.Event(), threading.Event(), []

        def holder():
            with open(lock_path, "w") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX)
                held.set()
                release.wait(5)

        def writer():
            self.plugin._append(note, self.block(1, "one"), self.now)
            state.append("written")

        threading.Thread(target=holder, daemon=True).start()
        self.assertTrue(held.wait(5))
        thread = threading.Thread(target=writer, daemon=True)
        thread.start()
        thread.join(0.3)
        self.assertEqual(state, [])  # still waiting for the lock
        release.set()
        thread.join(5)
        self.assertEqual(state, ["written"])
        self.assertIn('user: "one"', note.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
