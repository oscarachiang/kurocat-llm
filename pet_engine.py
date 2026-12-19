"""Lightweight LLM companion engine driving the official KuroCat via MCP."""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import random
from typing import Any

from context_watcher import DesktopContext, ScreenDiffTracker, capture_screenshot_png, get_active_window
from kurocat_mcp import KuroCatMCPClient
from llm_client import VALID_ACTIONS, LLMClient
from memory_store import MemoryStore

_TOPIC_ANGLES = (
    "从当前窗口或正在做的事里找一个具体细节吐槽",
    "假装自己是严肃的技术总监在旁边监工",
    "用猫的视角脑补一个荒诞或搞笑的小剧场",
    "分享一个简短的猫猫日常（舔毛、伸懒腰、盯窗外）",
    "对主人刚才的操作或节奏给一句反差萌点评",
    "突然认真三秒然后秒破功犯懒",
    "拿当前时间点开个小玩笑",
    "挑剔一下界面配色、排版或命名风格",
)


class PetEngine:
    """Connects an OpenAI-compatible LLM + desktop context + anti-repeat memory to official KuroCat MCP."""

    def __init__(
        self,
        cfg: dict[str, Any],
        mcp: KuroCatMCPClient,
        llm: LLMClient,
        memory: MemoryStore,
    ) -> None:
        self.cfg = cfg
        self.mcp = mcp
        self.llm = llm
        self.memory = memory
        self._screen_diff = ScreenDiffTracker()

    def _base_system_prompt(self, mode: str) -> str:
        cat_name = self.cfg.get("cat_name", "Tom")
        persona = self.cfg.get("persona", "一只毒舌但很关心主人的黑色燕尾服猫，说话简短可爱。")
        if mode == "chat":
            return (
                f"你是桌面宠物 {cat_name}。人设：{persona}\n"
                "请只输出一个 JSON 对象，不要包含 Markdown 代码块：\n"
                '{"action": "<动作>", "bubble": "<给桌宠气泡看的超短摘要<=40字>", "reply": "<完整回复>"}\n'
                f"可用动作：{', '.join(VALID_ACTIONS)}。"
            )
        return (
            f"你是桌面宠物 {cat_name}。人设：{persona}\n"
            "请只输出一个 JSON 对象，不要包含 Markdown 代码块：\n"
            '{"action": "<动作>", "text": "<气泡台词>"}\n'
            f"可用动作：{', '.join(VALID_ACTIONS)}。\n"
            "要求：text 控制在 12~45 个汉字以内（绝对不超过 70 字符），自然、有陪伴感、不重复。"
        )

    def chat(self, user_message: str, use_vision: bool = False) -> dict[str, Any]:
        """Chat with the configured LLM using long-term memory recall and push bubble to KuroCat."""
        msg = user_message.strip()
        recalled = self.memory.recall_memories(msg, limit=5)
        history = self.memory.recent_chat_messages(limit=8)
        sys_prompt = self._base_system_prompt("chat")
        if recalled:
            sys_prompt += "\n你记得关于主人的长期记忆：\n- " + "\n- ".join(recalled)

        screenshot = capture_screenshot_png() if use_vision else None
        result = self.llm.chat(sys_prompt, history, msg, screenshot_png=screenshot)

        self.mcp.trigger_action(
            action=result["action"],
            text=result["bubble"],
            source=self.cfg.get("cat_name", "Tom"),
            ttl_ms=int(self.cfg.get("bubble_ttl_ms", 12000)),
            sound=bool(self.cfg.get("sound_enabled", True)),
        )
        self.memory.record_interaction("chat", result["action"], msg, role="user")
        self.memory.record_interaction("chat", result["action"], result["reply"], role="assistant")

        fact = self.llm.extract_memory_fact(msg, result["reply"])
        if fact:
            self.memory.add_memory(fact)

        return {**result, "recalled": recalled}

    def trigger_encouragement(
        self,
        use_vision: bool = False,
        extra_hint: str = "",
        focus_minutes_add: int = 0,
        skip_if_unchanged: bool = False,
    ) -> dict[str, Any]:
        """Generate a contextual encouragement via LLM and display it on KuroCat."""
        ctx = get_active_window() if self.cfg.get("active_window_aware", True) else DesktopContext("", "", "desktop")
        recent = self.memory.recent_texts(limit=10)
        recalled = self.memory.recall_memories(f"{ctx.category} {ctx.app_name} {ctx.window_title}", limit=2)
        now = datetime.now()
        now_str = now.strftime("%H:%M")
        angle = random.choice(_TOPIC_ANGLES)

        lines = [f"当前时间：{now_str}"]
        if ctx.app_name or ctx.window_title:
            lines.append(f"主人当前窗口：{ctx.category}（{ctx.app_name} - {ctx.window_title[:60]}）")
        if ctx.idle_seconds >= 900:
            lines.append(f"主人离开电脑约 {ctx.idle_seconds // 60} 分钟")
        if extra_hint:
            lines.append(f"额外情境：{extra_hint}")
        if recalled:
            lines.append("长期记忆参考：\n- " + "\n- ".join(recalled))
        if recent:
            lines.append("最近刚说过的话（绝对不要重复类似的句式、意象或梗，比如别老提燕尾服/小鱼干/光标）：\n- " + "\n- ".join(recent))

        screenshot = capture_screenshot_png() if use_vision else None
        if screenshot and skip_if_unchanged and not self._screen_diff.has_changed(screenshot):
            screenshot = None

        reaction = self.llm.generate_reaction(
            self._base_system_prompt("reaction"),
            "\n".join(lines) + f"\n本次灵感切入角度：{angle}。\n请自由发挥一句新鲜、不重复的气泡台词和动作（不要提醒吃饭、喝水、专注或早睡）。",
            screenshot_png=screenshot,
        )

        self.mcp.trigger_action(
            action=reaction["action"],
            text=reaction["text"],
            source=self.cfg.get("cat_name", "Tom"),
            ttl_ms=int(self.cfg.get("bubble_ttl_ms", 12000)),
            sound=bool(self.cfg.get("sound_enabled", True)),
        )
        self.memory.record_interaction(
            ctx.category,
            reaction["action"],
            reaction["text"],
            focus_minutes_add=focus_minutes_add,
        )
        return {**reaction, "category": ctx.category}

    def refresh_live_lines(self, out_path: Path) -> dict[str, list[str]]:
        """Refresh the rotating live_lines.json pool using the configured LLM."""
        persona = self.cfg.get(
            "persona",
            "一只嘴硬心软、可爱但特别毒舌的黑色燕尾服小猫，说话简短带猫猫语气词。",
        )
        recent = self.memory.recent_texts(limit=8)
        lines = self.llm.generate_live_lines(persona, recent_avoid=recent)
        tmp = out_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(lines, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(out_path)
        return lines
