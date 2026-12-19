#!/usr/bin/env python3
"""IDE / Agent lifecycle hook bridge -> KuroCat with real tool context, steps, tokens & approval tracking."""

from __future__ import annotations

import json
import os
import random
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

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
    clean = " ".join(str(text).strip().split())
    return clean if len(clean) <= limit else clean[: limit - 1] + "…"


def _safe_id(raw: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in raw) or "default"


def _parse_arg_val(val: Any) -> Any:
    """Decode JSON-stringified argument values emitted in Antigravity transcripts."""
    if isinstance(val, str):
        s = val.strip()
        if (s.startswith('"') and s.endswith('"')) or (s.startswith("{") and s.endswith("}")) or (
            s.startswith("[") and s.endswith("]")
        ):
            try:
                return json.loads(s)
            except json.JSONDecodeError:
                return val
    return val


def _extract_tool_call(data: dict) -> tuple[str, dict]:
    """Extract (tool_name, tool_args) from Antigravity toolCall or legacy hook schemas."""
    tc = data.get("toolCall")
    if isinstance(tc, dict):
        name = str(tc.get("name") or "")
        args = tc.get("args")
        if isinstance(args, str):
            args = _parse_arg_val(args)
        if not isinstance(args, dict):
            args = {}
        return name, args

    name = str(data.get("tool_name") or data.get("toolName") or data.get("tool") or "")
    args = data.get("tool_input") or data.get("toolInput") or data.get("input") or data.get("args") or {}
    if isinstance(args, str):
        args = _parse_arg_val(args)
    if not isinstance(args, dict):
        args = {}
    return name, args


def _extract_target(tool_input: dict) -> str:
    for key in ("Path", "file_path", "filePath", "TargetFile", "path"):
        val = _parse_arg_val(tool_input.get(key))
        if isinstance(val, str) and val.strip():
            return os.path.basename(val.strip())
    for key in ("CommandLine", "command", "cmd"):
        val = _parse_arg_val(tool_input.get(key))
        if isinstance(val, str) and val.strip():
            parts = val.strip().split()
            return _short(os.path.basename(parts[0]) + " " + " ".join(parts[1:3]), 24)
    for key in ("query", "Query", "focus", "Role", "TypeName"):
        val = _parse_arg_val(tool_input.get(key))
        if isinstance(val, str) and val.strip():
            return _short(val, 22)
    return ""


def _read_transcript_state(transcript_path: str, conv_id: str) -> dict[str, Any]:
    """Incrementally tail Antigravity transcript.jsonl for steps, focus, and token counts."""
    empty: dict[str, Any] = {
        "path": transcript_path,
        "offset": 0,
        "focus": "",
        "steps": [],
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_tokens": 0,
    }
    if not transcript_path or not os.path.exists(transcript_path):
        return empty

    cache_file = Path(f"/tmp/kurocat_agy_tx_{_safe_id(conv_id or transcript_path)}.json")
    state = dict(empty)
    if cache_file.exists():
        try:
            loaded = json.loads(cache_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and loaded.get("path") == transcript_path:
                state.update(loaded)
        except Exception:
            pass

    try:
        size = os.path.getsize(transcript_path)
        offset = int(state.get("offset") or 0)
        if size < offset:
            offset = 0
            state["input_tokens"] = 0
            state["output_tokens"] = 0
            state["cache_read_tokens"] = 0
        if size > offset:
            with open(transcript_path, "r", encoding="utf-8", errors="replace") as f:
                f.seek(offset)
                chunk = f.read()
                state["offset"] = f.tell()
            for line in chunk.splitlines():
                if not line.strip():
                    continue
                try:
                    evt = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if evt.get("type") == "PLANNER_RESPONSE":
                    state["input_tokens"] = int(state.get("input_tokens") or 0) + int(evt.get("input_tokens") or 0)
                    state["output_tokens"] = int(state.get("output_tokens") or 0) + int(evt.get("output_tokens") or 0)
                    state["cache_read_tokens"] = int(state.get("cache_read_tokens") or 0) + int(
                        evt.get("cache_read_tokens") or 0
                    )
                    for tc in evt.get("tool_calls") or []:
                        if not isinstance(tc, dict):
                            continue
                        tname = str(tc.get("name") or "")
                        targs = tc.get("args") or {}
                        if not isinstance(targs, dict):
                            continue
                        if tname == "update_focus":
                            focus_val = _parse_arg_val(targs.get("focus"))
                            if isinstance(focus_val, str) and focus_val.strip():
                                state["focus"] = focus_val.strip()
                        elif tname == "update_steps":
                            steps_val = _parse_arg_val(targs.get("steps"))
                            if isinstance(steps_val, list):
                                state["steps"] = steps_val
            try:
                cache_file.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
            except Exception:
                pass
    except OSError:
        pass
    return state


def _format_step_prefix(tx_state: dict[str, Any]) -> tuple[str, str]:
    """Return (short_badge, current_step_title), e.g. ('[2/5]', '修复登录接口')."""
    steps = tx_state.get("steps") or []
    if not isinstance(steps, list) or not steps:
        return "", ""
    total = len(steps)
    done_cnt = sum(1 for s in steps if isinstance(s, dict) and s.get("status") == "done")
    in_prog = [
        str(s.get("title") or "").strip()
        for s in steps
        if isinstance(s, dict) and s.get("status") == "in_progress" and s.get("title")
    ]
    if in_prog:
        idx = min(done_cnt + 1, total)
        return f"[{idx}/{total}]", in_prog[0]
    if done_cnt == total:
        return f"[{total}/{total}]", "全部完成"
    return f"[{done_cnt}/{total}]", ""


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


def _describe_tool(tool_name: str, tool_input: dict) -> tuple[str, str, bool, str, bool, bool]:
    """Return (status, bubble_text, auto_type, short_desc, sound, is_approval_candidate)."""
    t = tool_name.lower()
    target = _extract_target(tool_input)

    if any(k in t for k in ("ask_question", "question", "confirm", "request_user")):
        q_text = ""
        qs = _parse_arg_val(tool_input.get("questions"))
        if isinstance(qs, list) and qs and isinstance(qs[0], dict):
            q_text = str(qs[0].get("question") or "").strip()
        if not q_text:
            q_text = str(_parse_arg_val(tool_input.get("question")) or "").strip()
        msg = f"等你确认: {_short(q_text, 28)}" if q_text else "喵呜？等你点头确认呢~"
        return ("waiting", msg, False, msg, True, False)

    if t == "update_steps":
        steps = _parse_arg_val(tool_input.get("steps"))
        if isinstance(steps, list) and steps:
            done_cnt = sum(1 for s in steps if isinstance(s, dict) and s.get("status") == "done")
            in_prog = [str(s.get("title") or "") for s in steps if isinstance(s, dict) and s.get("status") == "in_progress"]
            title = in_prog[0] if in_prog else "更新进度"
            idx = min(done_cnt + 1, len(steps)) if in_prog else done_cnt
            desc = f"[{idx}/{len(steps)}] {_short(title, 26)}"
            return ("thinking", desc, False, desc, False, False)

    if t == "update_focus":
        focus = str(_parse_arg_val(tool_input.get("focus")) or "").strip()
        desc = _short(focus, 32) if focus else "切换当前阶段目标"
        return ("thinking", desc, False, desc, False, False)

    if any(k in t for k in ("edit", "write", "replace", "create")):
        verb = "新建" if "write" in t or "create" in t else "编辑"
        desc = f"{verb} {target}" if target else f"{verb}代码"
        return ("working", desc, True, desc, False, True)

    if any(k in t for k in ("run_command", "bash", "shell", "command")):
        cmd_raw = str(_parse_arg_val(tool_input.get("CommandLine") or tool_input.get("command")) or "")
        summary = str(_parse_arg_val(tool_input.get("toolSummary")) or "").strip()
        if any(w in cmd_raw.lower() for w in ("pytest", "unittest", "vitest", "jest", "cargo test", "npm test", "go test")):
            desc = f"测试: {_short(summary or target, 24)}" if (summary or target) else "运行测试"
            return ("working", desc, True, desc, False, True)
        if summary and target:
            desc = f"{_short(summary, 16)}: {target}"
        elif summary:
            desc = _short(summary, 28)
        else:
            desc = f"运行 {target or '命令'}"
        return ("working", desc, True, desc, False, True)

    if any(k in t for k in ("read", "grep", "find", "list", "view")):
        line_hint = ""
        s_line = tool_input.get("StartLine")
        e_line = tool_input.get("EndLine")
        if s_line is not None and e_line is not None:
            line_hint = f" L{s_line}-{e_line}"
        desc = f"查看 {target}{line_hint}" if target else "检索代码"
        return ("thinking", desc, False, desc, False, False)

    if "subagent" in t or "swarm" in t:
        role = str(_parse_arg_val(tool_input.get("Role") or tool_input.get("TypeName")) or "").strip()
        desc = f"派发子代理: {_short(role, 20)}" if role else "协调子代理中"
        return ("working", desc, False, desc, False, False)

    if any(k in t for k in ("search_web", "browser", "web")):
        desc = f"搜索 {target}" if target else "检索网页信息"
        return ("working", desc, True, desc, False, False)

    if t.startswith("mcp_"):
        short_tool = tool_name.split("_")[-1]
        desc = f"MCP: {_short(short_tool, 24)}"
        return ("working", desc, True, desc, False, True)

    desc = target or tool_name or "处理工具"
    return ("working", _short(desc, 32), True, desc, False, False)


def _compose_text(step_badge: str, step_title: str, focus: str, body: str) -> str:
    """Combine step badge + body cleanly within KuroCat's 68-char bubble limit."""
    parts: list[str] = []
    if step_badge:
        parts.append(step_badge)
    if body:
        parts.append(body)
    elif step_title:
        parts.append(step_title)
    elif focus:
        parts.append(focus)
    return _short(" ".join(parts), 68)


def _pending_file(sid: str) -> Path:
    return Path(f"/tmp/kurocat_agy_pending_{_safe_id(sid)}.json")


def _write_pending(
    sid: str,
    source: str,
    tool: str,
    desc: str,
    step_badge: str,
    tokens: dict[str, int],
) -> None:
    try:
        _pending_file(sid).write_text(
            json.dumps(
                {
                    "session": sid,
                    "source": source,
                    "tool": tool,
                    "desc": desc,
                    "step_badge": step_badge,
                    "started_at": time.time(),
                    "notified_waiting": False,
                    "tokens": tokens,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
    except Exception:
        pass


def _clear_pending(sid: str) -> None:
    try:
        _pending_file(sid).unlink(missing_ok=True)
    except Exception:
        pass


def _record_session_action(sid: str, action_desc: str) -> list[str]:
    state_file = Path(f"/tmp/kurocat_agy_{_safe_id(sid)}.json")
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
    state_file = Path(f"/tmp/kurocat_agy_{_safe_id(sid)}.json")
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
        data.get("hookEventName")
        or data.get("hook_event_name")
        or data.get("event")
        or data.get("type")
        or ""
    )
    tool, tool_input = _extract_tool_call(data)

    cwd = str(data.get("cwd") or data.get("workspace") or "")
    if not cwd and isinstance(data.get("workspacePaths"), list) and data["workspacePaths"]:
        cwd = str(data["workspacePaths"][0] or "")
    cwd_name = os.path.basename(cwd.rstrip("/")) if cwd else ""
    sid = f"{client}·{cwd_name}" if cwd_name else client
    source = f"{client} · {cwd_name}" if cwd_name else client

    conv_id = str(data.get("conversationId") or data.get("conversation_id") or "")
    transcript_path = str(data.get("transcriptPath") or data.get("transcript_path") or "")
    tx_state = _read_transcript_state(transcript_path, conv_id)
    step_badge, step_title = _format_step_prefix(tx_state)
    focus = str(tx_state.get("focus") or "")
    tokens = {
        "inputTokens": int(tx_state.get("input_tokens") or 0),
        "outputTokens": int(tx_state.get("output_tokens") or 0),
        "cacheReadTokens": int(tx_state.get("cache_read_tokens") or 0),
    }

    if event in ("SessionStart", "session_start"):
        _clear_pending(sid)
        fallback = _pick(["本喵勉强上线监工了喵~", "又来写Bug了？本喵盯着你呢喵"])
        text = _llm_line(cfg, f"{client} 刚上线开始新会话（项目：{cwd_name or '桌面'}）", fallback, 1.5)
        status, auto_type, sound, ttl = "thinking", False, False, 15000

    elif event in ("PreInvocation", "pre_invocation"):
        inv_num = int(data.get("invocationNum") or 0)
        last_input = str(data.get("lastUserInput") or "").strip()
        if inv_num == 0 and last_input:
            body = f"收到任务: {_short(last_input, 26)}"
        elif step_title:
            body = step_title
        elif focus:
            body = focus
        else:
            body = _pick(["托腮思考下一步喵…", "动脑子中，别吵本喵喵…"], "thinking")
        text = _compose_text(step_badge, step_title, focus, body)
        status, auto_type, sound, ttl = "thinking", False, False, 180000

    elif event in ("PreToolUse", "pre_tool_use"):
        status, body, auto_type, desc, sound, is_approval = _describe_tool(tool or "tool", tool_input)
        _record_session_action(sid, desc)
        text = _compose_text(step_badge, step_title, focus, body)
        ttl = 180000
        if is_approval:
            _write_pending(sid, source, tool, desc, step_badge, tokens)
        else:
            _clear_pending(sid)

    elif event in ("PostToolUse", "post_tool_use"):
        _clear_pending(sid)
        err = str(data.get("error") or "").strip()
        if err:
            status, auto_type, sound, ttl = "error", False, True, 6000
            body = f"{tool or '工具'}出错: {_short(err, 24)}"
            text = _compose_text(step_badge, step_title, focus, body)
        else:
            _, body, _, desc, _, _ = _describe_tool(tool or "tool", tool_input)
            _record_session_action(sid, desc)
            status, auto_type, sound, ttl = "thinking", False, False, 180000
            next_hint = step_title or focus or f"刚完成: {desc}"
            text = _compose_text(step_badge, step_title, focus, next_hint)

    elif event in ("Stop", "stop"):
        _clear_pending(sid)
        actions = _pop_session_actions(sid)
        term_reason = str(data.get("terminationReason") or data.get("termination_reason") or "").strip()
        err = str(data.get("error") or "").strip()

        if term_reason == "USER_CANCELED":
            _post_kurocat(cfg, {"session": sid, "source": source, "status": "idle", "ttlMs": 500})
            return {"event": event, "status": "idle", "text": ""}

        if term_reason in ("ERROR", "MAX_TOKEN_BUDGET_EXCEEDED", "MAX_INVOCATIONS", "MAX_FORCED_INVOCATIONS") or err:
            reason_text = _short(err or term_reason, 36)
            _post_kurocat(
                cfg,
                {
                    "session": sid,
                    "source": source,
                    "status": "error",
                    "text": f"任务中断: {reason_text}"[:68],
                    "sound": True,
                    "ttlMs": 8000,
                    **{k: v for k, v in tokens.items() if v > 0},
                },
            )
            _post_trigger_action(cfg, f"唔…任务中断了喵 ({reason_text})", action="grumpy", ttl_ms=6000)
            return {"event": event, "status": "error", "text": reason_text}

        detail = "、".join(actions) if actions else (step_title or focus or "一轮对话处理")
        proj = f"项目 {cwd_name}，" if cwd_name else ""
        fallback = _pick(["居然真搞定了？勉强夸你一句喵~", "总算写完了，手没废吧喵？"], "done")
        text = _llm_line(cfg, f"{client}（{proj}刚完成了：{detail}）", fallback, 2.5)
        _post_kurocat(cfg, {"session": sid, "source": source, "status": "idle", "ttlMs": 500})
        _post_trigger_action(cfg, text, action="happy", ttl_ms=6000)
        return {"event": event, "status": "idle", "text": text}

    elif event in ("SessionEnd", "session_end"):
        _clear_pending(sid)
        _pop_session_actions(sid)
        _post_kurocat(cfg, {"session": sid, "source": source, "status": "idle", "ttlMs": 500})
        return {"event": event, "status": "idle", "text": ""}

    else:
        body = step_title or focus or _pick(["托腮想怎么收拾这烂摊子喵…", "盯梢中，别想摸鱼喵…"], "thinking")
        text = _compose_text(step_badge, step_title, focus, body)
        status, auto_type, sound, ttl = "thinking", False, False, 180000

    payload: dict[str, Any] = {
        "session": sid,
        "source": source,
        "status": status,
        "text": text[:68],
        "autoType": auto_type,
        "sound": sound,
        "ttlMs": ttl,
    }
    if tool:
        payload["tool"] = tool
    for k, v in tokens.items():
        if v > 0:
            payload[k] = v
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
    sys.stdout.write("{}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
