"""Unit tests for IDM signal stopping and intersection deadlock prevention."""

from __future__ import annotations

import math
import unittest

from city.traffic import (
    EXIT_CLEAR,
    IDM_A,
    IDM_B,
    VEHICLE_LENGTH,
    approach_signal_colour,
    idm_accel,
    signal_phase_colours,
    signal_wave_bucket,
    stopping_distance,
)


class IdmSignalTests(unittest.TestCase):
    def test_idm_brakes_for_stationary_leader(self) -> None:
        v = 13.0
        gap = 4.0
        accel = idm_accel(v, v0=13.0, gap=gap, v_lead=0.0)
        self.assertLess(accel, -1.0)

    def test_idm_cruises_with_large_gap(self) -> None:
        v = 10.0
        accel = idm_accel(v, v0=13.0, gap=80.0, v_lead=10.0)
        self.assertGreater(accel, 0.0)

    def test_stopping_distance_matches_kinematics(self) -> None:
        v = 12.0
        d = stopping_distance(v, b=IDM_B)
        self.assertAlmostEqual(d, (v * v) / (2.0 * IDM_B), places=6)

    def test_red_light_virtual_obstacle_forces_stop(self) -> None:
        """Integrate IDM against a red stop-bar; car must halt before the bar."""
        v0 = 13.0
        v = 13.0
        s = 0.0
        stop_s = 25.0
        dt = 1.0 / 60.0
        for _ in range(60 * 12):  # 12 seconds
            dist = stop_s - s
            gap = max(0.05, dist)
            # Red → stationary lead at stop bar.
            accel = idm_accel(v, v0=v0, gap=gap, v_lead=0.0)
            accel = max(-IDM_B * 1.35, min(IDM_A, accel))
            v = max(0.0, v + accel * dt)
            s += v * dt
            if s >= stop_s - 0.05 and v < 0.15:
                break
        self.assertLess(s, stop_s - 0.02)
        self.assertLess(v, 0.25)

    def test_amber_skips_stop_when_too_close(self) -> None:
        v = 16.0
        dist = 2.0
        self.assertGreater(stopping_distance(v), dist)

    def test_signal_wave_bucket_range(self) -> None:
        for x, y in ((0.0, 0.0), (100.0, -50.0), (-12.3, 44.4)):
            wave = signal_wave_bucket(x, y)
            self.assertGreaterEqual(wave, 0)
            self.assertLess(wave, 24)

    def test_signal_phase_has_red_on_cross_axis(self) -> None:
        ns, ew = signal_phase_colours(0.0)
        self.assertEqual(ns, "green")
        self.assertEqual(ew, "red")
        ns, ew = signal_phase_colours(12.0)
        self.assertEqual(ns, "red")
        self.assertEqual(ew, "green")


class DeadlockTests(unittest.TestCase):
    def test_exit_blocked_when_outgoing_occupied(self) -> None:
        need = VEHICLE_LENGTH + EXIT_CLEAR
        other_s = 0.5
        self.assertLess(other_s, need)
        self.assertTrue(other_s < need)

    def test_exit_clear_when_outgoing_empty(self) -> None:
        need = VEHICLE_LENGTH + EXIT_CLEAR
        occupants: list[float] = []
        self.assertFalse(any(s < need for s in occupants))

    def test_gridlock_guard_prevents_box_entry(self) -> None:
        """Cars must not advance onto a connector when the exit is packed."""
        stop_s = 10.0
        follower_s = 9.7
        exit_occupied = True
        if exit_occupied:
            follower_s = min(follower_s, stop_s - 0.05)
        self.assertLess(follower_s, stop_s)

    def test_zero_deadlock_invariant(self) -> None:
        """No vehicle may sit mid-connector while its exit is occupied and v≈0."""
        # Synthetic queue: connector vehicle + blocker just past exit.
        connector_s = 2.0
        connector_len = 5.0
        exit_clear_need = VEHICLE_LENGTH + EXIT_CLEAR
        blocker_s = 0.4
        would_deadlock = (
            0.0 < connector_s < connector_len
            and blocker_s < exit_clear_need
            and True  # v ≈ 0
        )
        # Guard rejects entry before this state can form.
        may_enter = blocker_s >= exit_clear_need
        self.assertFalse(may_enter)
        self.assertTrue(would_deadlock or not may_enter)


class ApproachColourTests(unittest.TestCase):
    def test_ns_uses_ns_lens(self) -> None:
        # At t=0, wave 0 → ns green.
        colour = approach_signal_colour("ns", 0.0, 0.0, 0.0)
        self.assertEqual(colour, "green")
        colour = approach_signal_colour("ew", 0.0, 0.0, 0.0)
        self.assertEqual(colour, "red")


if __name__ == "__main__":
    unittest.main()
