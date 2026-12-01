from datetime import date
from django.test import SimpleTestCase
from .management.commands.evaluate_research_v8 import V8, V14, V15, V16, windows, scenarios, streak


class ResearchV8Tests(SimpleTestCase):
    def test_disjoint_windows_include_last_day(self):
        self.assertEqual(list(windows(date(2026,1,1),date(2026,1,17),7)),
            [(date(2026,1,1),date(2026,1,7)),
             (date(2026,1,8),date(2026,1,14)),
             (date(2026,1,15),date(2026,1,17))])

    def test_one_factor_cost_scenarios(self):
        self.assertEqual(scenarios(False), [(42,1.5)])
        self.assertEqual(set(scenarios(True)),
            {(42,1.5),(30,1.5),(60,1.5),(80,1.5),(42,0.5),(42,1.0)})

    def test_losing_streak(self):
        self.assertEqual(streak([{"pnl":p} for p in (-1,-1,0,-1,1,-1,-1,-1)]),3)
        self.assertEqual(streak([]),0)

    def test_frozen_policies(self):
        self.assertEqual(len(V8),7)
        self.assertEqual(V8["m5_sell_both"]["confirm_timeframes"],["M15","H1"])
        self.assertEqual(V8["m5_buy_both"]["allowed_side"],"BUY")
        self.assertEqual(V8["m15_utc_06_24"]["entry_hours"],[6,24])


    def test_v14_is_a_one_factor_side_filter_suite(self):
        self.assertEqual(V14["sweep_baseline"], ("FAILED_BREAKOUT_SWEEP", 0.5, None))
        self.assertEqual(V14["sweep_buy_only"], ("FAILED_BREAKOUT_SWEEP", 0.5, "BUY"))
        self.assertEqual(V14["sweep_sell_only"], ("FAILED_BREAKOUT_SWEEP", 0.5, "SELL"))
        self.assertEqual({row[0] for row in V14.values()}, {"FAILED_BREAKOUT_SWEEP"})
        self.assertEqual({row[1] for row in V14.values()}, {0.5})

    def test_v15_is_a_fixed_one_factor_range_edge_suite(self):
        self.assertEqual(V15["range_baseline"], {})
        self.assertEqual(V15["range_lookback24"], {"lookback_bars": 24})
        self.assertEqual(V15["range_lookback48"], {"lookback_bars": 48})
        self.assertEqual(V15["range_one_touch"], {"minimum_boundary_touches": 1})
        self.assertEqual(V15["range_wick45"], {"minimum_rejection_wick_ratio": 0.45})
        self.assertEqual(V15["range_reentry10"], {"minimum_close_reentry_atr": 0.10})
        self.assertEqual(V15["range_edge30"], {"edge_buffer_atr": 0.30})
        self.assertEqual(len(V15), 7)


    def test_v16_is_a_baseline_vs_structural_detector_comparison(self):
        self.assertEqual(V16, {
            "range_baseline": False,
            "range_v16_structure": True,
        })
