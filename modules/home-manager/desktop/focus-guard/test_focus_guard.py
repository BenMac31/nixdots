#!/usr/bin/env python3
"""Unit tests for focus_guard policy evaluation and schedule windows."""

from datetime import datetime
import unittest
from zoneinfo import ZoneInfo

import focus_guard as fg

PT = ZoneInfo("America/Los_Angeles")


class FocusGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = fg.Config()

    def test_t3code_always_allowed_in_every_mode(self) -> None:
        for mode in ("normal", "reading", "outbound", "ci", "pin", "comms"):
            allowed, action, _ = fg.evaluate_window(
                mode=mode,
                win_class="com.t3tools.T3Code",
                title="graphide (local) / Daily Schedule",
                address="0x1111",
                pinned_address="0x9999",
                pinned_class="kitty",
                comms_gated=True,
                storm_active=True,
            )
            self.assertTrue(allowed, f"T3Code must be allowed in {mode}")
            self.assertEqual(action, "allow")

    def test_signal_quarantined_proton_always_allowed(self) -> None:
        for cls in ("signal", "com.slack.Slack"):
            allowed, action, _ = fg.evaluate_window(
                mode="normal", win_class=cls, title="Signal (24)", address="0x2", comms_gated=True
            )
            self.assertFalse(allowed)
            self.assertEqual(action, "quarantine")

            # Live voice call overrides quarantine.
            allowed_call, _, _ = fg.evaluate_window(
                mode="outbound", win_class=cls, title="Signal (24)", address="0x2", comms_gated=True, call_active=True
            )
            self.assertTrue(allowed_call)

            # Timed comms pass allows Signal/Slack.
            allowed_pass, _, _ = fg.evaluate_window(
                mode="comms", win_class=cls, title="Signal (24)", address="0x2", comms_gated=True
            )
            self.assertTrue(allowed_pass)

        # Proton Mail stays allowed so meeting links are never blocked.
        ok_proton, _, _ = fg.evaluate_window(
            mode="normal", win_class="proton-mail", title="Proton Mail", address="0x2b", comms_gated=True
        )
        self.assertTrue(ok_proton)

    def test_outbound_blocks_entertainment_allows_research_and_browser_t3_switching(self) -> None:
        for bad_title in (
            "Amazon.com : Bar Cart — LibreWolf",
            "Wide Putin Gif - Brave Search — LibreWolf",
            "YouTube — LibreWolf",
        ):
            allowed, action, _ = fg.evaluate_window(
                mode="outbound", win_class="librewolf", title=bad_title, address="0x3"
            )
            self.assertFalse(allowed, f"expected blocked: {bad_title}")
            self.assertEqual(action, "bounce")

        # Browser <-> T3Code research stays allowed even during outbound or switch storm!
        for ok_title in (
            "Comms Hub — LibreWolf",
            "fal.ai — LibreWolf",
            "(1) batuhan the fal guy (@isidentical) / X — LibreWolf",
            "Conduct AI (Stealth) — Mutual Connections | Bookface — LibreWolf",
        ):
            allowed, _, _ = fg.evaluate_window(
                mode="outbound", win_class="librewolf", title=ok_title, address="0x3"
            )
            self.assertTrue(allowed, f"expected allowed in outbound: {ok_title}")
            allowed_storm, _, _ = fg.evaluate_window(
                mode="normal", win_class="librewolf", title=ok_title, address="0x3",
                pinned_address="0x1111", storm_active=True,
            )
            self.assertTrue(allowed_storm, f"expected allowed during storm: {ok_title}")

    def test_ci_mode_blocks_bookface_and_allows_dev_docs_and_kitty(self) -> None:
        allowed_k, _, _ = fg.evaluate_window(mode="ci", win_class="kitty", title="graphide-ci-base", address="0x4")
        self.assertTrue(allowed_k)

        allowed_gh, _, _ = fg.evaluate_window(
            mode="ci", win_class="librewolf", title="GraphideHQ/graphide-ci-base · GitHub — LibreWolf", address="0x5"
        )
        self.assertTrue(allowed_gh)

        allowed_bf, action, _ = fg.evaluate_window(
            mode="ci", win_class="librewolf", title="Founder Sales | Bookface — LibreWolf", address="0x5"
        )
        self.assertFalse(allowed_bf)
        self.assertEqual(action, "bounce")

    def test_reading_mode_blocks_work_tabs_and_kitty_allows_books_and_articles(self) -> None:
        allowed_book, _, _ = fg.evaluate_window(
            mode="reading", win_class="calibre-ebook-viewer", title="High Output Management", address="0x6"
        )
        self.assertTrue(allowed_book)

        allowed_art, _, _ = fg.evaluate_window(
            mode="reading", win_class="librewolf", title="Maker's Schedule, Manager's Schedule — LibreWolf", address="0x7"
        )
        self.assertTrue(allowed_art)

        allowed_bf, _, _ = fg.evaluate_window(
            mode="reading", win_class="librewolf", title="Low Volume High Conversion Outbound Email | Bookface", address="0x7"
        )
        self.assertFalse(allowed_bf)

        allowed_k, _, _ = fg.evaluate_window(mode="reading", win_class="kitty", title="zsh", address="0x8")
        self.assertFalse(allowed_k)

    def test_pin_mode_only_allows_pinned_and_t3code(self) -> None:
        ok_pin, _, _ = fg.evaluate_window(
            mode="pin", win_class="kitty", title="ci", address="0xabc", pinned_address="0xabc", pinned_class="kitty"
        )
        self.assertTrue(ok_pin)

        bad_other, action, _ = fg.evaluate_window(
            mode="pin", win_class="librewolf", title="anything", address="0xdef", pinned_address="0xabc", pinned_class="kitty"
        )
        self.assertFalse(bad_other)
        self.assertEqual(action, "bounce")

    def test_workday_comms_gate_schedule(self) -> None:
        # Monday Dec 7, 2026
        self.assertTrue(fg.is_workday_comms_gated(datetime(2026, 12, 7, 10, 0, tzinfo=PT), self.cfg))
        self.assertFalse(fg.is_workday_comms_gated(datetime(2026, 12, 7, 11, 50, tzinfo=PT), self.cfg))
        self.assertTrue(fg.is_workday_comms_gated(datetime(2026, 12, 7, 14, 0, tzinfo=PT), self.cfg))
        self.assertFalse(fg.is_workday_comms_gated(datetime(2026, 12, 7, 16, 20, tzinfo=PT), self.cfg))
        self.assertFalse(fg.is_workday_comms_gated(datetime(2026, 12, 7, 19, 0, tzinfo=PT), self.cfg))
        # Sunday Dec 6, 2026
        self.assertFalse(fg.is_workday_comms_gated(datetime(2026, 12, 6, 14, 0, tzinfo=PT), self.cfg))


if __name__ == "__main__":
    unittest.main()
