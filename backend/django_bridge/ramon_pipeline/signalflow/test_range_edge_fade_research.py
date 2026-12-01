from django.test import SimpleTestCase

from ramon_pipeline.signalflow.range_edge_fade_research import (
    _distinct_touch_count, detect_range_edge_fade_v16,
)


class RangeEdgeFadeV16DetectorTests(SimpleTestCase):
    def config(self):
        return {
            "lookback_bars": 12,
            "minimum_range_width_atr": 2.0,
            "maximum_range_width_atr": 12.0,
            "boundary_touch_tolerance_atr": 0.15,
            "minimum_boundary_touches": 2,
            "minimum_rejection_wick_ratio": 0.30,
            "minimum_close_reentry_atr": 0.05,
            "maximum_sell_close_location": 0.45,
            "minimum_buy_close_location": 0.55,
            "edge_buffer_atr": 0.30,
            "touch_separation_bars": 2,
            "maximum_directional_efficiency": 0.35,
            "breakout_tolerance_atr": 0.10,
        }

    def test_adjacent_touch_candles_are_one_reaction_episode(self):
        self.assertEqual(
            _distinct_touch_count([10, 10.02, 10.01, 9.5, 10.03], 10, 0.1,
                                  upper=True, separation_bars=2),
            2,
        )

    def test_sell_rejection_requires_balanced_range_and_separated_touches(self):
        highs = [110, 108, 110, 108, 110, 108, 110, 108, 110, 108, 110, 108, 110]
        lows  = [100, 102, 100, 102, 100, 102, 100, 102, 100, 102, 100, 102, 106]
        closes= [105, 105, 105, 105, 105, 105, 105, 105, 105, 105, 105, 105, 107]
        opens = [105] * 12 + [108.5]
        times = [900 * i for i in range(13)]
        result = detect_range_edge_fade_v16(times, opens, highs, lows, closes, 2.0, self.config())
        self.assertIsNotNone(result)
        self.assertEqual(result["side"], "SELL")
        self.assertEqual(result["research_variant"], "V16_DISTINCT_TOUCH_EFFICIENCY")
        self.assertGreaterEqual(result["boundary_touches"]["upper"], 2)
        self.assertGreaterEqual(result["boundary_touches"]["lower"], 2)

    def test_prior_close_outside_range_invalidates_fade(self):
        cfg = self.config()
        highs = [110, 108, 110, 108, 110, 108, 110, 108, 110, 108, 110, 108, 110]
        lows  = [100, 102, 100, 102, 100, 102, 100, 102, 100, 102, 100, 102, 106]
        closes= [111, 105, 105, 105, 105, 105, 105, 105, 105, 105, 105, 105, 107]
        opens = [105] * 13
        times = [900 * i for i in range(13)]
        self.assertIsNone(detect_range_edge_fade_v16(times, opens, highs, lows, closes, 2.0, cfg))

    def test_directional_prior_path_is_not_accepted_as_a_range(self):
        cfg = self.config()
        highs = [110] * 12 + [110]
        lows = [100] * 12 + [106]
        closes = [100 + i * 0.8 for i in range(12)] + [107]
        opens = [100] * 13
        times = [900 * i for i in range(13)]
        self.assertIsNone(detect_range_edge_fade_v16(times, opens, highs, lows, closes, 2.0, cfg))

    def test_invalid_or_incomplete_inputs_fail_closed(self):
        self.assertIsNone(detect_range_edge_fade_v16([], [], [], [], [], 2.0, self.config()))
