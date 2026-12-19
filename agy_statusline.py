#!/usr/bin/env python3
"""
Antigravity CLI (agy) Custom Statusline  -  7 themes: neon | ember | matrix | beskar | arctic | sunset | luna
Renders context tokens + 5h / weekly quotas (with progress bars) for:
- Unified GEMINI MODELS pool (Gemini 4 Neon, Gemini 4 Carbon, Gemini 4 Argon,
  Gemini 4 Hydrogen, Gemini Helium, Orchestrator (Neon), Orchestrator (Carbon),
  Orchestrator (Argon), Gemini 3.8 Flash)
- Claude / 3P pool

Theme selection (first match wins):
  1. argv[1]                           e.g.  agy_statusline.py ember
  2. env  AGY_STATUSLINE_THEME
  3. file ~/.agy_statusline_theme      (one word)
  4. default: neon
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import sys
import tempfile
import time
import unicodedata
from datetime import datetime, timedelta, timezone

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None

if sys.platform == "win32":
    for _stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8", errors="replace")

RST = "\033[0m"
BOLD = "\033[1m"
_ANSI_RE = re.compile(r"\033\[[0-9;]*m")


def _char_width(ch: str, next_ch: str = "") -> int:
    if unicodedata.combining(ch) or unicodedata.category(ch) in ("Mn", "Me", "Cf"):
        return 0
    if next_ch == "\ufe0f":
        return 2
    if unicodedata.east_asian_width(ch) in ("W", "F"):
        return 2
    return 1


def visible_width(s: str) -> int:
    plain = _ANSI_RE.sub("", s)
    total = 0
    n = len(plain)
    for i, ch in enumerate(plain):
        nxt = plain[i + 1] if i + 1 < n else ""
        total += _char_width(ch, nxt)
    return total


def truncate_ansi(s: str, max_width: int) -> str:
    if max_width <= 0:
        return ""
    if visible_width(s) <= max_width:
        return s
    limit = max(1, max_width - 1)
    out = []
    width = 0
    i = 0
    n = len(s)
    while i < n:
        m = _ANSI_RE.match(s, i)
        if m:
            out.append(m.group(0))
            i = m.end()
            continue
        ch = s[i]
        nxt = s[i + 1] if i + 1 < n else ""
        w = _char_width(ch, nxt)
        if width + w > limit:
            break
        out.append(ch)
        width += w
        i += 1
        if nxt == "\ufe0f":
            out.append(nxt)
            i += 1
    return "".join(out) + f"{RST}…"


MAX_RESET_SEC = 10 * 365 * 86400
MAX_SAFE_TOKENS = 1_000_000_000_000


def is_finite_number(val) -> bool:
    """Returns True for real finite int/float values safely representable as float."""
    if isinstance(val, bool):
        return False
    if isinstance(val, int):
        return val.bit_length() <= 1000
    return isinstance(val, float) and math.isfinite(val)


def safe_fraction(val) -> float | None:
    """Returns a finite quota fraction validated to [0.0, 1.0]."""
    if not is_finite_number(val):
        return None
    f = float(val)
    if not math.isfinite(f) or f < 0.0 or f > 1.0:
        return None
    return 0.0 if f == 0.0 else f


def safe_reset_sec(val) -> int:
    """Returns non-negative integer reset seconds bounded to MAX_RESET_SEC."""
    if not is_finite_number(val) or val <= 0:
        return 0
    if val > MAX_RESET_SEC:
        return MAX_RESET_SEC
    return int(val)


def safe_token_count(val, default: int = 0) -> int:
    """Returns a bounded non-negative integer token count."""
    if not is_finite_number(val) or val < 0:
        return default
    if val > MAX_SAFE_TOKENS:
        return MAX_SAFE_TOKENS
    return int(val)


def detect_width(data: dict) -> int:
    tw = data.get("terminal_width")
    if is_finite_number(tw) and int(tw) > 0:
        return min(10000, int(tw))
    env_cols = os.environ.get("COLUMNS", "")
    if env_cols.isascii() and env_cols.isdigit() and len(env_cols) <= 10:
        parsed = int(env_cols)
        if parsed > 0:
            return min(10000, parsed)
    cols = shutil.get_terminal_size(fallback=(0, 0)).columns
    if cols > 0:
        return cols
    try:
        fd = os.open("/dev/tty", os.O_RDONLY)
        try:
            cols = os.get_terminal_size(fd).columns
            if cols > 0:
                return cols
        finally:
            os.close(fd)
    except OSError:
        pass
    return 80


def c(n: int) -> str:
    return f"\033[38;5;{n}m"


THEMES = {
    # Cyberpunk: cyan / magenta / violet
    "neon": {
        "tok": c(51), "dim": c(60), "sep": "▕", "frame": c(99),
        "bar": ("▰", "▱"), "star": "◆", "tok_icon": "◈",
        "ok": c(51), "mid": c(213), "low": c(197),
        "label": c(147), "active": c(219),
        "icons": {"Neon": "⚡", "Carbon": "💎", "Hydrogen": "💠", "Helium": "🔆", "Gemini": "✧", "Argon 4": "☄", "Claude": "❖"},
    },
    # Forge: orange / red / gold
    "ember": {
        "tok": c(214), "dim": c(95), "sep": "┃", "frame": c(166),
        "bar": ("█", "░"), "star": "★", "tok_icon": "🔥",
        "ok": c(220), "mid": c(208), "low": c(196),
        "label": c(180), "active": c(202),
        "icons": {"Neon": "🌋", "Carbon": "💎", "Hydrogen": "💧", "Helium": "🌟", "Gemini": "🔸", "Argon 4": "⚔️ ", "Claude": "🛡️ "},
    },
    # Terminal hacker: greens
    "matrix": {
        "tok": c(46), "dim": c(22), "sep": "│", "frame": c(34),
        "bar": ("▓", "░"), "star": "▶", "tok_icon": "▣",
        "ok": c(46), "mid": c(148), "low": c(160),
        "label": c(71), "active": c(118),
        "icons": {"Neon": "λ", "Carbon": "Φ", "Hydrogen": "∆", "Helium": "Θ", "Gemini": "∑", "Argon 4": "Ω", "Claude": "Ψ"},
    },
    # Mandalorian: beskar steel + gold
    "beskar": {
        "tok": c(250), "dim": c(240), "sep": "┫", "frame": c(244),
        "bar": ("■", "□"), "star": "✪", "tok_icon": "⛨",
        "ok": c(220), "mid": c(172), "low": c(160),
        "label": c(252), "active": c(226),
        "icons": {"Neon": "⚔", "Carbon": "⬡", "Hydrogen": "⛏", "Helium": "☼", "Gemini": "⚙", "Argon 4": "☠", "Claude": "⚜"},
    },
    # Arctic: ice blue / white / teal
    "arctic": {
        "tok": c(123), "dim": c(67), "sep": "╎", "frame": c(75),
        "bar": ("▮", "▯"), "star": "❄", "tok_icon": "❅",
        "ok": c(159), "mid": c(111), "low": c(204),
        "label": c(153), "active": c(231),
        "icons": {"Neon": "✺", "Carbon": "❖", "Hydrogen": "❆", "Helium": "❂", "Gemini": "✦", "Argon 4": "◇", "Claude": "✱"},
    },
    # Sunset synthwave: hot pink / orange / purple
    "sunset": {
        "tok": c(213), "dim": c(96), "sep": "╱", "frame": c(171),
        "bar": ("●", "○"), "star": "☀", "tok_icon": "✿",
        "ok": c(215), "mid": c(205), "low": c(124),
        "label": c(183), "active": c(209),
        "icons": {"Neon": "🌅", "Carbon": "💎", "Hydrogen": "🌴", "Helium": "💫", "Gemini": "🌙", "Argon 4": "🔮", "Claude": "🦋"},
    },
    # Luna: deep purple / violet / lavender
    "luna": {
        "tok": c(141), "dim": c(54), "sep": "┊", "frame": c(93),
        "bar": ("◆", "◇"), "star": "☾", "tok_icon": "🌙",
        "ok": c(177), "mid": c(135), "low": c(197),
        "label": c(183), "active": c(207),
        "icons": {"Neon": "🔮", "Carbon": "◈", "Hydrogen": "✧", "Helium": "✺", "Gemini": "☽", "Argon 4": "✦", "Claude": "❋"},
    },
}


def pick_theme() -> dict:
    name = ""
    if len(sys.argv) > 1:
        name = sys.argv[1]
    if not name:
        name = os.environ.get("AGY_STATUSLINE_THEME", "")
    if not name:
        try:
            with open(os.path.expanduser("~/.agy_statusline_theme"), encoding="utf-8") as f:
                name = f.read().strip()
        except OSError:
            pass
    return THEMES.get(name.lower(), THEMES["neon"])


def fmt_tokens(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.0f}k"
    return str(n)


def fmt_time(sec: int | float) -> str:
    sec = safe_reset_sec(sec)
    if sec <= 0:
        return "-"
    m = sec // 60
    if m < 60:
        return f"{m}m"
    h = m // 60
    rem_m = m % 60
    if h < 24:
        return f"{h}h{rem_m}m" if rem_m > 0 else f"{h}h"
    d = h // 24
    rem_h = h % 24
    return f"{d}d{rem_h}h" if rem_h > 0 else f"{d}d"


SEVEN_DAYS_SEC = 7 * 86400
FIVE_HOURS_SEC = 5 * 3600
MAX_HISTORY_POINTS = 16


def weekly_pace_delta(bucket: dict) -> float | None:
    """Returns weekly pace delta in percentage points (+ahead / -behind 7-day linear pace)."""
    if not isinstance(bucket, dict):
        return None
    rem = safe_fraction(bucket.get("remaining_fraction"))
    reset_sec = safe_reset_sec(bucket.get("reset_in_seconds"))
    if rem is None or reset_sec <= 0:
        return None
    expected_rem = max(0.0, min(1.0, float(reset_sec) / SEVEN_DAYS_SEC))
    delta = (rem - expected_rem) * 100.0
    return delta if math.isfinite(delta) else None


def _update_5h_history(raw_hist: list, bucket: dict, now_ts: int) -> tuple[list, dict]:
    """Maintains a rolling 5h remaining-fraction history and estimates burn rate + ETA."""
    cutoff = now_ts - FIVE_HOURS_SEC
    hist = []
    if isinstance(raw_hist, list):
        for pt in raw_hist:
            if not isinstance(pt, dict):
                continue
            t, f = pt.get("t"), pt.get("f")
            if is_finite_number(t) and is_finite_number(f) and cutoff <= t <= now_ts and 0.0 <= f <= 1.0:
                hist.append({"t": int(t), "f": float(f)})

    rem_f = safe_fraction(bucket.get("remaining_fraction") if isinstance(bucket, dict) else None)
    if rem_f is None:
        return hist[-MAX_HISTORY_POINTS:], {}

    if hist and (rem_f - hist[-1]["f"]) >= 0.15:
        # Quota reset detected; start a fresh cycle curve.
        hist = []

    if not hist or abs(rem_f - hist[-1]["f"]) >= 0.01 or (now_ts - hist[-1]["t"]) >= 300:
        hist.append({"t": now_ts, "f": round(rem_f, 4)})
    if len(hist) > MAX_HISTORY_POINTS:
        # Preserve the cycle baseline point so rapid updates never evict the >=10m reference.
        hist = [hist[0], *hist[-(MAX_HISTORY_POINTS - 1):]]

    burn: dict = {}
    for ref in hist:
        dt_sec = now_ts - ref["t"]
        drop = ref["f"] - rem_f
        if dt_sec >= 600 and drop >= 0.01:
            rate_pct_h = (drop * 100.0) / (dt_sec / 3600.0)
            if math.isfinite(rate_pct_h) and rate_pct_h > 0.01:
                eta_raw = ((rem_f * 100.0) / rate_pct_h) * 3600
                if math.isfinite(eta_raw) and 0 < eta_raw <= MAX_RESET_SEC:
                    burn = {
                        "burn_rate_pct_per_h": round(rate_pct_h, 2),
                        "eta_depletion_sec": int(eta_raw),
                    }
            break
    return hist, burn


def _bucket_snapshot(bucket: dict, now_dt: datetime, extra: dict | None = None) -> dict:
    rem = safe_fraction(bucket.get("remaining_fraction") if isinstance(bucket, dict) else None)
    safe_reset = safe_reset_sec(bucket.get("reset_in_seconds") if isinstance(bucket, dict) else None)
    reset_at_utc = None
    if safe_reset > 0:
        try:
            reset_at_utc = (now_dt + timedelta(seconds=safe_reset)).strftime("%Y-%m-%dT%H:%M:%SZ")
        except OverflowError:
            reset_at_utc = None
    snap = {
        "remaining_fraction": rem,
        "reset_in_seconds": safe_reset,
        "reset_at_utc": reset_at_utc,
    }
    if extra:
        snap.update(extra)
    return snap


def persist_quota_cache(g_5h: dict, g_wk: dict, p_5h: dict, p_wk: dict) -> dict:
    """Atomically caches latest 5h/weekly quota telemetry, pace & burn-rate for background tools."""
    if os.environ.get("AGY_STATUSLINE_NO_CACHE") == "1":
        return {"gemini-5h": {}, "3p-5h": {}}

    cache_dir = os.path.expanduser("~/.gemini")
    cache_path = os.path.join(cache_dir, "agy_quota_cache.json")
    lock_path = f"{cache_path}.lock"

    def _read_prev_history() -> dict:
        try:
            with open(cache_path, encoding="utf-8") as fh:
                prev_data = json.load(fh)
            if isinstance(prev_data, dict) and isinstance(prev_data.get("history"), dict):
                return prev_data["history"]
        except (OSError, json.JSONDecodeError, ValueError, TypeError):
            pass
        return {}

    lock_fh = None
    tmp_path = None
    try:
        os.makedirs(cache_dir, exist_ok=True)
        if fcntl is not None:
            lock_fh = open(lock_path, "a+", encoding="utf-8")
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)

        now_ts = int(time.time())
        prev_history = _read_prev_history()
        g_hist, g_burn = _update_5h_history(prev_history.get("gemini-5h", []), g_5h, now_ts)
        p_hist, p_burn = _update_5h_history(prev_history.get("3p-5h", []), p_5h, now_ts)
        g_pace = weekly_pace_delta(g_wk)
        p_pace = weekly_pace_delta(p_wk)

        now_dt = datetime.now(timezone.utc)
        payload = {
            "updated_at_utc": now_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "updated_epoch": now_ts,
            "source": "statusline",
            "buckets": {
                "gemini-5h": _bucket_snapshot(g_5h, now_dt, g_burn),
                "gemini-weekly": _bucket_snapshot(
                    g_wk, now_dt, {"pace_delta_pct": round(g_pace, 1)} if g_pace is not None else None
                ),
                "3p-5h": _bucket_snapshot(p_5h, now_dt, p_burn),
                "3p-weekly": _bucket_snapshot(
                    p_wk, now_dt, {"pace_delta_pct": round(p_pace, 1)} if p_pace is not None else None
                ),
            },
            "history": {
                "gemini-5h": g_hist,
                "3p-5h": p_hist,
            },
        }
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=cache_dir, prefix="agy_quota_cache.", suffix=".tmp", delete=False
        ) as fh:
            tmp_path = fh.name
            json.dump(payload, fh, indent=2)
        os.replace(tmp_path, cache_path)
        tmp_path = None
        return {"gemini-5h": g_burn, "3p-5h": p_burn}
    except (OSError, json.JSONDecodeError, ValueError, TypeError):
        if tmp_path is not None:
            try:
                if os.path.exists(tmp_path):
                    os.unlink(tmp_path)
            except OSError:
                pass
        return {"gemini-5h": {}, "3p-5h": {}}
    finally:
        if lock_fh is not None:
            try:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            lock_fh.close()


def main():
    th = pick_theme()
    dim, frame = th["dim"], th["frame"]

    def pct_color(pct: float) -> str:
        return th["ok"] if pct >= 50 else (th["mid"] if pct >= 20 else th["low"])

    def bar(pct: float, width: int = 6) -> str:
        full, empty = th["bar"]
        safe_pct = pct if math.isfinite(pct) else 0.0
        filled = max(0, min(width, round(safe_pct / 100 * width)))
        col = pct_color(safe_pct)
        return f"{col}{full * filled}{dim}{empty * (width - filled)}{RST}"

    fallback_line = f"{th['tok']}{th['tok_icon']} Tokens: -- {dim}{th['sep']}{RST} 5h: -- {dim}{th['sep']}{RST} Wk: --{RST}"
    try:
        raw_input = sys.stdin.read(65536).strip()
        data = json.loads(raw_input) if raw_input else None
    except Exception:
        data = None
    if not isinstance(data, dict):
        print(fallback_line)
        return

    sep = f" {frame}{th['sep']}{RST} "
    term_width = detect_width(data)
    budget = max(20, term_width - 2)

    # 1. Context tokens
    raw_cw = data.get("context_window")
    cw = raw_cw if isinstance(raw_cw, dict) else {}
    tot_tokens = safe_token_count(cw.get("total_input_tokens", 0)) + safe_token_count(
        cw.get("total_output_tokens", 0)
    )
    raw_max = cw.get("context_window_size", 1048576)
    max_tokens = safe_token_count(raw_max, 1048576) or 1048576
    raw_used_pct = cw.get("used_percentage")
    if is_finite_number(raw_used_pct) and 0.0 <= float(raw_used_pct) <= 100.0:
        used_pct = float(raw_used_pct)
    else:
        used_pct = min(100.0, max(0.0, (tot_tokens / max_tokens * 100.0) if max_tokens else 0.0))
    if used_pct == 0.0:
        used_pct = 0.0
    ctx_left = 100.0 - used_pct

    tok_col = pct_color(ctx_left)
    tok_str = (
        f"{tok_col}{BOLD}{th['tok_icon']} {fmt_tokens(tot_tokens)}{RST}{dim}/{fmt_tokens(max_tokens)}{RST} "
        f"{bar(ctx_left, 8)} {tok_col}{used_pct:.1f}% used{RST}"
    )

    # 2. Active model (Unified GEMINI MODELS pool: Neon, Carbon, Argon, Hydrogen,
    #    Helium, Orchestrator (Neon/Carbon/Argon), Gemini 3.8 Flash)
    raw_model = data.get("model")
    model_info = raw_model if isinstance(raw_model, dict) else {}
    model_id = str(model_info.get("id") or "").strip().lower()
    model_name = " ".join(str(model_info.get(k) or "") for k in ("id", "display_name")).lower()

    is_orch = "orchestrator" in model_name
    is_neon = "neon" in model_name
    is_carbon = "carbon" in model_name or model_id == "gemini-pro-orchestrator"
    is_argon = "argon" in model_name or "g1-pro" in model_name
    is_claude = any(x in model_name for x in ["claude", "sonnet", "opus", "haiku", "3p", "gpt"])
    is_flash = "flash" in model_name
    is_hydrogen = "hydrogen" in model_name
    is_helium = "helium" in model_name
    is_gemini_active = not is_claude

    if is_orch and is_argon:
        gemini_label, gemini_icon_key = "Orch Argon", "Argon 4"
    elif is_orch and is_neon:
        gemini_label, gemini_icon_key = "Orch Neon", "Neon"
    elif is_orch and is_carbon:
        gemini_label, gemini_icon_key = "Orch Carbon", "Carbon"
    elif is_orch and is_helium:
        gemini_label, gemini_icon_key = "Orch Helium", "Helium"
    elif is_orch:
        gemini_label, gemini_icon_key = "Orchestrator", "Gemini"
    elif is_argon:
        gemini_label, gemini_icon_key = "Argon 4", "Argon 4"
    elif is_neon:
        gemini_label, gemini_icon_key = "Neon", "Neon"
    elif is_carbon:
        gemini_label, gemini_icon_key = "Carbon", "Carbon"
    elif is_hydrogen:
        gemini_label, gemini_icon_key = "Hydrogen", "Hydrogen"
    elif is_helium:
        gemini_label, gemini_icon_key = "Helium", "Helium"
    elif is_flash:
        gemini_label, gemini_icon_key = "Flash", "Gemini"
    else:
        gemini_label, gemini_icon_key = "Gemini", "Gemini"

    # 3. Quotas (Unified GEMINI MODELS pool + Claude/3P pool)
    raw_quota = data.get("quota")
    quota = raw_quota if isinstance(raw_quota, dict) else {}
    g_5h = quota.get("gemini-5h") or quota.get("gemini-argon-5h") or quota.get("argon-5h") or {}
    g_wk = (
        quota.get("gemini-weekly")
        or quota.get("gemini-argon-weekly")
        or quota.get("gemini-argon-wtu-weekly")
        or quota.get("argon-weekly")
        or {}
    )
    p_5h = quota.get("3p-5h") or {}
    p_wk = quota.get("3p-weekly") or {}

    if not g_5h or not g_wk or not p_5h or not p_wk:
        for k, v in quota.items():
            if not isinstance(v, dict):
                continue
            kl = k.lower()
            if any(x in kl for x in ["gemini", "helium", "hydrogen", "neon", "carbon", "argon", "flash", "orchestrator"]):
                if "5h" in kl and not g_5h:
                    g_5h = v
                elif "week" in kl and not g_wk:
                    g_wk = v
            elif any(x in kl for x in ["3p", "claude", "sonnet", "opus", "gpt"]):
                if "5h" in kl and not p_5h:
                    p_5h = v
                elif "week" in kl and not p_wk:
                    p_wk = v

    burn_map = persist_quota_cache(g_5h, g_wk, p_5h, p_wk)

    def render_bucket(
        name: str,
        b_5h: dict,
        b_wk: dict,
        active: bool,
        bar_width: int = 6,
        show_timers: bool = True,
        icon_key: str = "",
        show_pace: bool = True,
        burn_5h: dict | None = None,
    ) -> str:
        icon = th["icons"].get(icon_key or name, "•")
        if active:
            label = f"{th['active']}{BOLD}{th['star']} {icon} {name}{RST}"
        else:
            label = f"{th['label']}{icon} {name}{RST}"
        parts = []
        for tag, b in (("5h", b_5h), ("Wk", b_wk)):
            rem_frac = safe_fraction(b.get("remaining_fraction") if isinstance(b, dict) else None)
            if rem_frac is not None:
                p = rem_frac * 100
                col = pct_color(p)
                if bar_width > 0:
                    txt = f"{dim}{tag}{RST} {bar(p, bar_width)} {col}{p:.0f}%{RST}"
                else:
                    txt = f"{dim}{tag}{RST} {col}{p:.0f}%{RST}"
                reset_sec = safe_reset_sec(b.get("reset_in_seconds") if isinstance(b, dict) else None)
                if show_timers:
                    t_str = fmt_time(reset_sec)
                    if t_str != "-":
                        txt += f" {dim}({t_str}){RST}"
                if show_pace:
                    if tag == "Wk":
                        delta = weekly_pace_delta(b)
                        if delta is not None and math.isfinite(delta):
                            rounded = int(round(delta))
                            d_str = f"Δ+{rounded}%" if rounded > 0 else f"Δ{rounded}%"
                            pcol = c(46) if rounded >= 0 else (c(208) if rounded > -10 else c(196))
                            txt += f" {pcol}{d_str}{RST}"
                    elif tag == "5h" and burn_5h:
                        eta_sec = burn_5h.get("eta_depletion_sec")
                        if isinstance(eta_sec, int) and eta_sec > 0 and reset_sec > 0:
                            if eta_sec < reset_sec * 0.6:
                                ecol, bang = th["low"], "!"
                            elif eta_sec < reset_sec:
                                ecol, bang = th["mid"], "!"
                            else:
                                ecol, bang = th["ok"], ""
                            txt += f" {ecol}~{fmt_time(eta_sec)}{bang}{RST}"
                parts.append(txt)
        if not parts:
            return f"{label} {dim}--{RST}"
        return f"{label} " + f" {dim}•{RST} ".join(parts)

    def buckets(bar_width: int, show_timers: bool, show_pace: bool = False):
        return (
            render_bucket(
                gemini_label, g_5h, g_wk, is_gemini_active, bar_width, show_timers,
                gemini_icon_key, show_pace, burn_map.get("gemini-5h"),
            ),
            render_bucket(
                "Claude", p_5h, p_wk, is_claude, bar_width, show_timers,
                "Claude", show_pace, burn_map.get("3p-5h"),
            ),
        )

    tok_med = f"{tok_col}{th['tok_icon']} {fmt_tokens(tot_tokens)}{RST}{dim}/{fmt_tokens(max_tokens)}{RST} {tok_col}({used_pct:.0f}%){RST}"
    tok_short = f"{tok_col}{th['tok_icon']} {fmt_tokens(tot_tokens)}{RST}"

    def active_only(bar_width: int) -> str:
        g, cl = buckets(bar_width, False, False)
        active_part = cl if is_claude else g
        return f"{tok_short}{sep}{active_part}"

    # Pick the richest layout whose actual rendered width fits inside the terminal
    candidates = (
        lambda: sep.join((tok_str, *buckets(6, True, True))),    # Full: token bar + 6-char bars + timers + pace/ETA
        lambda: sep.join((tok_med, *buckets(4, True, True))),    # Medium-full: compact tokens + 4-char bars + timers + pace/ETA
        lambda: sep.join((tok_med, *buckets(4, True, False))),   # Medium: compact tokens + 4-char bars + timers
        lambda: sep.join((tok_med, *buckets(4, False, False))),  # Compact: all buckets + 4-char bars, no timers
        lambda: sep.join((tok_med, *buckets(0, False, False))),  # Tight: all buckets, percentages only
        lambda: active_only(4),                                  # Narrow: active model + 4-char bars
        lambda: active_only(0),                                  # Ultra-narrow: active model, percentages only
    )

    output = ""
    for build in candidates:
        candidate = build()
        output = candidate
        if visible_width(candidate) <= budget:
            break
    else:
        output = truncate_ansi(output, budget)

    print(output)


if __name__ == "__main__":
    main()
