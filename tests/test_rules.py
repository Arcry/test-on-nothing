"""The old rule and the new one on hand-made windows."""
import unittest

import new_rule
import old_rule


def task(cost=1.0, fix=0, q=0, inc=0, link=""):
    return {"cost": cost, "fix_rounds": fix, "questions": q, "incident": inc,
            "incident_from_change": link}


base = [task() for _ in range(10)]


def old(window):
    return old_rule.verdict("cost", -0.5, base, window)


def new(window):
    return new_rule.verdict("cost", -0.5, base, window)


class OldRule(unittest.TestCase):
    def test_any_incident_rolls_back(self):
        self.assertEqual(old([task(inc=1, link="no")] + [task()] * 4), "ROLL BACK (incident)")

    def test_cost_limit(self):
        self.assertEqual(old([task(cost=1.3)] * 5), "ROLL BACK (guard: cost)")


class NewRule(unittest.TestCase):
    def test_one_heavy_task_is_capped(self):
        window = [task(fix=7)] + [task()] * 4
        self.assertEqual(old(window), "ROLL BACK (guard: fix_rounds)")
        self.assertFalse(new(window).startswith("ROLL BACK"))

    def test_linked_incident(self):
        self.assertEqual(new([task(inc=1, link="yes")] + [task()] * 4), "ROLL BACK (incident)")

    def test_linked_incident_comes_before_guards(self):
        window = [task(inc=1, link="yes", cost=2.1)] + [task(cost=2.1)] * 4
        self.assertEqual(new(window), "ROLL BACK (incident)")

    def test_cap_is_exactly_three(self):
        window = [task(fix=7), task(fix=2)] + [task()] * 3  # (3 + 2) / 5 is exactly the limit
        self.assertFalse(new(window).startswith("ROLL BACK"))
        self.assertEqual(new([task(fix=7)] * 2 + [task()] * 3), "ROLL BACK (guard: fix_rounds)")

    def test_unrelated_incident(self):
        self.assertEqual(new([task(inc=1, link="no")] + [task()] * 4), "TARGET MISSED (+0%)")

    def test_unreviewed_incident(self):
        self.assertEqual(new([task(inc=1)] + [task()] * 4), "REVIEW INCIDENT")

    def test_guard_comes_before_review(self):
        window = [task(inc=1, cost=2.1)] + [task(cost=2.1)] * 4
        self.assertEqual(new(window), "ROLL BACK (guard: cost)")

    def test_cost_limit(self):
        self.assertEqual(new([task(cost=2.0)] * 5), "TARGET MISSED (+100%)")
        self.assertEqual(new([task(cost=2.1)] * 5), "ROLL BACK (guard: cost)")

    def test_target_reached(self):
        self.assertEqual(new([task(cost=0.4)] * 5), "ACCEPT")


class FewTasks(unittest.TestCase):
    def test_guards_wait(self):
        window = [task(cost=5.0)] * 2
        self.assertFalse(old(window).startswith("ROLL BACK"))
        self.assertFalse(new(window).startswith("ROLL BACK"))


if __name__ == "__main__":
    unittest.main()
