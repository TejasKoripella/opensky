"""A client's frame is checked at an eighth of its size: same sizes, same refusals."""

import random
import unittest
from io import BytesIO

from PIL import Image, ImageDraw

from freefall.config import Config
from freefall.server.session import HEADER, Session


def jpeg(size=(1280, 720), mode="RGB", **options):
    rnd = random.Random(3)
    image = Image.new("RGB", size, (240, 240, 240))
    draw = ImageDraw.Draw(image)
    for i in range(200):
        at = rnd.randrange(size[0]), rnd.randrange(size[1])
        draw.text(at, f"word {i}", fill=tuple(rnd.randrange(256) for _ in range(3)))
    out = BytesIO()
    image.convert(mode).save(out, "JPEG", quality=70, **options)
    return out.getvalue()


def whole(data):
    """What a full decode says: the size, or None when it fails."""
    try:
        with Image.open(BytesIO(data), formats=["JPEG"]) as im:
            im.load()
            return im.size
    except OSError:
        return None


class FrameCheckTests(unittest.TestCase):
    def setUp(self):
        self.session = Session(Config())
        self.addCleanup(self.session.tasks.close)
        self.seq = 0

    def send(self, data):
        self.seq += 1
        self.session.media(HEADER.pack(1, float(self.seq), self.seq) + data)

    def accepted(self, data):
        try:
            self.send(data)
        except OSError:
            return None
        frame = self.session.ring.newest()
        self.assertEqual(frame.jpeg, data)
        return frame.width, frame.height

    def test_the_frame_keeps_its_own_size(self):
        for size, mode, options in (
            ((1280, 720), "RGB", {}),
            ((1279, 719), "RGB", {"progressive": True}),
            ((641, 403), "L", {}),
            ((300, 200), "CMYK", {}),
            ((7, 5), "RGB", {}),
            ((1, 1), "RGB", {}),
        ):
            with self.subTest(size=size, mode=mode):
                self.assertEqual(self.accepted(jpeg(size, mode, **options)), size)

    def test_cut_and_damaged_frames_are_refused_as_by_a_full_decode(self):
        rnd = random.Random(4)
        verdicts = set()
        for options in ({}, {"progressive": True}):
            data = jpeg((640, 400), **options)
            cases = [data[: rnd.randrange(1, len(data))] for _ in range(40)] + [data[:-2], data[:-1]]
            for _ in range(40):
                broken = bytearray(data)
                broken[rnd.randrange(len(data))] = rnd.randrange(256)
                cases.append(bytes(broken))
            for case in cases:
                want = whole(case)
                verdicts.add(want is None)
                self.assertEqual(self.accepted(case), want)
        self.assertEqual(verdicts, {True, False})

    def test_a_picture_that_is_too_large_is_refused(self):
        with self.assertRaisesRegex(ValueError, "frame too large"):
            self.send(jpeg((5000, 3201)))


if __name__ == "__main__":
    unittest.main()
