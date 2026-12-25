"""Long words in the Windows panel are broken without holding up its window."""

import random
import unittest

from freefall.desk.look import Type


def slow_wrap(type_, text, size, room, most, bold=False):
    """What `wrap` must give: every length is tried, from the whole word down."""
    lines = []
    for paragraph in text.splitlines():
        line = ""
        for word in paragraph.split():
            while type_.width(word, size, bold) > room:
                fits = next(n for n in range(len(word), 0, -1) if n == 1 or type_.width(word[:n], size, bold) <= room)
                lines += [line, word[:fits]] if line else [word[:fits]]
                line, word = "", word[fits:]
            if line and type_.width(f"{line} {word}", size, bold) > room:
                lines.append(line)
                line = word
            else:
                line = f"{line} {word}".strip()
        if line:
            lines.append(line)
    if len(lines) > most:
        lines = [*lines[: most - 1], type_.cut(" ".join(lines[most - 1 :]), size, room, bold)]
    return lines


class WrapTests(unittest.TestCase):
    def test_same_lines_as_trying_every_length(self):
        rnd = random.Random(4)
        type_ = Type(1.0, True)
        for letters in (
            "abcXYZ019/?&=.-_%",
            "AVTWay.,",
            "今日の会議の資料",
            "ae\u0301\u0308\u200d",
            "👩\u200d👧👍🏽",
            "שלוםمرحبا",
        ):
            for _ in range(5):
                words = (
                    "".join(rnd.choices(letters, k=rnd.choice((1, 5, 64, 65, 120)))) for _ in range(rnd.randint(1, 5))
                )
                text = "".join(word + rnd.choice((" ", " ", "\n")) for word in words)
                room, most = rnd.choice((1, 60, 200, 340)), rnd.choice((1, 2, 3, 99))
                with self.subTest(text=text, room=room, most=most):
                    self.assertEqual(type_.wrap(text, 14, room, most), slow_wrap(type_, text, 14, room, most))

    def test_short_lines_past_the_limit_are_joined(self):
        self.assertEqual(Type(1.0, True).wrap("a\nb\nc\nd", 14, 300, 2), ["a", "b c d"])

    def test_a_long_word_is_measured_a_few_times_only(self):
        for text in ("x7" * 200, "x7" * 10_000, "会議" * 10_000):
            type_ = Type(1.0, True)
            self.assertEqual(len(type_.wrap(text, 14, 340, 2)), 2)
            self.assertLess(type_.width.cache_info().misses, 60)


if __name__ == "__main__":
    unittest.main()
