"""Run with the singing environment's Python. No models, network, or GPU required."""

import unittest
from pathlib import Path
from unittest.mock import patch

try:
    import numpy as np
    from tools.cover_engine import voice
except ModuleNotFoundError as exc:
    if exc.name not in {"numpy", "soundfile", "scipy"}:
        raise
    voice = None


def _tone(seconds, amplitude=.25):
    time = np.arange(round(seconds * voice.RATE)) / voice.RATE
    return (amplitude * np.sin(2 * np.pi * 330 * time)).astype(np.float32)


@unittest.skipIf(voice is None, "请在独立的本地歌声环境中运行。")
class PitchTests(unittest.TestCase):
    def test_glitch_in_a_long_note(self):
        note = (439 + 4 * np.sin(np.arange(180) * .35)).astype(np.float32)
        original = note.copy()
        note[22:32] = 322
        note[80:112] *= 2
        result = voice.correct_f0(note)
        self.assertEqual(note[24], 322)
        self.assertTrue(np.all(np.abs(result - original) < 10))
        np.testing.assert_array_equal(result[32:80], original[32:80])

    def test_keep_vibrato_slides_rest_and_melody_changes(self):
        notes = np.r_[np.full(24, 220), 220 + 6 * np.sin(np.arange(40) / 3),
                      np.linspace(220, 440, 40), np.full(10, 440), 0, 0,
                      np.full(24, 440), np.full(18, 330), np.full(30, 440)]
        notes = notes.astype(np.float32)
        np.testing.assert_array_equal(voice.correct_f0(notes), notes)

    def test_dont_bridge_a_breath(self):
        notes = np.r_[np.full(30, 440), np.zeros(3), np.full(30, 440)]
        np.testing.assert_array_equal(voice.correct_f0(notes), notes)

    def test_isolated_glitch_vs_deliberate_change_of_note(self):
        notes = np.r_[np.full(20, 294), 265, np.full(25, 294), np.full(8, 265),
                      np.full(20, 294)].astype(np.float32)
        corrected = voice.correct_f0(notes)
        self.assertAlmostEqual(corrected[20], 294, delta=.01)
        np.testing.assert_array_equal(corrected[21:], notes[21:])


@unittest.skipIf(voice is None, "请在独立的本地歌声环境中运行。")
class SingerTests(unittest.TestCase):
    def setUp(self):
        self.singer = voice.Singer(Path("not-a-real-run"), "cpu")
        self.events = []

    def progress(self, done, total):
        self.events.append((done, total))

    def test_blank_track_skips_model(self):
        silent = np.zeros(voice.RATE * 4, np.float32)
        for audio in (silent, silent[:0]):
            np.testing.assert_array_equal(self.singer.sing(audio, self.progress), audio)
        self.assertEqual(self.events, [(0, 0), (0, 0)])

    def test_fixed_windows_same_length_and_gain_across_boundaries(self):
        song = _tone(29.127)
        calls = []

        def fake_render(window, seed, end):
            calls.append(seed)
            self.assertEqual(window.shape, (voice.WINDOW,))
            self.assertEqual(window.dtype, np.float32)
            return window * (1 if seed % 2 else .2), voice.WINDOW

        with patch.object(voice, "_load_model", return_value=fake_render) as load:
            out = self.singer.sing(song, self.progress, seed=41)
            self.assertEqual(self.events, [(0, 3), (1, 3), (2, 3), (3, 3)])
            self.singer.sing(song[:voice.RATE], self.progress, seed=65)
            load.assert_called_once_with(self.singer.run, self.singer.device, 15,
                                         timings=self.singer.timings)
        self.assertEqual(calls, [41, 42, 43, 65])
        self.assertEqual(out.shape, song.shape)
        self.assertEqual(out.dtype, np.float32)
        self.assertGreater(np.corrcoef(out, song)[0, 1], .999)
        for start, stop in voice.plan_windows(song):
            self.assertLessEqual(stop - start, 14 * voice.RATE)
            if start:
                region = slice(start - 2048, start + 2048)
                ratio = np.std(out[region]) / np.std(song[region])
                self.assertAlmostEqual(ratio, 1, delta=.04)

    def test_preserve_time_in_sparse_harmony(self):
        song = np.zeros(voice.RATE * 42 + 13, np.float32)
        song[voice.RATE:2 * voice.RATE] = _tone(1)
        song[-voice.RATE:] = _tone(1)
        self.singer._render = lambda x, seed, end: (x, voice.WINDOW)
        out = self.singer.sing(song, self.progress)
        self.assertEqual(self.events, [(0, 2), (1, 2), (2, 2)])
        self.assertEqual(len(out), len(song))
        self.assertFalse(out[3 * voice.RATE:-voice.RATE * 2].any())
        self.assertGreater(np.std(out[-voice.RATE:]), .12)
        self.assertGreater(np.std(out[voice.RATE:2 * voice.RATE]), .12)

    def test_silence_gate_suppresses_spurious_sound(self):
        song = np.r_[_tone(2), np.zeros(voice.RATE), _tone(2)]
        self.singer._render = lambda x, seed, end: (x + .03, voice.WINDOW)
        out = self.singer.sing(song, self.progress)
        self.assertFalse(out[round(2.3 * voice.RATE):round(2.7 * voice.RATE)].any())

    def test_bad_inputs_and_incomplete_output(self):
        for invalid in (np.zeros((25, 2)), np.array([np.nan])):
            with self.assertRaises(ValueError):
                self.singer.sing(invalid, self.progress)
        self.singer._render = lambda x, seed, end: (x[:-2048], voice.WINDOW)
        with self.assertRaises(RuntimeError):
            self.singer.sing(_tone(1), self.progress)

    def test_only_shortens_unused_vocoder_tail_and_keeps_context(self):
        config = dict(resblock="1", upsample_rates=[8, 4, 2, 2, 2, 2],
                      upsample_kernel_sizes=[16, 8, 4, 4, 4, 4],
                      resblock_kernel_sizes=[3, 7, 11], resblock_dilation_sizes=[[1, 3, 5]] * 3)
        for end, n in ((384 * 512, 448), (384 * 512 + 1, 896), (832 * 512, 896),
                       (832 * 512 + 1, 1344), (voice.WINDOW - 5, 1344)):
            self.assertEqual(voice._decode_frames(end, config), n)
        self.assertEqual(voice._decode_frames(512, None), 1344)
        self.assertEqual(voice._decode_frames(512, config | {"resblock": "2"}), 1344)

        def render(x, seed, end):
            n = voice._decode_frames(end, config) * voice.HOP
            return x[:n], n
        self.singer._render = render
        song = _tone(21)
        out = self.singer.sing(song, self.progress)
        self.assertEqual(len(out), len(song))
        self.assertGreater(np.corrcoef(song, out)[0, 1], .999)
        self.singer._render = lambda x, seed, end: (x[:end-1], end)
        with self.assertRaises(RuntimeError):
            self.singer.sing(_tone(1), self.progress)

    def test_interrupted_callback_stops_before_loading(self):
        def cancel(done, total):
            raise InterruptedError()

        with self.assertRaises(InterruptedError):
            self.singer.sing(_tone(1), cancel)
        self.assertIsNone(self.singer._render)
