"""Unit and adversarial CLI tests for agy_statusline.py."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import agy_statusline  # noqa: E402

ANSI_RE = re.compile(r"\033\[[0-9;]*m")


def strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text)


def run_cli(payload: str, theme: str = "neon", home_dir: str | None = None) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["AGY_STATUSLINE_THEME"] = theme
    if home_dir is not None:
        env["HOME"] = home_dir
        env.pop("AGY_STATUSLINE_NO_CACHE", None)
    else:
        env["AGY_STATUSLINE_NO_CACHE"] = "1"
    return subprocess.run(
        [sys.executable, str(REPO_ROOT / "agy_statusline.py")],
        input=payload,
        text=True,
        capture_output=True,
        env=env,
        timeout=10,
    )


class WeeklyPaceDeltaTests(unittest.TestCase):
    def test_on_pace_ahead_behind(self):
        half_week = agy_statusline.SEVEN_DAYS_SEC / 2
        self.assertAlmostEqual(
            agy_statusline.weekly_pace_delta({"remaining_fraction": 0.5, "reset_in_seconds": half_week}),
            0.0,
        )
        self.assertAlmostEqual(
            agy_statusline.weekly_pace_delta({"remaining_fraction": 0.65, "reset_in_seconds": half_week}),
            15.0,
        )
        self.assertAlmostEqual(
            agy_statusline.weekly_pace_delta({"remaining_fraction": 0.30, "reset_in_seconds": half_week}),
            -20.0,
        )

    def test_rejects_non_finite_and_invalid_inputs(self):
        for bad in (
            None,
            [],
            {},
            {"remaining_fraction": float("nan"), "reset_in_seconds": 1000},
            {"remaining_fraction": float("inf"), "reset_in_seconds": 1000},
            {"remaining_fraction": 1e308, "reset_in_seconds": 1000},
            {"remaining_fraction": -1e307, "reset_in_seconds": 1000},
            {"remaining_fraction": 1.5, "reset_in_seconds": 1000},
            {"remaining_fraction": -0.1, "reset_in_seconds": 1000},
            {"remaining_fraction": 10**310, "reset_in_seconds": 1000},
            {"remaining_fraction": True, "reset_in_seconds": 1000},
            {"remaining_fraction": 0.5, "reset_in_seconds": float("nan")},
            {"remaining_fraction": 0.5, "reset_in_seconds": 0},
            {"remaining_fraction": 0.5, "reset_in_seconds": -10},
        ):
            self.assertIsNone(agy_statusline.weekly_pace_delta(bad), f"Expected None for {bad!r}")

    def test_bucket_snapshot_handles_non_finite_and_huge_reset(self):
        now_dt = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
        snap = agy_statusline._bucket_snapshot(
            {"remaining_fraction": float("nan"), "reset_in_seconds": 1e20},
            now_dt,
        )
        self.assertIsNone(snap["remaining_fraction"])
        self.assertEqual(snap["reset_in_seconds"], agy_statusline.MAX_RESET_SEC)
        self.assertIsNotNone(snap["reset_at_utc"])

        snap_bad = agy_statusline._bucket_snapshot(["bad"], now_dt)
        self.assertIsNone(snap_bad["remaining_fraction"])
        self.assertEqual(snap_bad["reset_in_seconds"], 0)
        self.assertIsNone(snap_bad["reset_at_utc"])

        snap_max = agy_statusline._bucket_snapshot(
            {"remaining_fraction": 0.5, "reset_in_seconds": 3600},
            datetime.max.replace(tzinfo=timezone.utc),
        )
        self.assertIsNone(snap_max["reset_at_utc"])

    def test_update_5h_history_burn_rate_cycle_reset_cap_and_bad_inputs(self):
        now_ts = 2000
        raw_hist = [
            "not-a-dict",
            {"t": True, "f": 0.9},
            {"t": float("nan"), "f": 0.9},
            {"t": now_ts + 500, "f": 0.95},  # future timestamp must be rejected
            {"t": 1000, "f": 0.9},
        ]
        # Extreme negative remaining_fraction must be rejected cleanly without NaN int crash
        hist, burn = agy_statusline._update_5h_history(raw_hist, {"remaining_fraction": -1e307}, now_ts)
        self.assertEqual(len(hist), 1)
        self.assertEqual(burn, {})

        # Non-dict bucket must not crash
        hist2, burn2 = agy_statusline._update_5h_history(raw_hist, ["invalid"], now_ts)
        self.assertEqual(len(hist2), 1)
        self.assertEqual(burn2, {})

        # Valid >= 600s drop triggers burn rate & ETA calculation
        hist3, burn3 = agy_statusline._update_5h_history(
            [{"t": 1000, "f": 0.9}],
            {"remaining_fraction": 0.4},
            2000,
        )
        self.assertEqual(len(hist3), 2)
        self.assertIn("eta_depletion_sec", burn3)
        self.assertGreater(burn3["burn_rate_pct_per_h"], 0)

        # Cycle reset (>= +0.15 jump) resets history to baseline
        hist4, burn4 = agy_statusline._update_5h_history(
            [{"t": 1000, "f": 0.4}],
            {"remaining_fraction": 0.9},
            2000,
        )
        self.assertEqual(len(hist4), 1)
        self.assertEqual(burn4, {})

        # History cap preserves baseline hist[0]
        long_hist = [{"t": 1000 + i * 10, "f": 0.9} for i in range(agy_statusline.MAX_HISTORY_POINTS)]
        hist5, _ = agy_statusline._update_5h_history(long_hist, {"remaining_fraction": 0.85}, 2000)
        self.assertEqual(len(hist5), agy_statusline.MAX_HISTORY_POINTS)
        self.assertEqual(hist5[0]["t"], 1000)

    def test_detect_width_handles_fractional_columns_and_huge_values(self):
        for bad in (0.5, 0.99, float("nan"), float("inf"), True, False, 10**310, -5, "120"):
            with mock.patch.dict(os.environ, {"COLUMNS": "132"}):
                w = agy_statusline.detect_width({"terminal_width": bad})
                self.assertEqual(w, 132)

        for bad_col in ("²", "1" * 5000, "0", "-10", "abc"):
            with mock.patch.dict(os.environ, {"COLUMNS": bad_col}):
                w = agy_statusline.detect_width({})
                self.assertIsInstance(w, int)
                self.assertGreater(w, 0)

        with mock.patch.dict(os.environ, {"COLUMNS": "99999999"}):
            self.assertEqual(agy_statusline.detect_width({}), 10000)


class PersistCacheTests(unittest.TestCase):
    def test_cache_persistence_corrupt_recovery_and_eta_render(self):
        with tempfile.TemporaryDirectory() as tmp_home:
            gem_dir = Path(tmp_home) / ".gemini"
            gem_dir.mkdir()
            cache_path = gem_dir / "agy_quota_cache.json"
            payload = {
                "terminal_width": 200,
                "model": {"display_name": "Gemini 4 Hydrogen (High)"},
                "context_window": {"total_input_tokens": 1000, "total_output_tokens": 0},
                "quota": {
                    "gemini-5h": {"remaining_fraction": 0.4, "reset_in_seconds": 3600},
                    "gemini-weekly": {"remaining_fraction": 0.5, "reset_in_seconds": agy_statusline.SEVEN_DAYS_SEC // 2},
                    "3p-5h": {"remaining_fraction": 1.0, "reset_in_seconds": 18000},
                    "3p-weekly": {"remaining_fraction": 0.5, "reset_in_seconds": agy_statusline.SEVEN_DAYS_SEC // 2},
                },
            }

            # 1. Corrupt cache JSON must recover cleanly on first CLI invocation
            cache_path.write_text("{corrupt", encoding="utf-8")
            proc_recover = run_cli(json.dumps(payload), home_dir=tmp_home)
            self.assertEqual(proc_recover.returncode, 0, proc_recover.stderr)
            recovered = json.loads(cache_path.read_text(encoding="utf-8"))
            self.assertEqual(recovered["source"], "statusline")
            self.assertEqual(len(recovered["history"]["gemini-5h"]), 1)

            # 2. Seed valid 15m-old history entry via CLI & verify burn ETA renders
            now_ts = int(os.path.getmtime(cache_path))
            cache_path.write_text(
                json.dumps({"history": {"gemini-5h": [{"t": now_ts - 900, "f": 0.9}], "3p-5h": []}}),
                encoding="utf-8",
            )
            proc = run_cli(json.dumps(payload), home_dir=tmp_home)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("~", strip_ansi(proc.stdout))
            saved = json.loads(cache_path.read_text(encoding="utf-8"))
            self.assertGreaterEqual(len(saved["history"]["gemini-5h"]), 2)
            self.assertFalse(list(gem_dir.glob("*.tmp*")))

    def test_no_cache_flag_creates_no_files(self):
        with tempfile.TemporaryDirectory() as tmp_home:
            env = os.environ.copy()
            env["HOME"] = tmp_home
            env["AGY_STATUSLINE_NO_CACHE"] = "1"
            proc = subprocess.run(
                [sys.executable, str(REPO_ROOT / "agy_statusline.py")],
                input=json.dumps({"quota": {"gemini-5h": {"remaining_fraction": 0.9, "reset_in_seconds": 3600}}}),
                text=True,
                capture_output=True,
                env=env,
                timeout=10,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertFalse((Path(tmp_home) / ".gemini").exists())


class CliAdversarialTests(unittest.TestCase):
    def _base_payload(self, wk_rem, wk_reset=None):
        if wk_reset is None:
            wk_reset = agy_statusline.SEVEN_DAYS_SEC // 2
        return {
            "terminal_width": 200,
            "model": {"display_name": "Gemini 4 Hydrogen (High)"},
            "context_window": {
                "total_input_tokens": 5000,
                "total_output_tokens": 1000,
                "context_window_size": 1048576,
                "used_percentage": 0.6,
            },
            "quota": {
                "gemini-5h": {"remaining_fraction": 0.9, "reset_in_seconds": 3600.5},
                "gemini-weekly": {"remaining_fraction": wk_rem, "reset_in_seconds": wk_reset},
                "3p-5h": {"remaining_fraction": 1.0, "reset_in_seconds": 18000},
                "3p-weekly": {"remaining_fraction": 0.5, "reset_in_seconds": wk_reset},
            },
        }

    def test_delta_formatting_colors_and_no_signed_zero(self):
        for rem in (0.496, 0.504):
            proc = run_cli(json.dumps(self._base_payload(rem)))
            self.assertEqual(proc.returncode, 0, proc.stderr)
            plain = strip_ansi(proc.stdout)
            self.assertIn("Δ0%", plain)
            self.assertNotIn("Δ-0%", plain)
            self.assertNotIn("Δ+0%", plain)
            self.assertIn("5h ▰▰▰▰▰▱ 90% (1h)", plain)
            self.assertIn("\033[38;5;46mΔ0%", proc.stdout)

        proc_ahead = run_cli(json.dumps(self._base_payload(0.65)))
        self.assertEqual(proc_ahead.returncode, 0, proc_ahead.stderr)
        self.assertIn("Δ+15%", strip_ansi(proc_ahead.stdout))
        self.assertIn("\033[38;5;46mΔ+15%", proc_ahead.stdout)

        proc_warn = run_cli(json.dumps(self._base_payload(0.45)))
        self.assertEqual(proc_warn.returncode, 0, proc_warn.stderr)
        self.assertIn("Δ-5%", strip_ansi(proc_warn.stdout))
        self.assertIn("\033[38;5;208mΔ-5%", proc_warn.stdout)

        proc_behind = run_cli(json.dumps(self._base_payload(0.40)))
        self.assertEqual(proc_behind.returncode, 0, proc_behind.stderr)
        self.assertIn("Δ-10%", strip_ansi(proc_behind.stdout))
        self.assertIn("\033[38;5;196mΔ-10%", proc_behind.stdout)

    def test_negative_zero_and_out_of_range_used_percentage(self):
        raw = (
            '{"terminal_width": 200, "model": {"display_name": "Gemini 4 Hydrogen (High)"}, '
            '"context_window": {"total_input_tokens": true, "total_output_tokens": 0, '
            '"context_window_size": 1000, "used_percentage": -0.0}, '
            '"quota": {"gemini-5h": {"remaining_fraction": -0.0, "reset_in_seconds": 3600}, '
            '"gemini-weekly": {"remaining_fraction": 0.5, "reset_in_seconds": 302400}}}'
        )
        proc = run_cli(raw)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        plain = strip_ansi(proc.stdout)
        self.assertNotIn("-0%", plain)
        self.assertNotIn("-0.0%", plain)
        self.assertIn("0.0% used", plain)

        for bad_pct in (-5, 150):
            p2 = self._base_payload(0.5)
            p2["context_window"]["used_percentage"] = bad_pct
            proc2 = run_cli(json.dumps(p2))
            self.assertEqual(proc2.returncode, 0, proc2.stderr)
            self.assertIn("0.6% used", strip_ansi(proc2.stdout))

    def test_non_finite_huge_ints_and_overflows_do_not_crash(self):
        huge_int = "1" + ("0" * 310)
        for raw_lit in ("NaN", "Infinity", "-Infinity", "1e500", "1e308", "-1e307", huge_int, "true"):
            raw_json = (
                '{"terminal_width": ' + raw_lit + ', '
                '"model": {"display_name": "Gemini 4 Hydrogen (High)"}, '
                '"context_window": {"total_input_tokens": ' + raw_lit + ', "total_output_tokens": ' + raw_lit + ', '
                '"context_window_size": 1e-308, "used_percentage": ' + raw_lit + '}, '
                '"quota": {"gemini-5h": {"remaining_fraction": ' + raw_lit + ', "reset_in_seconds": ' + raw_lit + '}, '
                '"gemini-weekly": {"remaining_fraction": ' + raw_lit + ', "reset_in_seconds": ' + raw_lit + '}}}'
            )
            proc = run_cli(raw_json)
            self.assertEqual(proc.returncode, 0, f"Crashed on {raw_lit}: {proc.stderr}")
            plain = strip_ansi(proc.stdout).strip()
            self.assertTrue(plain, f"Empty stdout on {raw_lit}")
            self.assertNotIn("inf", plain.lower(), f"Leaked inf in output on {raw_lit}: {plain}")
            self.assertNotIn("nan", plain.lower(), f"Leaked nan in output on {raw_lit}: {plain}")
            self.assertNotIn("e+", plain.lower(), f"Leaked scientific notation on {raw_lit}: {plain}")

    def test_empty_malformed_and_non_dict_json_stdin(self):
        for bad in ("", "not-json", "{", "null", "[]", "123"):
            proc = run_cli(bad)
            self.assertEqual(proc.returncode, 0, f"Crashed on {bad!r}: {proc.stderr}")
            self.assertIn("Tokens: --", strip_ansi(proc.stdout))

        for nested_bad in ('{"quota": [1]}', '{"quota": {"gemini-5h": "bad"}}', '{"context_window": [1]}', '{"model": "x"}'):
            proc = run_cli(nested_bad)
            self.assertEqual(proc.returncode, 0, f"Crashed on {nested_bad}: {proc.stderr}")
            self.assertTrue(strip_ansi(proc.stdout).strip())

    def test_helium_model_detection_and_themes(self):
        payload = self._base_payload(0.5)
        payload["model"] = {"id": "gemini-helium-high", "display_name": "Gemini Helium (High)"}
        payload["quota"] = {
            "helium-5h": {"remaining_fraction": 0.88, "reset_in_seconds": 3600},
            "helium-weekly": {"remaining_fraction": 0.5, "reset_in_seconds": agy_statusline.SEVEN_DAYS_SEC // 2},
            "3p-5h": {"remaining_fraction": 1.0, "reset_in_seconds": 18000},
            "3p-weekly": {"remaining_fraction": 0.5, "reset_in_seconds": agy_statusline.SEVEN_DAYS_SEC // 2},
        }
        for theme_name, theme_cfg in agy_statusline.THEMES.items():
            proc = run_cli(json.dumps(payload), theme=theme_name)
            self.assertEqual(proc.returncode, 0, f"Theme {theme_name} failed: {proc.stderr}")
            plain = strip_ansi(proc.stdout)
            expected_icon = theme_cfg["icons"]["Helium"]
            self.assertIn(f"{expected_icon} Helium", plain)
            self.assertIn("88%", plain)


if __name__ == "__main__":
    unittest.main()
