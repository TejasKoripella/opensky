"""Speech on an NVIDIA graphics card, on Windows, without the CUDA toolkit.

setup/windows/gpu_speech.py puts ONNX Runtime's CUDA build and NVIDIA's CUDA 12
libraries (all from PyPI, hashed in setup/windows/gpu-speech.txt) in a folder
of their own inside .venv. `onnxruntime` and `onnxruntime-gpu` install the same
import name, so the CUDA build never goes next to the plain one: this module
puts its folder first on the path when the card is wanted, and takes it away
again when that build does not load. The plain install stays as pip left it.

Both builds are the same ONNX Runtime version, so the CPU gives the same
results in either.
"""

from __future__ import annotations

import ctypes
import importlib
import importlib.metadata
import os
import sys
from pathlib import Path

PROVIDER = "CUDAExecutionProvider"
READY = "ready.txt"  # line 1: the ONNX Runtime version; written last

# Exhaustive search, the default, times every convolution again for each new
# length of speech. The heuristic picks at once.
OPTIONS = {"cudnn_conv_algo_search": "HEURISTIC", "arena_extend_strategy": "kSameAsRequested"}

# Loaded by full path, so nothing has to be on PATH. cuBLAS and cuDNN look for
# nvrtc by its bare name later on and find the one already loaded.
LIBRARIES = (
    "cuda_runtime/bin/cudart64_12.dll",
    "cuda_nvrtc/bin/nvrtc-builtins64_128.dll",
    "cuda_nvrtc/bin/nvrtc64_120_0.dll",
    "cublas/bin/cublasLt64_12.dll",
    "cublas/bin/cublas64_12.dll",
    "cufft/bin/cufft64_11.dll",
    "cudnn/bin/cudnn_graph64_9.dll",
    "cudnn/bin/cudnn_ops64_9.dll",
    "cudnn/bin/cudnn_heuristic64_9.dll",
    "cudnn/bin/cudnn_engines_precompiled64_9.dll",
    "cudnn/bin/cudnn_engines_runtime_compiled64_9.dll",
    "cudnn/bin/cudnn_adv64_9.dll",
    "cudnn/bin/cudnn_cnn64_9.dll",
    "cudnn/bin/cudnn64_9.dll",
)


def folder() -> Path:
    return Path(sys.prefix) / "gpu-speech"


def ready() -> bool:
    """Whether setup finished the graphics card parts, for the ONNX Runtime
    version this Freefall uses. An older set is ignored until setup runs again."""
    try:
        made_for = (folder() / READY).read_text("utf-8").splitlines()[0]
        return made_for == importlib.metadata.version("onnxruntime")
    except (OSError, IndexError, UnicodeDecodeError, importlib.metadata.PackageNotFoundError):
        return False


def _load_libraries(where: Path) -> None:
    for name in LIBRARIES:
        path = where / "nvidia" / name
        os.add_dll_directory(str(path.parent))
        ctypes.CDLL(str(path))


def runtime(want: bool, where: Path | None = None):
    """(onnxruntime, None) with the CUDA build when wanted and it loads, else
    (the plain one, why). Call it before anything imports onnxruntime."""
    if not want:
        return importlib.import_module("onnxruntime"), None
    if (loaded := sys.modules.get("onnxruntime")) is not None:
        has_it = PROVIDER in loaded.get_available_providers()
        return loaded, None if has_it else "restart Freefall to use it"
    where = where or folder()
    why = "its driver or libraries did not load"
    sys.path.insert(0, str(where))
    importlib.invalidate_caches()
    try:
        if sys.platform == "win32":
            _load_libraries(where)
        ort = importlib.import_module("onnxruntime")
        if PROVIDER in ort.get_available_providers():
            return ort, None
        why = "its speech engine has no graphics card support"
    except Exception as exc:  # a missing or refused DLL, a damaged file
        why = f"{why} ({type(exc).__name__})"
    finally:
        sys.path.remove(str(where))
        importlib.invalidate_caches()
    for name in [n for n in sys.modules if n.split(".")[0] == "onnxruntime"]:
        del sys.modules[name]
    return importlib.import_module("onnxruntime"), why


def session(ort, model: str):
    """A session that runs on the card, or an error. ONNX Runtime by itself
    would go on quietly on the CPU, far too slow for a half-precision model."""
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 1  # the card does the work
    opts.log_severity_level = 4  # the caller says it in one plain sentence
    made = ort.InferenceSession(model, opts, providers=[(PROVIDER, OPTIONS)], enable_fallback=False)
    if made.get_providers()[:1] != [PROVIDER]:
        raise RuntimeError("the graphics card did not answer")
    return made


def check(where: Path) -> None:
    """Run ONNX Runtime's own tiny example on the card; raises when it cannot.
    Setup calls this in a process of its own before it keeps the parts."""
    ort, why = runtime(True, where)
    if why:
        raise RuntimeError(why)
    made = session(ort, str(where / "onnxruntime/datasets/sigmoid.onnx"))
    import numpy as np

    given = made.get_inputs()[0]
    made.run(None, {given.name: np.zeros(given.shape, np.float32)})
