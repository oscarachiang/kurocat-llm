"""Unit & integration tests for kurocat-brain (mocked HTTP, real SQLite)."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import antigravity_hook
import brain
from context_watcher import DesktopContext, ScreenDiffTracker, compress_screenshot
from kurocat_mcp import KuroCatMCPClient
from llm_client import LLMClient, extract_plain_line
from memory_store import MemoryStore
from pet_engine import PetEngine
from triggers import Event, TriggerEvent, TriggerManager


class FakeMCP(KuroCatMCPClient):
    def __init__(self) -> None:
        super().__init__("http://127.0.0.1:27420/mcp")
        self.calls: list[tuple[str, dict]] = []

    def call_tool(self, name: str, arguments: dict) -> dict:
        self.calls.append((name, arguments))
        return {"ok": True}


class FakeLLM(LLMClient):
    def __init__(self) -> None:
        super().__init__("https://api.openai.com/v1", "test-key", "gpt-4o-mini")

    def generate_reaction(self, system_prompt: str, user_prompt: str, screenshot_png: bytes | None = None) -> dict[str, str]:
        return {"action": "happy", "text": "主人写代码辛苦啦，本喵给你加油！"}

    def chat(self, system_prompt: str, history: list[dict[str, str]], user_message: str, screenshot_png: bytes | None = None) -> dict[str, str]:
        return {"action": "curious", "bubble": "收到喵~", "reply": f"我记住啦：{user_message}"}

    def extract_memory_fact(self, user_message: str, assistant_reply: str) -> str | None:
        if "喜欢" in user_message:
            return user_message
        return None


class TestKuroCatBrain(unittest.TestCase):
    def test_memory_recall_and_dedup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = MemoryStore(Path(tmp) / "test.db")
            self.assertTrue(store.add_memory("主人喜欢用 Python 和 Rust 写桌面工具", importance=4))
            self.assertFalse(store.add_memory("主人喜欢用 Python 和 Rust 写桌面工具!", importance=3))
            self.assertTrue(store.add_memory("主人每天下午三点容易犯困", importance=3))

            hits = store.recall_memories("正在用 Python 调试桌面程序", limit=2)
            self.assertTrue(hits)
            self.assertIn("Python", hits[0])

    def test_llm_parsers_and_plain_line_extractor(self) -> None:
        r = LLMClient._parse_reaction('```json\n{"action": "pet", "text": "摸摸头继续加油！"}\n```')
        self.assertEqual(r, {"action": "pet", "text": "摸摸头继续加油！"})

        # Single-quoted dict literal from an LLM should still parse cleanly
        r2 = LLMClient._parse_reaction("{'action': 'tail', 'text': '终端在滚，本猫就当看金鱼游过喵。'}")
        self.assertEqual(r2, {"action": "happy", "text": "终端在滚，本猫就当看金鱼游过喵。"})

        plain = extract_plain_line("{'action': 'tail', 'text': '终端在滚，本猫就当看金鱼游过喵。'}")
        self.assertEqual(plain, "终端在滚，本猫就当看金鱼游过喵。")

        # Truncated JSON without closing brace must still recover action & text cleanly
        trunc = LLMClient._parse_reaction('{"action": "curious", "text": "喵，这软件叫反重力？那本猫飘')
        self.assertEqual(trunc, {"action": "curious", "text": "喵，这软件叫反重力？那本猫飘"})

        trunc_plain = extract_plain_line('{"action": "happy", "text": "喵……')
        self.assertEqual(trunc_plain, "喵……")

        # Structured dict with only action and no text must not leak raw JSON
        only_action = extract_plain_line('{"action": "happy"}')
        self.assertEqual(only_action, "")

        c = LLMClient._parse_chat('{"action":"invalid","bubble":"短气泡","reply":"完整回复"}')
        self.assertEqual(c["action"], "happy")
        self.assertEqual(c["bubble"], "短气泡")
        self.assertEqual(c["reply"], "完整回复")

    def test_sse_parser(self) -> None:
        sse = 'event: message\ndata: {"jsonrpc":"2.0","id":1,"result":{"ok":true}}\n\n'
        parsed = KuroCatMCPClient._parse_sse_last_json(sse)
        self.assertEqual(parsed, {"jsonrpc": "2.0", "id": 1, "result": {"ok": True}})

    def test_screen_diff_and_compression(self) -> None:
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow not installed")
        img1 = Image.new("RGB", (1600, 900), color=(20, 30, 40))
        b1 = io.BytesIO()
        img1.save(b1, format="PNG")
        compressed = compress_screenshot(b1.getvalue(), max_width=800)
        with Image.open(io.BytesIO(compressed)) as out_img:
            self.assertEqual(out_img.width, 800)

        tracker = ScreenDiffTracker(threshold=5.0)
        self.assertTrue(tracker.has_changed(compressed))
        self.assertFalse(tracker.has_changed(compressed))

    def test_trigger_manager(self) -> None:
        now = [1000.0]
        tm = TriggerManager(heartbeat_s=60.0, min_interval_s=30.0, clock=lambda: now[0])
        ctx = DesktopContext("code", "main.py", "coding", 0)

        d1 = tm.evaluate([Event(TriggerEvent.FOREGROUND_CHANGED)], ctx)
        self.assertTrue(d1.wake)

        now[0] += 10.0
        d2 = tm.evaluate([Event(TriggerEvent.FOREGROUND_CHANGED)], ctx)
        self.assertFalse(d2.wake)
        self.assertEqual(d2.reason, "debounced")

        # After a full heartbeat_s of silence, periodic heartbeat wakes even if fp is unchanged
        now[0] += 60.0
        d3 = tm.evaluate([Event(TriggerEvent.HEARTBEAT)], ctx)
        self.assertTrue(d3.wake)
        self.assertEqual(d3.reason, "heartbeat:periodic")

    def test_engine_encouragement_and_chat(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = MemoryStore(Path(tmp) / "test.db")
            mcp = FakeMCP()
            llm = FakeLLM()
            cfg = {"cat_name": "Tom", "model": "gpt-4o-mini", "active_window_aware": False}
            engine = PetEngine(cfg, mcp, llm, store)

            res1 = engine.trigger_encouragement()
            self.assertEqual(res1["action"], "happy")
            self.assertEqual(mcp.calls[-1][0], "trigger_action")

            res2 = engine.chat("我喜欢喝冰美式")
            self.assertEqual(res2["bubble"], "收到喵~")
            self.assertTrue(store.recall_memories("冰美式"))

    def test_config_profiles_and_model_switching(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            cfg_path.write_text(
                json.dumps(
                    {
                        "api_base_url": "https://api.openai.com/v1",
                        "api_key": "k1",
                        "model": "gpt-4o-mini",
                        "profiles": {
                            "deepseek": {
                                "api_base_url": "https://api.deepseek.com/v1",
                                "api_key": "k2",
                                "model": "deepseek-chat",
                            }
                        },
                        "active_profile": "",
                    }
                ),
                encoding="utf-8",
            )
            cfg = brain.load_config(cfg_path, profile_override="deepseek")
            self.assertEqual(cfg["model"], "deepseek-chat")
            self.assertEqual(cfg["api_base_url"], "https://api.deepseek.com/v1")

            brain.update_saved_config(cfg_path, use_profile="deepseek")
            reloaded = brain.load_config(cfg_path)
            self.assertEqual(reloaded["active_profile"], "deepseek")
            self.assertEqual(reloaded["model"], "deepseek-chat")

            brain.update_saved_config(cfg_path, set_model="gpt-4o")
            reloaded2 = brain.load_config(cfg_path)
            self.assertEqual(reloaded2["model"], "gpt-4o")
            self.assertEqual(reloaded2["active_profile"], "")

    def test_antigravity_hook_events_do_not_crash(self) -> None:
        cfg = {"cat_name": "Tom", "kurocat_mcp_url": "http://127.0.0.1:27420/mcp"}
        with patch.object(antigravity_hook, "_post_kurocat"), patch.object(antigravity_hook, "_post_trigger_action"):
            for evt in (
                {"hook_event_name": "SessionStart", "cwd": "/tmp/demo"},
                {"hook_event_name": "PreInvocation", "cwd": "/tmp/demo"},
                {"hook_event_name": "PostToolUse", "tool_name": "edit_file", "tool_input": {"Path": "/tmp/demo/a.py"}},
                {"hook_event_name": "Stop", "cwd": "/tmp/demo"},
                {"hook_event_name": "SessionEnd", "cwd": "/tmp/demo"},
            ):
                res = antigravity_hook.handle_hook_event(evt, cfg=cfg)
                self.assertIsInstance(res, dict)


if __name__ == "__main__":
    unittest.main()
