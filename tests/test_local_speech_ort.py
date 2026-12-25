"""Tests for ONNX Runtime CPU memory-arena shrinkage and thread-spin settings in local_speech."""

from __future__ import annotations

import sys
import types

from freefall.audio import local_speech


class _FakeSessionOptions:
    def __init__(self) -> None:
        self.intra_op_num_threads = 0
        self.log_severity_level = 0
        self.entries: dict[str, str] = {}

    def add_session_config_entry(self, key: str, value: str) -> None:
        self.entries[key] = value


class _FakeRunOptions:
    def __init__(self) -> None:
        self.entries: dict[str, str] = {}

    def add_run_config_entry(self, key: str, value: str) -> None:
        self.entries[key] = value


class _FakeInferenceSession:
    def __init__(self, name: str) -> None:
        self.name = name
        self.run_calls: list[tuple] = []
        self.io_calls: list[tuple] = []

    def run(self, output_names, input_feed, run_options=None):
        self.run_calls.append((output_names, input_feed, run_options))
        return [self.name]

    def run_with_iobinding(self, iobinding, run_options=None):
        self.io_calls.append((iobinding, run_options))

    def get_inputs(self):
        return [f"input:{self.name}"]


class _FakeOrt:
    SessionOptions = _FakeSessionOptions
    RunOptions = _FakeRunOptions
    InferenceSession = _FakeInferenceSession


def test_shrinking_session_injects_run_options_and_forwards_attrs():
    inner = _FakeInferenceSession("encoder")
    default_ro = _FakeRunOptions()
    wrapped = local_speech._ShrinkingSession(inner, default_ro)

    assert wrapped.run(["out"], {"x": 1}) == ["encoder"]
    assert inner.run_calls[-1] == (["out"], {"x": 1}, default_ro)

    custom_ro = _FakeRunOptions()
    wrapped.run(["out"], {"x": 2}, run_options=custom_ro)
    assert inner.run_calls[-1] == (["out"], {"x": 2}, custom_ro)

    wrapped.run_with_iobinding("binding-1")
    assert inner.io_calls[-1] == ("binding-1", default_ro)

    wrapped.run_with_iobinding("binding-2", run_options=custom_ro)
    assert inner.io_calls[-1] == ("binding-2", custom_ro)

    assert wrapped.get_inputs() == ["input:encoder"]
    assert wrapped.name == "encoder"


def test_shrink_cpu_arenas_wraps_only_inference_sessions():
    enc = _FakeInferenceSession("encoder")
    dec = _FakeInferenceSession("decoder")
    inner = types.SimpleNamespace(_encoder=enc, _decoder_joint=dec, _vocab=["a", "b"])
    asr = types.SimpleNamespace(asr=inner)

    local_speech._shrink_cpu_arenas(asr, _FakeOrt)

    assert isinstance(inner._encoder, local_speech._ShrinkingSession)
    assert isinstance(inner._decoder_joint, local_speech._ShrinkingSession)
    assert inner._vocab == ["a", "b"]

    inner._encoder.run(["outputs"], {"audio_signal": None})
    used_ro = enc.run_calls[0][2]
    assert isinstance(used_ro, _FakeRunOptions)
    assert used_ro.entries == {"memory.enable_memory_arena_shrinkage": "cpu:0"}


def test_shrink_cpu_arenas_ignores_missing_inner_asr():
    local_speech._shrink_cpu_arenas(types.SimpleNamespace(), _FakeOrt)


def test_model_init_disables_spinning_and_shrinks_arenas(monkeypatch):
    captured: dict[str, object] = {}
    enc = _FakeInferenceSession("encoder")
    dec = _FakeInferenceSession("decoder")

    def fake_load_model(kind, path, *, quantization, sess_options, providers):
        captured["sess_options"] = sess_options
        captured["providers"] = providers
        return types.SimpleNamespace(asr=types.SimpleNamespace(_encoder=enc, _decoder_joint=dec))

    fake_onnx_asr = types.ModuleType("onnx_asr")
    fake_onnx_asr.load_model = fake_load_model
    monkeypatch.setitem(sys.modules, "onnx_asr", fake_onnx_asr)
    monkeypatch.setitem(sys.modules, "numpy", types.ModuleType("numpy"))
    monkeypatch.setattr(local_speech.gpu, "runtime", lambda wanted: (_FakeOrt, None))

    model = local_speech.Model("parakeet:v3", device="cpu")

    opts = captured["sess_options"]
    assert isinstance(opts, _FakeSessionOptions)
    assert opts.entries["session.intra_op.allow_spinning"] == "0"
    assert isinstance(model.asr.asr._encoder, local_speech._ShrinkingSession)
    assert isinstance(model.asr.asr._decoder_joint, local_speech._ShrinkingSession)
