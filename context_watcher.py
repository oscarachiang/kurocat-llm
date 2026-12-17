"""Lightweight Linux desktop context watcher (active window, idle time, compressed vision & diff)."""

from __future__ import annotations

import glob
import io
import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from typing import Any

try:
    from PIL import Image
except ImportError:  # pragma: no cover
    Image = None  # type: ignore[assignment]


@dataclass
class DesktopContext:
    app_name: str
    window_title: str
    category: str
    idle_seconds: int = 0


def _runtime_dir() -> str:
    return os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"


def _discover_hyprland_env() -> dict[str, str]:
    """Ensure HYPRLAND_INSTANCE_SIGNATURE and WAYLAND_DISPLAY are populated even in early systemd units."""
    env = os.environ.copy()
    rt = _runtime_dir()
    if not env.get("HYPRLAND_INSTANCE_SIGNATURE"):
        hypr_dir = os.path.join(rt, "hypr")
        if os.path.isdir(hypr_dir):
            try:
                candidates = [
                    os.path.join(hypr_dir, d)
                    for d in os.listdir(hypr_dir)
                    if os.path.isdir(os.path.join(hypr_dir, d))
                ]
                if candidates:
                    latest = max(candidates, key=os.path.getmtime)
                    env["HYPRLAND_INSTANCE_SIGNATURE"] = os.path.basename(latest)
            except OSError:
                pass
    if not env.get("WAYLAND_DISPLAY"):
        for sock in sorted(glob.glob(os.path.join(rt, "wayland-*"))):
            if not sock.endswith(".lock"):
                env["WAYLAND_DISPLAY"] = os.path.basename(sock)
                break
    return env


def _run_cmd(cmd: list[str], timeout: float = 1.5, env: dict[str, str] | None = None) -> str:
    try:
        out = subprocess.check_output(cmd, stderr=subprocess.DEVNULL, timeout=timeout, env=env)
        return out.decode("utf-8", errors="replace").strip()
    except (subprocess.SubprocessError, FileNotFoundError):
        return ""


def _classify_window(app: str, title: str) -> str:
    text = f"{app} {title}".lower()
    if any(k in text for k in ("error", "traceback", "exception", "failed", "bug", "panic")):
        return "debugging"
    if any(k in text for k in ("code", "cursor", "windsurf", "neovim", "vim", "pycharm", "idea", "zed", "antigravity")):
        return "coding"
    if any(k in text for k in ("terminal", "kitty", "alacritty", "wezterm", "konsole", "gnome-terminal", "bash", "zsh")):
        return "terminal"
    if any(k in text for k in ("bilibili", "youtube", "twitch", "netflix", "mpv", "vlc")):
        return "video"
    if any(k in text for k in ("chrome", "firefox", "edge", "brave", "chromium")):
        return "browser"
    return "desktop"


def get_idle_seconds() -> int:
    """Best-effort desktop idle time in seconds (X11 xprintidle or GNOME/Freedesktop D-Bus)."""
    if shutil.which("xprintidle"):
        raw = _run_cmd(["xprintidle"])
        if raw.isdigit():
            return int(raw) // 1000

    if shutil.which("gdbus"):
        raw = _run_cmd([
            "gdbus",
            "call",
            "--session",
            "--dest",
            "org.gnome.Mutter.IdleMonitor",
            "--object-path",
            "/org/gnome/Mutter/IdleMonitor/Core",
            "--method",
            "org.gnome.Mutter.IdleMonitor.GetIdletime",
        ])
        digits = "".join(ch for ch in raw if ch.isdigit())
        if digits:
            return int(digits) // 1000
    return 0


def get_active_window() -> DesktopContext:
    """Detect active window on Wayland (Hyprland/Sway/KDE) or X11, plus idle time."""
    idle = get_idle_seconds()
    env = _discover_hyprland_env()

    if env.get("HYPRLAND_INSTANCE_SIGNATURE") and shutil.which("hyprctl"):
        raw = _run_cmd(["hyprctl", "activewindow", "-j"], env=env)
        if raw:
            try:
                info = json.loads(raw)
                app = info.get("class", "")
                title = info.get("title", "")
                return DesktopContext(app, title, _classify_window(app, title), idle)
            except json.JSONDecodeError:
                pass

    if os.environ.get("SWAYSOCK") and shutil.which("swaymsg"):
        raw = _run_cmd(["swaymsg", "-t", "get_tree"])
        if raw:
            title_idx = raw.find('"focused": true')
            if title_idx != -1:
                snippet = raw[max(0, title_idx - 300) : title_idx + 300]
                return DesktopContext("sway", snippet[:80], _classify_window("sway", snippet), idle)

    if shutil.which("kdotool"):
        win_id = _run_cmd(["kdotool", "getactivewindow"])
        if win_id:
            title = _run_cmd(["kdotool", "getwindowname", win_id])
            app = _run_cmd(["kdotool", "getwindowclassname", win_id])
            return DesktopContext(app, title, _classify_window(app, title), idle)

    if shutil.which("xdotool"):
        win_id = _run_cmd(["xdotool", "getactivewindow"])
        if win_id:
            title = _run_cmd(["xdotool", "getwindowname", win_id])
            app = _run_cmd(["xdotool", "getwindowclassname", win_id])
            return DesktopContext(app, title, _classify_window(app, title), idle)

    return DesktopContext("", "", "desktop", idle)


def compress_screenshot(raw_bytes: bytes, max_width: int = 1024) -> bytes:
    """Downscale screenshot to max_width and encode as compact PNG when Pillow is available."""
    if not raw_bytes or Image is None:
        return raw_bytes
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            if img.width > max_width:
                ratio = max_width / float(img.width)
                new_size = (max_width, max(1, int(img.height * ratio)))
                img = img.resize(new_size, Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            img.convert("RGB").save(buf, format="PNG", optimize=True)
            return buf.getvalue()
    except Exception:
        return raw_bytes


def capture_screenshot_png(max_width: int = 1024) -> bytes | None:
    """Capture a compressed PNG screenshot if grim or scrot is available."""
    raw: bytes | None = None
    env = _discover_hyprland_env()
    if env.get("WAYLAND_DISPLAY") and shutil.which("grim"):
        try:
            raw = subprocess.check_output(["grim", "-t", "png", "-l", "1", "-"], stderr=subprocess.DEVNULL, timeout=3.0, env=env)
        except subprocess.SubprocessError:
            raw = None
    elif shutil.which("scrot"):
        tmp_path = "/tmp/kurocat_glance.png"
        _run_cmd(["scrot", "-o", tmp_path], timeout=3.0)
        if os.path.exists(tmp_path):
            try:
                with open(tmp_path, "rb") as f:
                    raw = f.read()
            finally:
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

    return compress_screenshot(raw, max_width=max_width) if raw else None


class ScreenDiffTracker:
    """Detects meaningful visual changes between periodic screenshots to save tokens."""

    def __init__(self, threshold: float = 4.0) -> None:
        self.threshold = threshold
        self._last_thumb: list[int] | None = None

    @staticmethod
    def _to_thumb(img_bytes: bytes) -> list[int] | None:
        if Image is None:
            return None
        try:
            with Image.open(io.BytesIO(img_bytes)) as img:
                small = img.convert("L").resize((16, 16), Image.Resampling.BILINEAR)
                getter = getattr(small, "get_flattened_data", small.getdata)
                return list(getter())
        except Exception:
            return None

    def has_changed(self, img_bytes: bytes) -> bool:
        """Return True if the screen changed enough (or on first capture / without PIL)."""
        thumb = self._to_thumb(img_bytes)
        if thumb is None:
            return True
        if self._last_thumb is None:
            self._last_thumb = thumb
            return True
        diff = sum(abs(a - b) for a, b in zip(thumb, self._last_thumb)) / len(thumb)
        if diff >= self.threshold:
            self._last_thumb = thumb
            return True
        return False


class KuroCatInteractionWatcher:
    """Watches KuroCat's companion_memory.json for petting, booping, tail pokes, and dragging."""

    LABELS = {
        "chinScratches": "主人刚刚温柔地挠了挠你的下巴",
        "headPats": "主人刚刚摸了摸你的小脑袋",
        "noseBoops": "主人刚刚调皮地戳了戳你的鼻子",
        "tailPokes": "主人刚刚偷袭戳了你的尾巴",
        "scruffDrags": "主人刚刚把你拎起来移来移去",
    }

    def __init__(
        self,
        memory_path: str = "~/.config/kuro-cat-pet/companion_memory.json",
        settings_path: str = "~/.config/kuro-cat-pet/settings.json",
    ) -> None:
        self.path = os.path.expanduser(memory_path)
        self.settings_path = os.path.expanduser(settings_path)
        self._last_counts: dict[str, int] | None = None
        self._last_pos: tuple[Any, Any] | None = None

    def _read_pos(self) -> tuple[Any, Any] | None:
        if not os.path.exists(self.settings_path):
            return None
        try:
            with open(self.settings_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return (data.get("x"), data.get("y"))
        except (OSError, json.JSONDecodeError):
            return None

    def _read_totals(self) -> dict[str, int] | None:
        if not os.path.exists(self.path):
            return None
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError):
            return None
        cats = data.get("cats")
        if not isinstance(cats, dict):
            return None
        totals = {k: 0 for k in self.LABELS}
        for stats in cats.values():
            if not isinstance(stats, dict):
                continue
            for k in self.LABELS:
                totals[k] += int(stats.get(k, 0) or 0)
        return totals

    def poll_interaction(self) -> str | None:
        """Return a human-readable hint if any pet/drag/move counter changed since last poll."""
        hints: list[str] = []

        pos = self._read_pos()
        if pos is not None:
            if self._last_pos is not None and pos != self._last_pos:
                hints.append("主人刚刚把你拖到了桌面新位置")
            self._last_pos = pos

        totals = self._read_totals()
        if totals is not None:
            if self._last_counts is None:
                self._last_counts = totals
            else:
                for k, label in self.LABELS.items():
                    if totals[k] > self._last_counts.get(k, 0):
                        hints.append(label)
                self._last_counts = totals

        return "；".join(hints) if hints else None


class TranscriptTailer:
    """Tails the latest Antigravity transcript.jsonl to detect repeated tool errors."""

    def __init__(self, pattern: str = "~/.gemini/antigravity/brain/*/.system_generated/logs/transcript.jsonl") -> None:
        self.pattern = os.path.expanduser(pattern)
        self._offsets: dict[str, int] = {}
        self._error_streak = 0

    def _latest_file(self) -> str | None:
        files = glob.glob(self.pattern)
        if not files:
            return None
        return max(files, key=lambda p: os.path.getmtime(p))

    def poll_signal(self) -> str | None:
        """Return a contextual hint if repeated tool errors are spotted in new transcript lines."""
        path = self._latest_file()
        if not path:
            return None
        try:
            size = os.path.getsize(path)
            if path not in self._offsets:
                self._offsets[path] = size
                return None
            offset = self._offsets[path]
            if size < offset:
                offset = 0
            if size == offset:
                return None
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                f.seek(offset)
                chunk = f.read()
                self._offsets[path] = f.tell()
        except OSError:
            return None

        triggered = False
        for line in chunk.splitlines():
            if not line.strip():
                continue
            try:
                evt = json.loads(line)
            except json.JSONDecodeError:
                continue
            if evt.get("type") == "GENERIC":
                content = str(evt.get("content", ""))
                if re.search(r"Command exited with code [1-9]\d*|Encountered error in tool execution", content):
                    self._error_streak += 1
                    if self._error_streak >= 2:
                        triggered = True
                        self._error_streak = 0
                elif "Command exited with code 0" in content:
                    self._error_streak = 0
        if triggered:
            return "Antigravity 刚才连续遇到两次工具或命令报错，温柔安慰主人一下，提醒他休息或换个思路"
        return None
