"""KuroCat local MCP Streamable HTTP client (zero external dependencies)."""

from __future__ import annotations

import json
import socket
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


class KuroCatMCPClient:
    """Stateless-capable MCP Streamable HTTP client for KuroCat (default port 27420)."""

    def __init__(self, mcp_url: str = "http://127.0.0.1:27420/mcp", timeout: float = 10.0) -> None:
        self.mcp_url = mcp_url.rstrip("/")
        self.timeout = timeout
        self._session_id: str | None = None
        self._req_id = 0

    def is_reachable(self) -> bool:
        """Fast TCP check to avoid wasting LLM calls when KuroCat is not running."""
        parsed = urllib.parse.urlparse(self.mcp_url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 27420
        try:
            with socket.create_connection((host, port), timeout=0.3):
                return True
        except OSError:
            return False

    def _next_id(self) -> int:
        self._req_id += 1
        return self._req_id

    def _post_rpc(self, payload: dict[str, Any], include_session: bool = True) -> dict[str, Any] | None:
        body = json.dumps(payload).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if include_session and self._session_id:
            headers["Mcp-Session-Id"] = self._session_id

        req = urllib.request.Request(self.mcp_url, data=body, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            session_id = resp.headers.get("Mcp-Session-Id") or resp.headers.get("mcp-session-id")
            if session_id:
                self._session_id = session_id

            raw = resp.read().decode("utf-8", errors="replace").strip()
            if not raw:
                return None

            content_type = resp.headers.get("Content-Type", "")
            if "text/event-stream" in content_type or raw.startswith("data:") or raw.startswith("event:"):
                return self._parse_sse_last_json(raw)
            return json.loads(raw)

    @staticmethod
    def _parse_sse_last_json(raw: str) -> dict[str, Any] | None:
        last_data: dict[str, Any] | None = None
        for line in raw.splitlines():
            if line.startswith("data:"):
                data_str = line[5:].strip()
                if not data_str or data_str == "[DONE]":
                    continue
                try:
                    last_data = json.loads(data_str)
                except json.JSONDecodeError:
                    continue
        return last_data

    def initialize(self) -> None:
        """Perform MCP initialize handshake when a server requires stateful sessions."""
        self._session_id = None
        self._post_rpc(
            {
                "jsonrpc": "2.0",
                "id": self._next_id(),
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "kurocat-brain", "version": "0.3.0"},
                },
            },
            include_session=False,
        )
        try:
            self._post_rpc({"jsonrpc": "2.0", "method": "notifications/initialized"})
        except urllib.error.HTTPError:
            pass

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any] | None:
        """Call an MCP tool (stateless direct POST first, with initialize fallback)."""
        payload = {
            "jsonrpc": "2.0",
            "id": self._next_id(),
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
        try:
            return self._post_rpc(payload)
        except urllib.error.HTTPError as exc:
            if exc.code in (400, 404):
                self.initialize()
                return self._post_rpc(payload)
            raise

    def get_settings(self) -> dict[str, Any]:
        """Fetch current KuroCat settings."""
        res = self.call_tool("get_settings", {}) or {}
        content = res.get("result", {}).get("content", [])
        if content and isinstance(content[0], dict) and "text" in content[0]:
            try:
                return json.loads(content[0]["text"])
            except json.JSONDecodeError:
                pass
        return res

    def update_settings(self, **kwargs: Any) -> dict[str, Any] | None:
        """Update KuroCat live settings (e.g., collarColor, companionNightLamp)."""
        return self.call_tool("update_settings", kwargs)

    def trigger_action(
        self,
        action: str = "happy",
        text: str | None = None,
        source: str = "Tom",
        ttl_ms: int = 12000,
        sound: bool = True,
    ) -> dict[str, Any] | None:
        """Play a live expression/animation and optional speech bubble."""
        args: dict[str, Any] = {
            "action": action,
            "source": source,
            "ttlMs": max(1000, min(60000, ttl_ms)),
            "sound": sound,
        }
        if text:
            args["text"] = text[:72]
        return self.call_tool("trigger_action", args)

    def set_agent_status(
        self,
        status: str,
        text: str | None = None,
        source: str = "kurocat-brain",
        session: str = "brain",
        ttl_ms: int = 15000,
        sound: bool | None = None,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        cost: float | None = None,
    ) -> dict[str, Any] | None:
        """Drive KuroCat's AI coding companion status bubble and pose."""
        args: dict[str, Any] = {
            "status": status,
            "source": source,
            "session": session,
            "ttlMs": max(1000, min(300000, ttl_ms)),
        }
        if text:
            args["text"] = text[:72]
        if sound is not None:
            args["sound"] = sound
        if input_tokens is not None:
            args["inputTokens"] = input_tokens
        if output_tokens is not None:
            args["outputTokens"] = output_tokens
        if cost is not None:
            args["cost"] = cost
        return self.call_tool("set_agent_status", args)

    def learn_piano_song(self, score_json: dict[str, Any], play_now: bool = True) -> dict[str, Any] | None:
        """Teach KuroCat an original kurocat-piano-v2 piece and optionally play it live."""
        return self.call_tool(
            "learn_piano_song",
            {
                "title": score_json.get("title", "猫猫休息曲"),
                "composer": score_json.get("composer", "KuroCat Brain"),
                "scoreJson": score_json,
                "playNow": play_now,
            },
        )
