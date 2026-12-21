"""The transcription worker. The speech engine itself is a fake: it needs a model
of 1.6 GB. What it is asked for, and what is made of its answer, is real."""

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import weakref
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import patch

from small_models import put_model, use_small_models
from slidelogue import transcriber
from slidelogue.notes import parse_srt
from slidelogue.pipeline import PipelineError, PipelineOptions, PipelineRunner
from slidelogue.transcriber import (
    Line,
    Segment,
    Word,
    carry_prompt,
    in_order,
    join_segments,
    split_lines,
    timed_words,
    to_srt,
    went_wrong,
    worker_command,
)


def words(*texts: str, each: float = 0.5) -> list[Word]:
    return [Word(i * each, (i + 1) * each, text) for i, text in enumerate(texts)]


class SplitLinesTests(TestCase):
    def test_a_line_ends_at_punctuation_once_it_is_long_enough(self) -> None:
        lines = split_lines(words("好，", "我们", "来", "看", "一下，", "这个", "单词。"))
        self.assertEqual([line.text for line in lines], ["好，我们来看一下，", "这个单词。"])
        self.assertEqual((lines[0].start, lines[0].end), (0, 2.5))

    def test_without_punctuation_no_line_runs_on_for_half_a_minute(self) -> None:
        lines = split_lines(words(*["词"] * 60))
        self.assertEqual("".join(line.text for line in lines), "词" * 60)
        self.assertLessEqual(max(line.end - line.start for line in lines), 8.5)

    def test_a_number_is_never_cut_in_two(self) -> None:
        lines = split_lines(words("大概", "是", "放大", "了", "3.", "5", "倍。", each=1))
        self.assertEqual([line.text for line in lines], ["大概是放大了3.5倍。"])

    def test_english_words_keep_their_spaces(self) -> None:
        lines = split_lines(words(" So", " prices", " fall,", " and", " people", " buy.", each=1))
        self.assertEqual([line.text for line in lines], ["So prices fall,", "and people buy."])

    def test_a_short_sentence_takes_none_of_the_next(self) -> None:
        lines = split_lines(words(" It", " grows.", " Third,", " if", " you", " work,", " more."))
        self.assertEqual([line.text for line in lines],
                         ["It grows.", "Third, if you work,", "more."])

    def test_an_abbreviation_is_no_end_of_a_sentence(self) -> None:
        lines = split_lines(words(" like", " U.S.", " colleges.", " Fine."))
        self.assertEqual([line.text for line in lines], ["like U.S. colleges.", "Fine."])
        for said in ((" talk", " to", " Dr.", " Smith", " today."),
                     (" John", " F.", " Kennedy", " said."),
                     (" Tea", " vs.", " Coffee.")):
            self.assertEqual(len(split_lines(words(*said))), 1, said)

    def test_an_abbreviation_is_no_end_however_long_the_line(self) -> None:
        lines = split_lines(words(" Many", " students", " like", " U.S.", " colleges.", each=0.6))
        self.assertEqual([line.text for line in lines], ["Many students like U.S. colleges."])

    def test_a_sentence_may_end_on_a_letter(self) -> None:
        lines = split_lines(words(" The", " answer", " is", " B.", " Next,"))
        self.assertEqual([line.text for line in lines], ["The answer is B.", "Next,"])

    def test_other_punctuation_after_an_abbreviation_still_counts(self) -> None:
        lines = split_lines(words(" Made", " in", " the", " U.S.?", " No."))
        self.assertEqual([line.text for line in lines], ["Made in the U.S.?", "No."])
        lines = split_lines(words(" Prices", " in", " the", " U.S.,", " and", " here.", each=0.6))
        self.assertEqual([line.text for line in lines], ["Prices in the U.S.,", "and here."])

    def test_trailing_off_is_no_end_of_a_sentence(self) -> None:
        lines = split_lines(words(" So", " um...", " we", " read", " everything."))
        self.assertEqual([line.text for line in lines], ["So um... we read everything."])
        self.assertEqual(len(split_lines(words("然后……", "我们", "走了。"))), 1)

    def test_a_sentence_may_end_on_a_number(self) -> None:
        lines = split_lines(words(" It", " comes", " to", " 5.75%.", " Next,"))
        self.assertEqual([line.text for line in lines], ["It comes to 5.75%.", "Next,"])

    def test_a_sentence_ends_inside_a_quote_or_a_bracket(self) -> None:
        lines = split_lines(words("他说：“不行。”", "然后", "我们", "看。"))
        self.assertEqual([line.text for line in lines], ["他说：“不行。”", "然后我们看。"])
        lines = split_lines(words(" Buy", " books.\"", " Then", " read."))
        self.assertEqual([line.text for line in lines], ["Buy books.\"", "Then read."])

    def test_a_closing_quote_stays_with_what_it_closes(self) -> None:
        lines = split_lines(words("「好。", "」", "然后", "看。"))
        self.assertEqual([line.text for line in lines], ["「好。」", "然后看。"])

    def test_a_line_ends_where_nothing_is_said_for_a_while(self) -> None:
        said = [Word(0, 0.5, " Look"), Word(0.5, 1, " here"),
                Word(3, 3.5, " and"), Word(3.5, 4, " there")]
        self.assertEqual([line.text for line in split_lines(said)], ["Look here", "and there"])

    def test_a_short_pause_does_not_end_a_line(self) -> None:
        said = [Word(0, 0.5, " Look"), Word(0.5, 1, " here"),
                Word(2.9, 3.5, " and"), Word(3.5, 4, " there.")]
        self.assertEqual([line.text for line in split_lines(said)], ["Look here and there."])

    def test_broken_characters_are_left_out(self) -> None:
        self.assertEqual(split_lines(words("好\ufffd", "的。"))[0].text, "好的。")

    def test_nothing_said_gives_no_lines(self) -> None:
        self.assertEqual(split_lines([]), [])
        self.assertEqual(split_lines(words(" ", " ")), [])

    def test_a_line_starts_at_every_cut_it_is_given(self) -> None:
        lines = split_lines(words(" 3.", "5", " and", " so"), cuts={1, 3})
        self.assertEqual([line.text for line in lines], ["3.", "5 and", "so"])


def segment(start: float, end: float, text: str) -> Segment:
    pieces = text.split(" ")[1:] if text.startswith(" ") else list(text)
    each = (end - start) / len(pieces)
    return Segment(start, end, text, [
        Word(start + i * each, start + (i + 1) * each, f" {piece}" if text.startswith(" ") else piece)
        for i, piece in enumerate(pieces)])


class JoinSegmentsTests(TestCase):
    def test_a_sentence_runs_on_across_an_edge(self) -> None:
        said, cuts = join_segments([segment(0, 3, " Hi. If you were in"),
                                    segment(3, 5, " 2009, it started.")])
        self.assertEqual(cuts, set())
        self.assertEqual([line.text for line in split_lines(said, cuts)],
                         ["Hi.", "If you were in 2009,", "it started."])

    def test_a_silence_between_segments_cuts_the_line(self) -> None:
        # The words are stretched over the pause; Whisper's segments are not.
        first = segment(56, 60, " Look at this formula")
        first.words[-1] = first.words[-1]._replace(end=63.5)
        _, cuts = join_segments([first, segment(64, 66, " next we look.")])
        self.assertEqual(cuts, {4})

    def test_without_punctuation_a_line_ends_with_its_segment(self) -> None:
        said, cuts = join_segments([segment(0, 3, "我们来看一下"), segment(3, 6, "这个单词")])
        self.assertEqual([line.text for line in split_lines(said, cuts)],
                         ["我们来看一下", "这个单词"])

    def test_the_full_stop_of_a_number_or_abbreviation_is_no_punctuation(self) -> None:
        america = Segment(3, 6, "然后美国U.S.大学", [
            Word(3, 4, "然后"), Word(4, 5, "美国U.S."), Word(5, 6, "大学")])
        said, cuts = join_segments([segment(0, 3, "我们看这个放大了3.5倍"), america,
                                    segment(6, 9, "这个地方要注意")])
        self.assertEqual([line.text for line in split_lines(said, cuts)],
                         ["我们看这个放大了3.5倍", "然后美国U.S.大学", "这个地方要注意"])

    def test_one_short_segment_without_punctuation_is_half_a_sentence(self) -> None:
        _, cuts = join_segments([segment(0, 3, " So if you were in"),
                                 segment(3, 5, " 2009, it started.")])
        self.assertEqual(cuts, set())

    def test_a_long_run_without_punctuation_starts_a_line_of_its_own(self) -> None:
        # Where Chinese loses its punctuation, after a segment that still had it.
        _, cuts = join_segments([segment(0, 3, "好，我们来看。然后"),
                                 segment(3, 28, "这个地方我们要注意的是这里")])
        self.assertEqual(cuts, {9})

    def test_a_word_with_no_text_at_an_edge_is_no_error(self) -> None:
        second = segment(2, 4, " Bye.")
        second.words.insert(0, Word(2, 2, ""))
        said, _ = join_segments([segment(0, 2, " Hi there"), second])
        self.assertEqual("".join(word.text for word in said), " Hi there Bye.")

    def test_latin_words_at_an_edge_stay_apart(self) -> None:
        said, cuts = join_segments([segment(0, 4, "好，打开PDF"), segment(4, 6, "ABC出来了。")])
        text = "".join(word.text for word in said)
        self.assertIn("PDF ABC", text)
        self.assertNotIn(" 好", text)

    def test_a_segment_with_no_words_is_passed_over(self) -> None:
        said, cuts = join_segments([segment(0, 2, " Hi there."), Segment(2, 3, "", []),
                                    segment(3, 4, " Bye.")])
        self.assertEqual(len(said), 3)
        self.assertEqual(cuts, set())


class SrtTests(TestCase):
    def test_lines_never_overlap_or_run_backwards(self) -> None:
        lines = in_order([Line(0, 2, "a"), Line(2, 6, "b"), Line(3, 5, "c"), Line(2.5, 2.6, "d")])
        self.assertEqual([line.text for line in lines], ["a", "b", "c", "d"])
        self.assertEqual([(line.start, line.end) for line in lines],
                         [(0, 2), (2, 3), (3, 3), (3, 3)])

    def test_the_notes_read_back_what_was_written(self) -> None:
        text = to_srt([Line(0, 1.9996, "Hi."), Line(3661.25, 3663, "第二行")])
        self.assertIn("00:00:00,000 --> 00:00:02,000", text)
        back = parse_srt(text)
        self.assertEqual([(s.start, s.end, s.text) for s in back],
                         [(0, 2, "Hi."), (3661.25, 3663, "第二行")])


class TimedWordsTests(TestCase):
    def test_the_times_are_used_when_they_cover_everything(self) -> None:
        timed = words(" So", " it", " goes.")
        self.assertEqual(timed_words(" So it goes.", 0, 9, timed), timed)

    def test_words_the_engine_did_not_time_are_not_lost(self) -> None:
        # As seen in a real recording: timing stopped at the first broken character.
        text = "这个图形\ufffd这是ABC\ufffd好，我们再看 l'été 一下"
        spread = timed_words(text, 10, 30, words("这个", "图形"))
        self.assertEqual("".join(word.text for word in spread),
                         "这个图形 这是ABC 好，我们再看 l'été 一下")
        self.assertEqual(spread[0].start, 10)
        self.assertAlmostEqual(spread[-1].end, 30)

    def test_a_french_word_is_never_cut_in_two(self) -> None:
        lines = split_lines(words("词", "词", "词", " caf", "é", "s", "词", each=2))
        self.assertEqual([line.text for line in lines], ["词词词 cafés", "词"])


class CarryPromptTests(TestCase):
    def carry(self, prompt, previous, limit, text="a, "):
        return carry_prompt(prompt, previous, limit, lambda tokens: text * len(tokens))

    def test_the_prompt_always_comes_first_and_the_latest_words_fill_the_rest(self) -> None:
        self.assertEqual(self.carry([1, 2], [], 5), [1, 2])
        self.assertEqual(self.carry([1, 2], [3, 4], 5), [1, 2, 3, 4])
        self.assertEqual(self.carry([1, 2], [3, 4, 5, 6, 7], 5), [1, 2, 5, 6, 7])

    def test_a_prompt_as_long_as_the_limit_leaves_no_room(self) -> None:
        self.assertEqual(self.carry([1, 2, 3], [4, 5], 3), [1, 2, 3])
        self.assertEqual(self.carry([1, 2, 3, 4], [5], 3), [2, 3, 4])

    def test_it_never_starts_with_half_a_character(self) -> None:
        # 3 and 4 are the end of a character whose beginning did not fit.
        def decode(tokens):
            return "".join("\ufffd" if token in (3, 4) else "好，" for token in tokens)
        self.assertEqual(carry_prompt([1], [2, 3, 4, 5, 6], 5, decode), [1, 5, 6])

    def test_a_stretch_that_went_wrong_is_not_shown_again(self) -> None:
        previous = list(range(10, 80))
        self.assertEqual(self.carry([1], previous, 100, "字"), [1])
        self.assertEqual(self.carry([1], previous, 100, "字，"), [1, *previous])
        self.assertTrue(went_wrong("好\ufffd然后"))
        self.assertFalse(went_wrong("好然后"))


class FakeModel:
    """Says one sentence, as faster-whisper would report it."""

    def __init__(self, hears=lambda sound: [("en", 0.98)]) -> None:
        self.hears = hears
        self.listened: list[int] = []
        self.prompt = None
        # Nothing for the second sentence, as when it was too short to time.
        self.words_at = {0.0: [{"start": 0.2, "end": 1.0, "word": " Hello"},
                               {"start": 1.0, "end": 2.4, "word": " there."}]}

    def detect_language(self, audio):
        self.listened.append(len(audio))
        heard = self.hears(audio)
        return (*heard[0], heard)

    def transcribe(self, audio, **options):
        self.options = options
        info = SimpleNamespace(language="en", language_probability=0.98, duration=4.0)
        return iter([SimpleNamespace(start=0.0, end=2.4, text=" Hello there."),
                     SimpleNamespace(start=2.4, end=4.0, text=" Bye.")]), info


class WorkerTests(TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.data = self.base / "data"
        use_small_models(self)
        self.model = put_model(self.data, "turbo")
        environment = patch.dict("os.environ", {"SLIDELOGUE_DATA": str(self.data)})
        environment.start()
        self.addCleanup(environment.stop)

    def run_worker(self, *extra, load=None, ways=(("cpu", "int8"),), audio=b"sound"):
        output = io.StringIO()
        with patch.object(transcriber, "_load_model", side_effect=load or (
                lambda *args: FakeModel())), \
                patch.object(transcriber, "_ways_to_run", return_value=list(ways)), \
                patch.object(transcriber, "read_audio", return_value=audio), \
                contextlib.redirect_stdout(output):
            code = transcriber.main([
                str(self.base / "Lecture 1.5.mp4"), "--model", "turbo",
                "--output_dir", str(self.base), *extra])
        return code, output.getvalue()

    def test_writes_the_text_and_the_subtitles(self) -> None:
        code, output = self.run_worker("--language", "English")

        self.assertEqual(code, 0, output)
        self.assertEqual((self.base / "Lecture 1.5.txt").read_text(encoding="utf-8"),
                         "Hello there.\nBye.\n")
        # Timed by the words; by Whisper's own times where it gave none.
        self.assertEqual(
            [(s.start, s.end) for s in
             parse_srt((self.base / "Lecture 1.5.srt").read_text(encoding="utf-8"))],
            [(0.2, 2.4), (2.4, 4.0)])
        self.assertIn("WHISPER_PROGRESS: 60%", output)
        self.assertIn("WHISPER_PROGRESS: 100%", output)

    def test_a_sentence_whisper_cut_in_two_is_still_cut_where_it_ends(self) -> None:
        # Whisper's first segment stops at "in".
        model = FakeModel()
        first = "So if you were a student back in".split()
        second = "2019, when the course started.".split()
        model.words_at = {
            0.0: [{"start": i * 0.4, "end": (i + 1) * 0.4, "word": f" {w}"}
                  for i, w in enumerate(first)],
            3.2: [{"start": 3.2 + i * 0.4, "end": 3.6 + i * 0.4, "word": f" {w}"}
                  for i, w in enumerate(second)],
        }
        model.transcribe = lambda audio, **options: (iter([
            SimpleNamespace(start=0.0, end=3.2, text=" So if you were a student back in"),
            SimpleNamespace(start=3.2, end=5.2, text=" 2019, when the course started."),
        ]), SimpleNamespace(language="en", language_probability=0.98, duration=5.2))

        code, output = self.run_worker("--language", "en", load=lambda *args: model)

        self.assertEqual(code, 0, output)
        self.assertEqual((self.base / "Lecture 1.5.txt").read_text(encoding="utf-8"),
                         "So if you were a student back in 2019,\nwhen the course started.\n")

    def test_the_language_is_named_by_its_code(self) -> None:
        model = FakeModel()
        self.run_worker("--language", "fr", load=lambda *args: model)
        self.assertEqual(model.options["language"], "fr")
        self.assertEqual(model.listened, [])  # no need to find it out

    def test_the_language_is_found_in_the_whole_file_not_its_start(self) -> None:
        # Three minutes of Chinese after a minute of English.
        audio = [0.0] * (60 * transcriber.SAMPLE_RATE) + [1.0] * (
            180 * transcriber.SAMPLE_RATE)
        model = FakeModel(hears=lambda sound: [("zh", 0.7), ("en", 0.3)] if sum(sound) >
                          len(sound) / 2 else [("en", 0.9), ("zh", 0.1)])
        code, output = self.run_worker(load=lambda *args: model, audio=audio)
        self.assertEqual((code, model.options["language"]), (0, "zh"), output)
        self.assertIn("Language detected: zh", output)
        self.assertEqual(len(model.listened), 5)
        # And then it is written the way Chinese is when chosen.
        self.assertEqual(model.prompt, transcriber.CHINESE_PROMPT)

    def test_a_short_file_is_heard_once(self) -> None:
        model = FakeModel()
        self.run_worker(load=lambda *args: model, audio=[0.0] * 1000)
        self.assertEqual((model.listened, model.options["language"]), ([1000], "en"))
        self.assertIsNone(model.prompt)

    def test_a_full_graphics_card_falls_back_to_the_processor(self) -> None:
        tried = []

        def load(path, device, compute_type, prompt):
            tried.append(device)
            if device == "cuda":
                raise RuntimeError("CUDA failed with error out of memory")
            return FakeModel()

        code, output = self.run_worker(
            load=load, ways=(("cuda", "float16"), ("cpu", "int8")))

        self.assertEqual((code, tried), (0, ["cuda", "cpu"]))
        self.assertIn("out of memory", output)

    def test_a_model_that_failed_is_gone_before_the_next_is_loaded(self) -> None:
        # Both at once would not fit either, on the very card this is for.
        loaded: list[weakref.ref] = []

        class Failing(FakeModel):
            def transcribe(self, audio, **options):
                raise RuntimeError("out of memory")

        def load(*args):
            self.assertTrue(all(model() is None for model in loaded))
            model = FakeModel() if loaded else Failing()
            loaded.append(weakref.ref(model))
            return model

        code, output = self.run_worker(
            load=load, ways=(("cuda", "float16"), ("cuda", "int8_float16")))
        self.assertEqual((code, len(loaded)), (0, 2), output)

    def test_memory_running_out_part_way_starts_again_without_doubling_lines(self) -> None:
        class Failing(FakeModel):
            def transcribe(self, audio, **options):
                segments, info = super().transcribe(audio, **options)

                def some():
                    yield next(segments)
                    raise RuntimeError("out of memory")
                return some(), info

        code, _ = self.run_worker(
            load=lambda path, device, *rest: Failing() if device == "cuda" else FakeModel(),
            ways=(("cuda", "float16"), ("cpu", "int8")))

        self.assertEqual(code, 0)
        self.assertEqual((self.base / "Lecture 1.5.txt").read_text(encoding="utf-8"),
                         "Hello there.\nBye.\n")

    def test_a_failure_says_why_and_writes_nothing(self) -> None:
        def load(*args):
            raise RuntimeError("model is corrupt")

        code, output = self.run_worker(load=load)

        self.assertEqual(code, 1)
        self.assertIn("ERROR: model is corrupt", output)
        self.assertFalse(list(self.base.glob("*.txt")))

    @skipUnless(os.name == "nt", "only Windows keeps open files")
    def test_nothing_it_needs_can_be_deleted_while_it_works(self) -> None:
        library = self.data / "gpu" / "cublas64_12.dll"
        library.parent.mkdir()
        library.write_bytes(b"MZ")

        def load(path, *args):
            for file in (*path.iterdir(), library):
                with self.assertRaises(PermissionError, msg=file.name):
                    file.unlink()
            return FakeModel()

        code, output = self.run_worker(load=load)
        self.assertEqual(code, 0, output)
        self.model.joinpath("model.bin").unlink()  # and let go of afterwards

    def test_half_a_model_counts_as_none(self) -> None:
        (self.model / "tokenizer.json").unlink()
        code, output = self.run_worker()
        self.assertEqual(code, 1)
        self.assertIn("is not on this computer", output)

    def test_a_missing_model_says_where_to_get_it(self) -> None:
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = transcriber.main([str(self.base / "a.mp4"), "--model", "medium",
                                     "--output_dir", str(self.base)])
        self.assertEqual(code, 1)
        self.assertIn("medium is not on this computer", output.getvalue())

    def test_failed_decode_with_partial_audio_does_not_finish_the_recording(self) -> None:
        failed = subprocess.CompletedProcess([], 1, stdout=b"\0\0" * 100, stderr=b"truncated")
        with patch.object(transcriber.subprocess, "run", return_value=failed), \
                self.assertRaisesRegex(transcriber.TranscriberError, "finish.*truncated"):
            transcriber.read_audio(self.base / "short.mp4")

    def test_a_video_without_sound_is_explained(self) -> None:
        silent = self.base / "silent.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                        "color=c=blue:s=64x64:d=1", str(silent)], check=True)
        with self.assertRaisesRegex(transcriber.TranscriberError, "No sound .*silent.mp4"):
            transcriber.read_audio(silent)

    def test_sound_is_read_at_the_rate_whisper_expects(self) -> None:
        tone = self.base / "tone.wav"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                        "sine=frequency=440:duration=2:sample_rate=44100", "-ac", "2",
                        str(tone)], check=True)
        audio = transcriber.read_audio(tone)
        self.assertAlmostEqual(len(audio) / transcriber.SAMPLE_RATE, 2, places=1)
        self.assertLessEqual(abs(audio).max(), 1.0)
        self.assertGreater(abs(audio).max(), 0.05)

    def test_a_gap_in_the_sound_is_silence_so_that_later_words_keep_their_time(self) -> None:
        # A tone from 1 to 2 and from 4 to 5 seconds, and no sound at all in the file
        # for the rest of it, as when a recording starts late or was interrupted.
        broken = self.base / "broken.mkv"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                        "sine=frequency=440:duration=5:sample_rate=48000", "-f", "lavfi", "-i",
                        "color=size=64x64:rate=10:duration=5", "-af",
                        "aselect='between(t,1,2)+gte(t,4)'", "-c:a", "pcm_s16le", str(broken)],
                       check=True)
        audio = transcriber.read_audio(broken)
        loud = [abs(audio[int(at * transcriber.SAMPLE_RATE):][:1600]).max() > 0.05
                for at in (0.5, 1.5, 2.5, 3.5, 4.5)]
        self.assertEqual(loud, [False, True, False, False, True])


class StartTests(TestCase):
    def test_the_worker_can_be_started_as_a_program(self) -> None:
        # Really run, as the window does, so the wiring in app.py is covered.
        with TemporaryDirectory() as directory, \
                patch.dict("os.environ", {"SLIDELOGUE_DATA": directory}):
            done = subprocess.run(
                [*worker_command(), "nothing.mp4", "--model", "turbo",
                 "--output_dir", directory],
                capture_output=True, text=True, encoding="utf-8", check=False)
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertIn("ERROR: The speech model turbo is not on this computer", done.stdout)

    def test_a_reason_naming_any_file_arrives_whole(self) -> None:
        # As in the installed app, which prints in the code page of the computer.
        with TemporaryDirectory() as directory, patch.dict(
                "os.environ", {"SLIDELOGUE_DATA": directory, "PYTHONIOENCODING": "cp1252"}):
            done = subprocess.run(
                [*worker_command(), "x.mp4", "--model", "模型", "--output_dir", directory],
                capture_output=True, text=True, encoding="utf-8", check=False)
        self.assertIn("ERROR: The speech model 模型 is not", done.stdout)

    def test_the_packaged_program_starts_itself(self) -> None:
        with patch.object(sys, "frozen", True, create=True), \
                patch.object(sys, "executable", r"C:\App\app.exe"):
            self.assertEqual(worker_command(), [r"C:\App\app.exe", "--transcribe"])


class PipelineTests(TestCase):
    def transcribe(self, lines, fails: bool):
        stages: list = []
        log: list[str] = []

        def run(command, on_log):
            for line in lines:
                on_log(line)
            if fails:
                raise PipelineError("python exited with code 1.")

        with TemporaryDirectory() as directory, \
                patch.object(PipelineRunner, "_run_command", side_effect=run):
            options = PipelineOptions(url="", filename="x", save_directory=Path(directory))
            options.output_directory.mkdir(parents=True)
            try:
                PipelineRunner()._run_whisper(
                    ["x"], log.append, lambda stage, percent: stages.append(percent))
            finally:
                self.stages, self.log = stages, log

    def test_progress_moves_the_bar_and_stays_out_of_the_log(self) -> None:
        self.transcribe(["Running on the processor (int8).", "WHISPER_PROGRESS: 42%"], False)
        self.assertEqual(self.stages, [42])
        self.assertEqual(self.log, ["Running on the processor (int8)."])

    def test_a_failure_gives_the_reason_rather_than_an_exit_code(self) -> None:
        with self.assertRaisesRegex(PipelineError, "Whisper failed: No sound could be read"):
            self.transcribe(["ERROR: No sound could be read from a.mp4."], True)

    def test_a_crash_without_a_reason_still_says_something(self) -> None:
        with self.assertRaisesRegex(PipelineError, "Whisper failed: python exited with code 1"):
            self.transcribe([], True)


@skipUnless(importlib.util.find_spec("faster_whisper"), "faster-whisper is not installed")
class EngineTests(TestCase):
    """The two places where the app steps into faster-whisper. An update that
    moves them must fail here, not spoil transcripts."""

    def engine(self, prompt):
        from faster_whisper import WhisperModel

        with patch.object(WhisperModel, "__init__", return_value=None):
            model = transcriber._load_model(Path("x"), "cpu", "int8", prompt)
        model.max_length = 448
        return model

    def test_every_half_minute_is_heard_with_the_prompt(self) -> None:
        said = ["so, "]
        tokenizer = SimpleNamespace(encode=lambda text: [7, 8], sot_prev=1,
                                    sot_sequence=[2], no_timestamps=3, timestamp_begin=4,
                                    decode=lambda tokens: said[0] * len(tokens))
        model = self.engine("hint")
        self.assertEqual(model.get_prompt(tokenizer, []), [1, 7, 8, 2])
        later = model.get_prompt(tokenizer, list(range(100, 500)))
        self.assertEqual(later[:3], [1, 7, 8])
        self.assertEqual(later[-2:], [499, 2])
        self.assertEqual(len(later), 1 + 223 + 1)
        # What was said is left out once it has lost its punctuation.
        said[0] = "so "
        self.assertEqual(model.get_prompt(tokenizer, list(range(100, 500))), [1, 7, 8, 2])
        self.assertEqual(self.engine(None).get_prompt(tokenizer, []), [2])

    def test_word_times_are_kept_aside_from_the_transcription(self) -> None:
        from faster_whisper import WhisperModel

        def timed(self, segments, *args, **kwargs):
            segments[0][0].update(start=1.5, end=2.5, words=[{"start": 1.5, "end": 2.5,
                                                              "word": " hi"}])
            return 2.5

        segments = [[{"start": 1.0, "end": 3.0, "tokens": [5]}]]
        model = self.engine(None)
        with patch.object(WhisperModel, "add_word_timestamps", timed):
            self.assertEqual(model.add_word_timestamps(segments), 2.5)
        self.assertEqual(json.loads(json.dumps(segments)),
                         [[{"start": 1.0, "end": 3.0, "tokens": [5], "words": []}]])
        self.assertEqual(model.words_at[1.0][0]["word"], " hi")
