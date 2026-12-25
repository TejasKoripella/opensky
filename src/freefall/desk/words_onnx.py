"""Reads words with two small PaddleOCR models on ONNX Runtime, where Windows'
own recognizer is missing (words.py). One finds the lines, one reads them.

Needs numpy and onnxruntime (the `local-stt` extra has both) and two files in
the folder `words` next to the speech models: `det.onnx` and `rec.onnx`. Both
are Apache-2.0 and come in packages on PyPI:

    det.onnx  rapidocr-onnxruntime 1.4.4  models/ch_PP-OCRv4_det_infer.onnx
    rec.onnx  rapidocr 3.10.1             models/PP-OCRv6_rec_small.onnx

Nothing is downloaded here, and a file that is not exactly one of these is not
loaded.
"""

from __future__ import annotations

import hashlib
import math
import os
from typing import TYPE_CHECKING, Any

from PIL import Image

from ..audio.local_speech import models_root

if TYPE_CHECKING:
    from .words import Engine, Label

SHA256 = {
    "det.onnx": "d2a7720d45a54257208b1e13e36a8479894cb74155a5efe29462512d42f49da9",
    "rec.onnx": "6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884",
}
THREADS = max(1, min(4, (os.cpu_count() or 2) // 2))  # the task itself needs the rest
LONG_SIDE = 1504  # of the picture in which lines are looked for
LINE = 48  # the height of a line for the reading model
BATCH = 8
SURE = 0.6
GAP = 0.6  # of a line's height without ink: two names, not one


def engine() -> Engine | None:
    folder = models_root() / "words"
    files = {name: folder / name for name in SHA256}
    if not all(p.is_file() for p in files.values()):
        return None
    data = {name: p.read_bytes() for name, p in files.items()}
    if any(hashlib.sha256(data[name]).hexdigest() != sha for name, sha in SHA256.items()):
        return None
    return _Reader(data["det.onnx"], data["rec.onnx"]).read


class _Reader:
    def __init__(self, det: bytes, rec: bytes) -> None:
        import numpy
        import onnxruntime as ort

        self.np: Any = numpy
        o = ort.SessionOptions()
        o.intra_op_num_threads, o.inter_op_num_threads, o.log_severity_level = THREADS, 1, 3
        self.det, self.rec = (ort.InferenceSession(m, o, providers=["CPUExecutionProvider"]) for m in (det, rec))
        self.chars = ["", *self.rec.get_modelmeta().custom_metadata_map["character"].splitlines(), " "]

    def read(self, image: Image.Image) -> list[Label]:
        boxes = [part for box in self._lines(image) for part in self._names(image, box)]
        return [(t, *b) for (t, sure), b in zip(self._texts(image, boxes), boxes) if t.strip() and sure >= SURE]

    def _lines(self, image: Image.Image) -> list[tuple[float, float, float, float]]:
        np = self.np
        W, H = image.size
        s = min(1.0, LONG_SIDE / max(W, H))
        w, h = max(32, round(W * s / 32) * 32), max(32, round(H * s / 32) * 32)
        small = image if (w, h) == image.size else image.resize((w, h), Image.Resampling.BILINEAR)
        x = (np.asarray(small, np.float32)[:, :, ::-1] / 127.5 - 1).transpose(2, 0, 1)[None]
        ink = self.det.run(None, {self.det.get_inputs()[0].name: x})[0][0, 0][::2, ::2]
        out = []
        for a, b, c, d in _blobs(np, ink > 0.3):
            if c - a < 2 or ink[b:d, a:c].mean() < 0.5:
                continue
            a, b, c, d = a * 2, b * 2, c * 2, d * 2
            g = 0.8 * (c - a) * (d - b) / (c - a + d - b)  # the model marks the middle of a line only
            out.append(
                (max(0, (a - g) * W / w), max(0, (b - g) * H / h), min(W, (c + g) * W / w), min(H, (d + g) * H / h))
            )
        return out

    def _names(self, image: Image.Image, box) -> list[tuple[int, int, int, int]]:
        """A menu bar is one line to the model. Cut it where a wide piece has
        nothing written on it."""
        np = self.np
        x0, y0, x1, y1 = math.floor(box[0]), math.floor(box[1]), math.ceil(box[2]), math.ceil(box[3])
        a = np.asarray(image.crop((x0, y0, x1, y1)).convert("L"), np.int16)
        off = np.abs(a - np.median(a))
        written = np.flatnonzero(off.max(0) > 0.35 * off.max()) if off.max() > 20 else []
        if len(written) < 2:
            return [(x0, y0, x1, y1)]
        breaks = np.flatnonzero(np.diff(written) > max(6, GAP * (y1 - y0)))
        starts, ends = [0, *(breaks + 1)], [*breaks, len(written) - 1]
        edge = 3
        return [
            (max(x0, x0 + int(written[i]) - edge), y0, min(x1, x0 + int(written[j]) + 1 + edge), y1)
            for i, j in zip(starts, ends)
            if len(starts) == 1 or written[j] - written[i] > 2
        ]

    def _texts(self, image: Image.Image, boxes) -> list[tuple[str, float]]:
        np = self.np
        lines = []
        for i, b in enumerate(boxes):
            line = image.crop(b)
            w = max(16, min(1600, math.ceil(LINE * line.width / max(1, line.height))))
            line = line.resize((w, LINE), Image.Resampling.BILINEAR)
            lines.append((w, i, (np.asarray(line, np.float32)[:, :, ::-1] / 127.5 - 1).transpose(2, 0, 1)))
        lines.sort(key=lambda one: one[0])
        out = [("", 0.0)] * len(boxes)
        for n in range(0, len(lines), BATCH):
            part = lines[n : n + BATCH]
            x = np.zeros((len(part), 3, LINE, math.ceil(part[-1][0] / 8) * 8), np.float32)
            for j, (w, _, a) in enumerate(part):
                x[j, :, :, :w] = a
            y = self.rec.run(None, {self.rec.get_inputs()[0].name: x})[0]
            best, sure = y.argmax(2), y.max(2)
            for j, (_, i, _) in enumerate(part):
                c = best[j]
                new = np.flatnonzero((c != 0) & (c != np.concatenate(([0], c[:-1]))))
                out[i] = ("".join(self.chars[k] for k in c[new]), float(sure[j][new].mean()) if len(new) else 0.0)
        return out


def _blobs(np: Any, mask: Any) -> list[tuple[int, int, int, int]]:
    """The boxes around everything that hangs together in a yes-or-no picture."""
    edges = np.diff(np.pad(mask.astype(np.int8), ((0, 0), (1, 1))), axis=1)
    ys, a = (v.tolist() for v in np.nonzero(edges == 1))
    b = np.nonzero(edges == -1)[1].tolist()
    above: list[int] = []
    row: list[int] = []
    parent = list(range(len(ys)))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, y in enumerate(ys):
        if i == 0 or y != ys[i - 1]:
            above, row = row if i and y == ys[i - 1] + 1 else [], []
        for j in above:
            if a[j] <= b[i] and a[i] <= b[j]:
                parent[root(i)] = root(j)
        row.append(i)
    out: dict[int, list[int]] = {}
    for i, y in enumerate(ys):
        o = out.setdefault(root(i), [a[i], y, b[i], y + 1])
        o[0], o[2], o[3] = min(o[0], a[i]), max(o[2], b[i]), y + 1
    return [(o[0], o[1], o[2], o[3]) for o in out.values()]
