"""OpenAI-compatible LLM client with chat, vision, model switching & memory extraction."""

from __future__ import annotations

import ast
import base64
import json
import re
import urllib.request
from typing import Any

VALID_ACTIONS = ("happy", "pet", "boop", "chin", "curious", "think", "sleep", "wake")


def _extract_partial_fields(raw_text: str) -> dict[str, str] | None:
    """Recover action/text/bubble/reply from truncated or malformed JSON/dict output."""
    result: dict[str, str] = {}
    for key in ("action", "text", "bubble", "reply", "message", "content"):
        # Match complete quoted value first, then unclosed trailing value (truncated by max_tokens)
        m = re.search(
            rf"""["']{key}["']\s*:\s*(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)'|"([^"\n}}]+)|'([^'\n}}]+))""",
            raw_text,
            flags=re.DOTALL,
        )
        if m:
            val = next((g for g in m.groups() if g is not None), "").strip()
            if val:
                result[key] = val.replace('\\"', '"').replace("\\'", "'")
    return result or None


def _parse_structured_dict(raw_text: str) -> dict[str, Any] | None:
    """Parse a JSON object, Python dict literal, or truncated structured payload from LLM output."""
    cleaned = re.sub(r"^```(?:json|python)?\s*|\s*```$", "", raw_text, flags=re.MULTILINE).strip()
    match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
    if match:
        snippet = match.group(0)
        try:
            parsed = json.loads(snippet)
            if isinstance(parsed, dict):
                return parsed
        except (json.JSONDecodeError, TypeError, ValueError):
            pass
        try:
            parsed = ast.literal_eval(snippet)
            if isinstance(parsed, dict):
                return parsed
        except (SyntaxError, ValueError, TypeError):
            pass
    return _extract_partial_fields(cleaned)


def extract_plain_line(raw_text: str, max_len: int = 68) -> str:
    """Extract clean plain text from an LLM reply, unwrapping accidental or truncated JSON/dict payloads."""
    text = raw_text.strip()
    parsed = _parse_structured_dict(text)
    if parsed:
        for key in ("text", "bubble", "reply", "message", "content"):
            val = parsed.get(key)
            if isinstance(val, str) and val.strip():
                text = val.strip()
                break
        else:
            # Structured dict had no text-like field (e.g. only {"action": "happy"})
            return ""
    text = re.sub(r"^```(?:\w+)?\s*|\s*```$", "", text, flags=re.MULTILINE).strip()
    text = text.strip('"\'“”` ')
    # Never leak raw JSON/dict syntax into a pet bubble
    if text.startswith("{") or re.search(r"""["'](?:action|text|bubble|reply)["']\s*:""", text):
        return ""
    return text[:max_len]


class LLMClient:
    """Calls any OpenAI-compatible /chat/completions and /models endpoint."""

    def __init__(
        self,
        base_url: str = "https://api.openai.com/v1",
        api_key: str = "",
        model: str = "gpt-4o-mini",
        timeout: float = 30.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout

    def configure(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
    ) -> None:
        """Update endpoint, credentials, or active model at runtime."""
        if base_url is not None:
            self.base_url = base_url.rstrip("/")
        if api_key is not None:
            self.api_key = api_key
        if model is not None:
            self.model = model

    def list_models(self) -> list[str]:
        """Query available model IDs from the OpenAI-compatible /models endpoint."""
        headers = {"Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(f"{self.base_url}/models", headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=min(self.timeout, 10.0)) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        items = data.get("data", []) if isinstance(data, dict) else []
        return [str(m["id"]) for m in items if isinstance(m, dict) and m.get("id")]

    def _call_completions(
        self,
        messages: list[dict[str, Any]],
        temperature: float = 0.85,
        max_tokens: int = 240,
    ) -> str:
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return data["choices"][0]["message"]["content"].strip()

    def generate_reaction(
        self,
        system_prompt: str,
        user_prompt: str,
        screenshot_png: bytes | None = None,
    ) -> dict[str, str]:
        """Generate a short KuroCat action + bubble message in JSON."""
        user_content: Any = user_prompt
        if screenshot_png:
            b64 = base64.b64encode(screenshot_png).decode("ascii")
            user_content = [
                {"type": "text", "text": user_prompt},
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
            ]

        raw_text = self._call_completions(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            temperature=0.95,
            max_tokens=400,
        )
        return self._parse_reaction(raw_text)

    def chat(
        self,
        system_prompt: str,
        history: list[dict[str, str]],
        user_message: str,
        screenshot_png: bytes | None = None,
    ) -> dict[str, str]:
        """Multi-turn chat returning {action, bubble, reply} for both CLI/UI and KuroCat bubble."""
        user_content: Any = user_message
        if screenshot_png:
            b64 = base64.b64encode(screenshot_png).decode("ascii")
            user_content = [
                {"type": "text", "text": user_message},
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
            ]

        messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
        messages.extend(history)
        messages.append({"role": "user", "content": user_content})

        raw_text = self._call_completions(messages, temperature=0.8, max_tokens=400)
        return self._parse_chat(raw_text)

    def stream_chat(
        self,
        system_prompt: str,
        history: list[dict[str, str]],
        user_message: str,
        screenshot_png: bytes | None = None,
    ):
        """Stream chat tokens via SSE and yield ('delta', text) then ('done', parsed_dict)."""
        user_content: Any = user_message
        if screenshot_png:
            b64 = base64.b64encode(screenshot_png).decode("ascii")
            user_content = [
                {"type": "text", "text": user_message},
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
            ]

        messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
        messages.extend(history)
        messages.append({"role": "user", "content": user_content})

        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": 0.8,
            "max_tokens": 400,
            "stream": True,
        }
        headers = {"Content-Type": "application/json", "Accept": "text/event-stream"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        chunks: list[str] = []
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            for raw_line in resp:
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if not data_str or data_str == "[DONE]":
                    continue
                try:
                    evt = json.loads(data_str)
                    delta = evt["choices"][0].get("delta", {}).get("content")
                    if delta:
                        chunks.append(delta)
                        yield ("delta", delta)
                except (json.JSONDecodeError, KeyError, IndexError, TypeError):
                    continue

        yield ("done", self._parse_chat("".join(chunks).strip()))

    def extract_memory_fact(self, user_message: str, assistant_reply: str) -> str | None:
        """Ask the LLM if there is a durable personal fact worth remembering."""
        prompt = (
            "从下面对话中提取一条值得长期记住的关于主人的客观信息（如喜好、正在做的项目、习惯、目标）。\n"
            "如果没有值得记住的新信息，只回复 NONE。\n"
            f"主人：{user_message}\n桌宠：{assistant_reply}"
        )
        try:
            raw = self._call_completions([{"role": "user", "content": prompt}], temperature=0.2, max_tokens=80)
        except Exception:
            return None
        cleaned = raw.strip().strip("\"'")
        if not cleaned or cleaned.upper() == "NONE" or len(cleaned) < 4:
            return None
        return cleaned[:120]

    def generate_live_lines(self, persona: str, recent_avoid: list[str] | None = None) -> dict[str, list[str]]:
        """Batch-generate fresh cat lines per coding state for zero-latency hook rotation."""
        avoid_str = "、".join(recent_avoid[-10:]) if recent_avoid else "无"
        keys = ("editing", "running", "testing", "reading", "searching", "thinking", "waiting", "error", "done")
        prompt = (
            f"参考性格：{persona}\n"
            "请为桌面小猫生成一组编程陪伴气泡台词，严格只输出一个合法的 JSON 对象（双引号，不要 Markdown 代码块，台词内不要出现双引号）。\n"
            "键名必须是：editing, running, testing, reading, searching, thinking, waiting, error, done。\n"
            "每个键对应一个包含 4 条不同短句的数组（每条 <=24字，风格多变，不要老用'小鱼干/燕尾服/光标/反重力'这些重复梗）。\n"
            "其中 editing/running/reading 可适当包含 {target} 占位符表示文件名或命令。\n"
            f"请避开最近用过的句子：{avoid_str}"
        )
        raw = self._call_completions([{"role": "user", "content": prompt}], temperature=0.95, max_tokens=2000)
        parsed = _parse_structured_dict(raw) or {}

        # Recover individual key arrays even if the outer JSON was truncated
        result: dict[str, list[str]] = {}
        for k in keys:
            vals = parsed.get(k) if isinstance(parsed, dict) else None
            if not isinstance(vals, list):
                m = re.search(rf'["\']{k}["\']\s*:\s*\[(.*?)\]', raw, flags=re.DOTALL)
                if m:
                    vals = re.findall(r'"((?:[^"\\]|\\.)*)"|\'((?:[^\'\\]|\\.)*)\'', m.group(1))
                    vals = [a or b for a, b in vals]
            if isinstance(vals, list):
                clean_vals = [str(v).strip()[:60] for v in vals if str(v).strip()]
                if clean_vals:
                    result[k] = clean_vals
        if not result:
            raise ValueError("no valid json in generate_live_lines")
        return result

    @staticmethod
    def _parse_reaction(raw_text: str) -> dict[str, str]:
        parsed = _parse_structured_dict(raw_text)
        if parsed:
            action = str(parsed.get("action", "happy")).lower()
            if action not in VALID_ACTIONS:
                action = "happy"
            text = str(parsed.get("text", parsed.get("bubble", ""))).strip()
            if text:
                return {"action": action, "text": text[:72]}
        fallback = extract_plain_line(raw_text, max_len=72) or "喵~ 继续加油！"
        return {"action": "happy", "text": fallback}

    @staticmethod
    def _parse_chat(raw_text: str) -> dict[str, str]:
        parsed = _parse_structured_dict(raw_text)
        if parsed:
            action = str(parsed.get("action", "happy")).lower()
            if action not in VALID_ACTIONS:
                action = "happy"
            reply = str(parsed.get("reply", parsed.get("text", ""))).strip()
            bubble = str(parsed.get("bubble", reply)).strip()
            if reply:
                return {"action": action, "bubble": bubble[:72], "reply": reply}
        text = extract_plain_line(raw_text, max_len=400) or "喵呜？我在听呢~"
        return {"action": "curious", "bubble": text[:72], "reply": text}
