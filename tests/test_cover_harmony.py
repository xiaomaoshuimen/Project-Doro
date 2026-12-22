"""测试只合成虚构的两条旋律，不读取本地歌曲或加载模型。"""

import json
import unittest

try:
    import numpy as np
    from tools.cover_engine.harmony import RATE, separate
except ModuleNotFoundError as exc:
    if exc.name not in {"numpy", "scipy"}:
        raise
    raise unittest.SkipTest("请在独立的本地歌声环境中运行。") from exc


def _chorus(repeated=True, layered=True):
    # 第二遍原声向一侧偏移，另有一条独立的中置高声部。
    t = np.arange(6 * RATE) / RATE
    f = 220 + 18 * t + 27 * np.sin(5 * t) + 5 * np.sin(42 * t)
    g = 386 + 13 * t + 24 * np.cos(8 * t) + 4 * np.cos(36 * t)
    a = np.cumsum(f * 2 * np.pi / RATE)
    b = np.cumsum(g * 2 * np.pi / RATE)
    low = .12 * (np.sin(a) + .25 * np.sin(2*a) + .16 * np.sin(3*a)) * (.8 + .12 * np.sin(11*t))
    high = .12 * (np.sin(b) + .30 * np.sin(2*b) + .10 * np.sin(3*b))
    high[(t < 1) | (t > 5)] = 0
    rng = np.random.default_rng(25)
    vocal = np.zeros((16 * RATE, 2), np.float32)
    band = np.zeros((16 * RATE, 1), np.float32)
    intro, chorus = slice(RATE, 7 * RATE), slice(9 * RATE, 15 * RATE)
    band[intro] = band[chorus] = rng.normal(0, .03, (6 * RATE, 1))
    vocal[intro] = low[:, None]
    vocal[chorus] = low[:, None] * [.8, .4] if repeated else rng.normal(0, .09, (6 * RATE, 2))
    if layered:
        vocal[chorus] += high[:, None]
    return vocal, band, low, high


class HarmonyTests(unittest.TestCase):
    def test_extract_layers_and_align_to_original_timeline(self):
        vocal, band, low, high = _chorus()
        vocal.setflags(write=False)
        band.setflags(write=False)
        result = separate(vocal, band)
        self.assertEqual(result.info["mode"], "layered")
        json.dumps(result.info, allow_nan=False)
        self.assertEqual(len(result.info["regions"]), 1)
        self.assertAlmostEqual(result.info["regions"][0]["offset"], 8, delta=.001)
        for track in (result.melody, result.harmony, result.amount):
            self.assertEqual(track.shape, (len(vocal),))
            self.assertEqual(track.dtype, np.float32)
            self.assertTrue(np.isfinite(track).all())
        self.assertGreater(result.amount.max(), .1)
        self.assertLessEqual(result.amount.max(), .7)
        self.assertGreaterEqual(result.amount.min(), 0.)
        earlier = slice(0, 8 * RATE)
        np.testing.assert_array_equal(result.melody[earlier], vocal[earlier].mean(1))
        self.assertFalse(result.amount[earlier].any())
        self.assertFalse(result.harmony[earlier].any())
        shared = slice(10 * RATE, 14 * RATE)
        for actual, expected in [(result.melody, low), (result.harmony, high)]:
            self.assertGreater(np.corrcoef(actual[shared], expected[RATE:5*RATE])[0, 1], .96)

    def test_repeated_music_or_repeated_solo_alone_is_insufficient(self):
        for repeated, layered in ((False, True), (True, False)):
            with self.subTest(repeated=repeated, layered=layered):
                vocal, band, _, _ = _chorus(repeated, layered)
                result = separate(vocal, band)
                self.assertIsNone(result.harmony)
                self.assertIsNone(result.amount)
                np.testing.assert_array_equal(result.melody, vocal.mean(1))

    def test_mono_dual_mono_empty_silence_and_antiphase(self):
        vocal = np.sin(np.arange(RATE) * .021).astype(np.float32)
        cases = (vocal, vocal[:, None], np.column_stack((vocal, vocal)),
                 np.column_stack((vocal, -vocal)), vocal[:0], np.zeros((11 * RATE, 2), np.float32))
        for data in cases:
            with self.subTest(shape=data.shape):
                result = separate(data, np.zeros_like(data))
                np.testing.assert_array_equal(result.melody, data if data.ndim == 1 else data[:, 0])
                self.assertIsNone(result.harmony)
                self.assertIsNone(result.amount)

    def test_invalid_audio_is_rejected(self):
        for data in (np.zeros((9, 3)), np.zeros(8), np.full(9, np.nan), np.array(1.)):
            with self.assertRaises(ValueError):
                separate(data, np.zeros(9))
