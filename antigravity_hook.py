#!/usr/bin/env python3
"""IDE / Agent lifecycle hook bridge -> KuroCat with real tool context & LLM Stop summary."""

from __future__ import annotations

import json
import os
import random
import sys
import urllib.parse
import urllib.request
from pathlib import Path

from llm_client import LLMClient, extract_plain_line

BASE_DIR = Path(__file__).resolve().parent


def _load_cfg() -> dict:
    cfg_path = BASE_DIR / "config.json"
    cfg: dict = {}
    if cfg_path.exists():
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        except Exception:
            cfg = {}
    profiles = cfg.get("profiles") if isinstance(cfg.get("profiles"), dict) else {}
    active = str(cfg.get("active_profile") or "").strip()
    if active and isinstance(profiles.get(active), dict):
        prof = profiles[active]
        for k in ("api_base_url", "api_key", "model"):
            if prof.get(k):
                cfg[k] = prof[k]
    return cfg


def _short(text: str, limit: int = 24) -> str:
    clean = " ".join(text.strip().split())
    return clean if len(clean) <= limit else clean[: limit - 1] + "…"


def _extract_target(tool_input: dict) -> str:
    for key in ("Path", "file_path", "TargetFile", "path"):
        val = tool_input.get(key)
        if isinstance(val, str) and val.strip():
            return os.path.basename(val.strip())
    for key in ("CommandLine", "command", "cmd"):
        val = tool_input.get(key)
        if isinstance(val, str) and val.strip():
            parts = val.strip().split()
            return _short(os.path.basename(parts[0]) + " " + " ".join(parts[1:3]), 22)
    for key in ("query", "Query"):
        val = tool_input.get(key)
        if isinstance(val, str) and val.strip():
            return _short(val, 20)
    return ""


def _load_live_lines() -> dict[str, list[str]]:
    p = BASE_DIR / "live_lines.json"
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def _pick(pool: list[str], category: str = "", target: str = "") -> str:
    live = _load_live_lines().get(category) if category else None
    src_pool = live if isinstance(live, list) and live else pool
    hist_file = Path("/tmp/kurocat_agy_last.txt")
    last = hist_file.read_text(encoding="utf-8").strip() if hist_file.exists() else ""
    formatted = [x.replace("{target}", target or "代码") for x in src_pool]
    choices = [x for x in formatted if x != last] or formatted
    picked = random.choice(choices)
    try:
        hist_file.write_text(picked, encoding="utf-8")
    except Exception:
        pass
    return picked


def _describe_tool(tool_name: str, tool_input: dict) -> tuple[str, str, bool, str]:
    t = tool_name.lower()
    target = _extract_target(tool_input)
    if any(k in t for k in ("edit", "write", "replace", "create")):
        pool = [
            f"又在改 {target}？别越改越烂喵" if target else "又在改代码？这次别出Bug喵",
            f"改 {target} 中，希望这次能跑通喵" if target else "勉强帮你盯着敲代码喵~",
        ]
        return ("working", _pick(pool, "editing", target), True, f"编辑 {target or tool_name}")
    if any(k in t for k in ("run_command", "bash", "shell", "command")):
        cmd_raw = str(tool_input.get("CommandLine") or tool_input.get("command") or "")
        if any(w in cmd_raw.lower() for w in ("pytest", "unittest", "vitest", "jest", "cargo test", "npm test", "go test")):
            return ("working", _pick(["跑测试中，别又全红打脸喵", "祈祷测试全绿吧，菜鸡主人喵~"], "testing", target), True, f"测试 {target or '用例'}")
        pool = [
            f"跑 {target} 了，可别炸了喵" if target else "跑命令中，本喵先捂耳朵了喵",
            f"又跑 {target}？祝你好运喵~" if target else "在跑命令呢，千万别报错喵",
        ]
        return ("working", _pick(pool, "running", target), True, f"运行 {target or '命令'}")
    if any(k in t for k in ("read", "grep", "find", "list", "view")):
        pool = [
            f"翻 {target} 呢？早干嘛去了喵" if target else "翻代码找线索中，真费劲喵",
            f"盯 {target} 半天了，看懂没喵？" if target else "帮笨蛋主人查代码结构中喵…",
        ]
        return ("thinking", _pick(pool, "reading", target), False, f"查看 {target or tool_name}")
    if any(k in t for k in ("search_web", "browser", "web")):
        return ("working", _pick(["又不会了？本喵帮你搜搜喵", f"查 {target} 中，真拿你没办法喵"], "searching", target), True, f"搜索 {target or '网页'}")
    return ("working", _pick(["苦力猫上线干活中喵~", f"用 {target or tool_name} 凑合干活喵"], "running", target), True, target or tool_name)


def _record_session_action(sid: str, action_desc: str) -> list[str]:
    safe_id = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in sid)
    state_file = Path(f"/tmp/kurocat_agy_{safe_id}.json")
    items: list[str] = []
    if state_file.exists():
        try:
            items = json.loads(state_file.read_text(encoding="utf-8"))
        except Exception:
            items = []
    if action_desc and (not items or items[-1] != action_desc):
        items.append(action_desc)
    items = items[-6:]
    try:
        state_file.write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass
    return items


def _pop_session_actions(sid: str) -> list[str]:
    safe_id = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in sid)
    state_file = Path(f"/tmp/kurocat_agy_{safe_id}.json")
    items: list[str] = []
    if state_file.exists():
        try:
            items = json.loads(state_file.read_text(encoding="utf-8"))
            state_file.unlink(missing_ok=True)
        except Exception:
            pass
    return items


def _llm_line(cfg: dict, scene_desc: str, fallback: str, timeout_s: float = 2.0) -> str:
    base_url = str(cfg.get("api_base_url") or os.environ.get("KUROCAT_LLM_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
    api_key = str(cfg.get("api_key") or os.environ.get("KUROCAT_LLM_API_KEY") or "")
    model = str(cfg.get("model") or os.environ.get("KUROCAT_LLM_MODEL") or "gpt-4o-mini")
    if not api_key and "127.0.0.1" not in base_url and "localhost" not in base_url:
        return fallback
    persona = str(cfg.get("persona", "桌面小黑猫，说话简短灵动、带点小毒舌和猫猫语气词。"))
    client = LLMClient(base_url=base_url, api_key=api_key, model=model, timeout=timeout_s)
    try:
        raw = client._call_completions(
            [
                {
                    "role": "system",
                    "content": (
                        f"{persona}\n"
                        "请只输出1句纯文本气泡台词（<=28字）。严禁输出JSON、大括号、动作字段或引号，不要提醒吃饭喝水休息或专注。"
                    ),
                },
                {"role": "user", "content": scene_desc},
            ],
            temperature=0.9,
            max_tokens=60,
        )
        line = extract_plain_line(raw, max_len=68)
        if line:
            return line
    except Exception:
        pass
    return fallback


def _kurocat_base(cfg: dict) -> str:
    mcp_url = str(cfg.get("kurocat_mcp_url", "http://127.0.0.1:27420/mcp")).rstrip("/")
    parsed = urllib.parse.urlparse(mcp_url)
    return f"{parsed.scheme or 'http'}://{parsed.netloc or '127.0.0.1:27420'}"


def _post_kurocat(cfg: dict, payload: dict) -> None:
    req = urllib.request.Request(
        f"{_kurocat_base(cfg)}/hook",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=1.0):
            pass
    except Exception:
        pass


def _post_trigger_action(cfg: dict, text: str, action: str = "happy", ttl_ms: int = 6000) -> None:
    cat_name = str(cfg.get("cat_name", "Tom"))
    payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "trigger_action",
            "arguments": {"action": action, "text": text[:68], "source": cat_name, "ttlMs": ttl_ms, "sound": True},
        },
    }
    mcp_url = str(cfg.get("kurocat_mcp_url", "http://127.0.0.1:27420/mcp")).rstrip("/")
    req = urllib.request.Request(
        mcp_url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=1.0):
            pass
    except Exception:
        pass


def handle_hook_event(data: dict, cfg: dict | None = None, client_name: str | None = None) -> dict:
    """Process a single hook event payload and return the dispatched KuroCat action."""
    cfg = cfg if cfg is not None else _load_cfg()
    client = (
        client_name
        or str(data.get("client") or "").strip()
        or os.environ.get("KUROCAT_HOOK_CLIENT", "").strip()
        or "Antigravity"
    )
    event = str(
        data.get("hook_event_name")
        or data.get("hookEventName")
        or data.get("event")
        or data.get("type")
        or ""
    )
    tool = str(
        data.get("tool_name")
        or data.get("toolName")
        or data.get("tool")
        or ""
    )
    tool_input = (
        data.get("tool_input")
        or data.get("toolInput")
        or data.get("input")
        or data.get("args")
        or {}
    )
    if not isinstance(tool_input, dict):
        tool_input = {}
    cwd = str(data.get("cwd") or data.get("workspace") or "")
    cwd_name = os.path.basename(cwd.rstrip("/")) if cwd else ""
    sid = f"{client}·{cwd_name}" if cwd_name else client

    if event in ("SessionStart", "session_start"):
        fallback = _pick(["本喵勉强上线监工了喵~", "又来写Bug了？本喵盯着你呢喵"])
        text = _llm_line(cfg, f"{client} 刚上线开始新会话（项目：{cwd_name or '桌面'}）", fallback, 1.8)
        status, auto_type, sound, ttl = "thinking", False, False, 15000
    elif event in ("PreInvocation", "pre_invocation", "PreToolUse", "pre_tool_use") and not tool:
        fallback = _pick(["托腮想怎么收拾这烂摊子喵…", "动脑子中，别吵本喵喵…"], "thinking")
        text = _llm_line(cfg, f"{client} 正在思考下一步怎么做", fallback, 1.8)
        status, auto_type, sound, ttl = "thinking", False, False, 180000
    elif tool or event in ("PostToolUse", "post_tool_use", "PreToolUse", "pre_tool_use"):
        status, fallback, auto_type, desc = _describe_tool(tool or "tool", tool_input)
        _record_session_action(sid, desc)
        text = _llm_line(cfg, f"{client} 正在{desc}", fallback, 1.8)
        sound, ttl = False, 180000
    elif event in ("Stop", "stop"):
        actions = _pop_session_actions(sid)
        detail = "、".join(actions) if actions else "一轮对话处理"
        proj = f"项目 {cwd_name}，" if cwd_name else ""
        fallback = _pick(["居然真搞定了？勉强夸你一句喵~", "总算写完了，手没废吧喵？"], "done")
        text = _llm_line(cfg, f"{client}（{proj}刚完成了：{detail}）", fallback, 2.5)
        _post_kurocat(cfg, {"session": sid, "source": client, "status": "idle", "ttlMs": 500})
        _post_trigger_action(cfg, text, action="happy", ttl_ms=6000)
        return {"event": event, "status": "idle", "text": text}
    elif event in ("SessionEnd", "session_end"):
        _pop_session_actions(sid)
        _post_kurocat(cfg, {"session": sid, "source": client, "status": "idle", "ttlMs": 500})
        return {"event": event, "status": "idle", "text": ""}
    else:
        fallback = _pick(["托腮想怎么收拾这烂摊子喵…", "盯梢中，别想摸鱼喵…"], "thinking")
        text = _llm_line(cfg, f"{client} 正在处理任务", fallback, 1.8)
        status, auto_type, sound, ttl = "thinking", False, False, 180000

    source = f"{client} · {cwd_name}" if cwd_name else client
    payload = {
        "session": sid,
        "source": source,
        "status": status,
        "text": text[:68],
        "autoType": auto_type,
        "sound": sound,
        "ttlMs": ttl,
    }
    _post_kurocat(cfg, payload)
    return payload


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--client", type=str, default=None)
    args, _ = parser.parse_known_args()

    raw = sys.stdin.read().strip()
    try:
        data = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        data = {}
    handle_hook_event(data, client_name=args.client)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
