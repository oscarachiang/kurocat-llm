#!/usr/bin/env python3
"""KuroCat Brain: Lightweight OpenAI-compatible LLM companion sidecar for KuroCat via MCP."""

from __future__ import annotations

import argparse
import json
import os
import random
import signal
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from context_watcher import DesktopContext, KuroCatInteractionWatcher, TranscriptTailer, get_active_window
from kurocat_mcp import KuroCatMCPClient
from llm_client import LLMClient
from memory_store import MemoryStore
from pet_engine import PetEngine
from triggers import EventBus, TriggerEvent, TriggerManager

BASE_DIR = Path(__file__).resolve().parent


def resolve_config_path(config_path: Path | None = None) -> Path:
    """Return the active config path (config.json if present, else config.example.json)."""
    if config_path:
        return config_path
    local = BASE_DIR / "config.json"
    return local if local.exists() else (BASE_DIR / "config.example.json")


def load_config(
    config_path: Path | None = None,
    *,
    profile_override: str | None = None,
    model_override: str | None = None,
) -> dict[str, Any]:
    """Load config.json (or config.example.json) with profile & environment overrides."""
    path = resolve_config_path(config_path)
    cfg: dict[str, Any] = {}
    if path.exists():
        cfg = json.loads(path.read_text(encoding="utf-8"))

    profiles = cfg.get("profiles") if isinstance(cfg.get("profiles"), dict) else {}
    active_profile = (
        profile_override
        or os.environ.get("KUROCAT_LLM_PROFILE")
        or str(cfg.get("active_profile") or "").strip()
    )
    if active_profile:
        if active_profile not in profiles:
            raise ValueError(f"Profile '{active_profile}' not found in config.json")
        prof = profiles[active_profile]
        if isinstance(prof, dict):
            for key in ("api_base_url", "api_key", "model"):
                if prof.get(key):
                    cfg[key] = prof[key]
        cfg["active_profile"] = active_profile

    cfg["api_base_url"] = (
        os.environ.get("KUROCAT_LLM_BASE_URL")
        or os.environ.get("OPENAI_BASE_URL")
        or cfg.get("api_base_url")
        or "https://api.openai.com/v1"
    )
    cfg["api_key"] = (
        os.environ.get("KUROCAT_LLM_API_KEY")
        or os.environ.get("OPENAI_API_KEY")
        or cfg.get("api_key")
        or ""
    )
    cfg["model"] = (
        model_override
        or os.environ.get("KUROCAT_LLM_MODEL")
        or cfg.get("model")
        or "gpt-4o-mini"
    )
    cfg["kurocat_mcp_url"] = os.environ.get(
        "KUROCAT_MCP_URL",
        cfg.get("kurocat_mcp_url", "http://127.0.0.1:27420/mcp"),
    )
    return cfg


def update_saved_config(
    config_path: Path | None,
    *,
    set_model: str | None = None,
    use_profile: str | None = None,
) -> Path:
    """Persist model or active_profile changes to config.json."""
    target = config_path or (BASE_DIR / "config.json")
    if not target.exists():
        example = BASE_DIR / "config.example.json"
        cfg = json.loads(example.read_text(encoding="utf-8")) if example.exists() else {}
    else:
        cfg = json.loads(target.read_text(encoding="utf-8"))

    if use_profile is not None:
        profiles = cfg.get("profiles") if isinstance(cfg.get("profiles"), dict) else {}
        if use_profile and use_profile not in profiles:
            raise ValueError(f"Profile '{use_profile}' not found in {target.name}")
        cfg["active_profile"] = use_profile
    if set_model is not None:
        cfg["model"] = set_model
        if cfg.get("active_profile"):
            cfg["active_profile"] = ""

    target.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return target


def run_daemon(engine: PetEngine, use_vision: bool, config_path: Path | None = None) -> None:
    """Run event-driven companion loop that wakes the LLM and pushes bubbles to KuroCat."""
    running = True

    def _stop(_sig: int, _frame: Any) -> None:
        nonlocal running
        running = False

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)

    interval_sec = max(60, int(engine.cfg.get("interval_minutes", 5)) * 60)
    min_interval_sec = max(15, int(engine.cfg.get("min_trigger_seconds", 45)))

    bus = EventBus()
    triggers = TriggerManager(
        heartbeat_s=float(interval_sec),
        min_interval_s=float(min_interval_sec),
        clock=time.monotonic,
        jitter=lambda: random.uniform(0.85, 1.15),
    )

    last_app = ""
    last_idle_notified = False
    interaction_watcher = KuroCatInteractionWatcher()
    transcript_tailer = TranscriptTailer()
    live_lines_path = BASE_DIR / "live_lines.json"
    last_lines_refresh = live_lines_path.stat().st_mtime if live_lines_path.exists() else 0.0

    cfg_file = resolve_config_path(config_path)
    last_cfg_mtime = cfg_file.stat().st_mtime if cfg_file.exists() else 0.0

    print(
        f"kurocat-brain daemon started (heartbeat={interval_sec}s, "
        f"min_interval={min_interval_sec}s, model={engine.cfg['model']})"
    )

    while running:
        time.sleep(5)
        if not running:
            break

        # Hot-reload config.json if modified (e.g. model switched or interval changed)
        if cfg_file.exists():
            try:
                mtime = cfg_file.stat().st_mtime
                if mtime > last_cfg_mtime:
                    new_cfg = load_config(config_path)
                    engine.cfg = new_cfg
                    engine.llm.configure(
                        base_url=new_cfg["api_base_url"],
                        api_key=new_cfg["api_key"],
                        model=new_cfg["model"],
                    )
                    triggers.heartbeat_s = max(60.0, float(new_cfg.get("interval_minutes", 5)) * 60.0)
                    triggers.min_interval_s = max(15.0, float(new_cfg.get("min_trigger_seconds", 45)))
                    min_interval_sec = int(triggers.min_interval_s)
                    use_vision = use_vision or bool(new_cfg.get("vision_enabled", False))
                    last_cfg_mtime = mtime
                    print(
                        f"[{datetime.now().strftime('%H:%M:%S')}] Config reloaded "
                        f"(model={new_cfg['model']}, heartbeat={int(triggers.heartbeat_s)}s)"
                    )
            except Exception as exc:
                print(f"[{datetime.now().strftime('%H:%M:%S')}] Config reload skipped: {exc}", file=sys.stderr)

        if time.time() - last_lines_refresh >= 120:
            try:
                engine.refresh_live_lines(live_lines_path)
                last_lines_refresh = time.time()
            except Exception as exc:
                last_lines_refresh = time.time() - 90
                print(f"[{datetime.now().strftime('%H:%M:%S')}] Line pool refresh skipped: {exc}", file=sys.stderr)

        if not engine.mcp.is_reachable():
            continue

        ctx = get_active_window() if engine.cfg.get("active_window_aware", True) else DesktopContext("", "", "desktop")

        interaction_hint = interaction_watcher.poll_interaction()
        if interaction_hint:
            bus.emit(TriggerEvent.PET_INTERACTED, interaction_hint)

        transcript_hint = transcript_tailer.poll_signal()
        if transcript_hint:
            bus.emit(TriggerEvent.FOREGROUND_CHANGED, transcript_hint)

        if ctx.app_name and ctx.app_name != last_app:
            last_app = ctx.app_name
            bus.emit(TriggerEvent.FOREGROUND_CHANGED, ctx.app_name)

        if ctx.idle_seconds >= 900 and not last_idle_notified:
            last_idle_notified = True
            bus.emit(TriggerEvent.USER_IDLE, ctx.idle_seconds)
        elif ctx.idle_seconds < 60:
            last_idle_notified = False

        bus.emit(TriggerEvent.HEARTBEAT)
        events = bus.drain()
        decision = triggers.evaluate(events, ctx)
        if not decision.wake:
            continue

        hint = next((str(e.payload) for e in events if e.kind == TriggerEvent.PET_INTERACTED and e.payload), "")
        if not hint:
            hint = next(
                (
                    str(e.payload)
                    for e in events
                    if e.kind == TriggerEvent.FOREGROUND_CHANGED and isinstance(e.payload, str) and "Antigravity" in e.payload
                ),
                "",
            )

        try:
            reaction = engine.trigger_encouragement(
                use_vision=use_vision,
                extra_hint=hint,
                focus_minutes_add=max(1, int(min_interval_sec // 60)),
                skip_if_unchanged=True,
            )
            print(f"[{datetime.now().strftime('%H:%M:%S')}] ({decision.reason}) {reaction['action']}: {reaction['text']}")
        except Exception as exc:
            print(f"[{datetime.now().strftime('%H:%M:%S')}] Error: {exc}", file=sys.stderr)


def main() -> int:
    parser = argparse.ArgumentParser(description="KuroCat Brain (OpenAI-compatible LLM sidecar for KuroCat)")
    parser.add_argument("--config", type=Path, help="Path to config.json")
    parser.add_argument("--once", action="store_true", help="Trigger one contextual encouragement now (default)")
    parser.add_argument("--daemon", action="store_true", help="Run event-driven companion daemon")
    parser.add_argument("--chat", type=str, help="Send one chat message to the LLM and sync bubble to KuroCat")
    parser.add_argument("--vision", action="store_true", help="Attach a compressed screen glance for the LLM")
    parser.add_argument("--model", type=str, help="Override model ID for this invocation")
    parser.add_argument("--profile", type=str, help="Override named profile for this invocation")
    parser.add_argument("--set-model", type=str, help="Persist a new default model ID in config.json")
    parser.add_argument("--use-profile", type=str, help="Persist active_profile in config.json")
    parser.add_argument("--list-models", action="store_true", help="List configured profiles and endpoint models")
    args = parser.parse_args()

    if args.set_model is not None or args.use_profile is not None:
        saved = update_saved_config(args.config, set_model=args.set_model, use_profile=args.use_profile)
        cfg = load_config(saved)
        print(json.dumps({"saved": str(saved), "active_profile": cfg.get("active_profile", ""), "model": cfg["model"]}, ensure_ascii=False))
        return 0

    cfg = load_config(args.config, profile_override=args.profile, model_override=args.model)
    llm = LLMClient(cfg["api_base_url"], cfg["api_key"], cfg["model"])

    if args.list_models:
        profiles = cfg.get("profiles") if isinstance(cfg.get("profiles"), dict) else {}
        remote_models: list[str] = []
        remote_error = ""
        try:
            remote_models = llm.list_models()
        except Exception as exc:
            remote_error = str(exc)
        print(
            json.dumps(
                {
                    "active_model": cfg["model"],
                    "active_profile": cfg.get("active_profile", ""),
                    "profiles": {k: v.get("model", "") for k, v in profiles.items() if isinstance(v, dict)},
                    "endpoint_models": remote_models,
                    **({"endpoint_error": remote_error} if remote_error else {}),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    mcp = KuroCatMCPClient(cfg["kurocat_mcp_url"])
    memory = MemoryStore(BASE_DIR / "memory.db")
    engine = PetEngine(cfg, mcp, llm, memory)

    use_vision = args.vision or bool(cfg.get("vision_enabled", False))

    if args.chat:
        print(json.dumps(engine.chat(args.chat, use_vision=use_vision), ensure_ascii=False))
    elif args.daemon:
        run_daemon(engine, use_vision=use_vision, config_path=args.config)
    else:
        print(json.dumps(engine.trigger_encouragement(use_vision=use_vision), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
