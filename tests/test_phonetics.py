from pathlib import Path

import numpy as np
import pytest

from narrate.phonetics import jyutping_to_ipa, normalize_ipa, pinyin_numbers, to_ipa, xsampa_to_ipa
from narrate.tts import ElevenLabsSynth, Voice


def test_xsampa():
    assert xsampa_to_ipa('t@"meIt@U') == "təˈmeɪtəʊ"
    assert xsampa_to_ipa("r\\`") == "ɻ" and xsampa_to_ipa("t_h") == "tʰ"


def test_normalize_ipa():
    assert normalize_ipa("/tə'meɪ.toʊ/") == "təˈmeɪtoʊ"
    assert normalize_ipa("t͡ʃiːz") == "tʃiːz" and normalize_ipa("go:") == "ɡoː"


@pytest.mark.parametrize("text", ["Běi jīng", "bei3 jing1", "bei 3 - jing 1"])
def test_pinyin_forms_agree(text):
    assert pinyin_numbers(text) == "bei3 jing1"
    assert to_ipa(text, "pinyin") == to_ipa("bei3 jing1", "pinyin")


@pytest.mark.parametrize("text", ["hoeng1 gong2", "Hoeng¹ Gong²", "hoeng 1 - gong 2"])
def test_jyutping_forms_agree(text):
    assert jyutping_to_ipa(text) == "hœːŋ kɔːŋ"


def test_elevenlabs_phonetic_segments_use_a_phoneme_tag(monkeypatch, tmp_path):
    monkeypatch.setenv("ELEVENLABS_API_KEY", "test-key")
    monkeypatch.setenv("NARRATE_CACHE", str(tmp_path))
    synth = ElevenLabsSynth()
    calls = []
    monkeypatch.setattr(synth, "_post", lambda v, body: calls.append(body) or np.zeros(240, "<i2").tobytes())
    notes: set[str] = set()
    synth.synth((("Americans say", None), ("təˈmeɪ.toʊ", "ipa")), Voice("x" * 20, None), 1.0, notes)
    assert calls[0]["model_id"] == "eleven_multilingual_v2"
    assert calls[1] == {"text": '<phoneme alphabet="ipa" ph="təˈmeɪtoʊ">təˈmeɪtoʊ</phoneme>',
                        "model_id": "eleven_flash_v2"}
    assert any("eleven_flash_v2" in n for n in notes)


@pytest.mark.kokoro
def test_kokoro_pronounces_ipa(monkeypatch, tmp_path):
    from narrate.tts import MODEL_FILES, KokoroSynth, kokoro_resolve, model_dir

    if not (model_dir() / MODEL_FILES[0]).exists():
        pytest.skip("Kokoro model files not downloaded")
    monkeypatch.setenv("NARRATE_CACHE", str(tmp_path))
    synth = KokoroSynth()
    spoken = []
    real = synth._engine().create
    monkeypatch.setattr(synth._engine(), "create", lambda p, **kw: spoken.append(p) or real(p, **kw))
    voice = kokoro_resolve("bf_emma", None, set())
    us = synth.synth((("Americans say", None), ("təˈmeɪ.toʊ", "ipa")), voice, 1.0, set())
    uk = synth.synth((("Americans say", None), ("tʰə̥ˈmɑːtʰəʊ", "ipa")), voice, 1.0, set())
    assert "təˈmeɪtoʊ" in spoken[0] and "ˈmɑː" in spoken[1] and len(us) != len(uk)


def _fake_espeak_dir(base: Path, target_len: int) -> Path:
    suffix = "espeak-ng-data"
    pad = target_len - len(str(base)) - 2 - len(suffix)
    assert pad > 0, f"base path too deep for target length {target_len}: {base}"
    dest = base / ("a" * pad) / suffix
    (dest / "voices").mkdir(parents=True)
    (dest / "phontab").write_bytes(b"phontab-v1")
    (dest / "voices" / "en").write_text("name english\n")
    assert len(str(dest).encode("utf-8")) == target_len
    return dest


def test_short_espeak_data_path_used_directly(monkeypatch, tmp_path):
    import espeakng_loader

    from narrate import phonetics

    src = _fake_espeak_dir(tmp_path, phonetics.ESPEAK_DATA_LIMIT - 1)
    tools = tmp_path / "t"
    monkeypatch.setenv("NARRATE_TOOLS", str(tools))
    monkeypatch.setattr(espeakng_loader, "get_data_path", lambda: str(src))

    assert phonetics.ensure_espeak_data() == str(src)
    assert not tools.exists()


@pytest.mark.parametrize("length", [159, 180])
def test_long_espeak_data_copied_once(monkeypatch, tmp_path, length):
    import shutil

    import espeakng_loader

    from narrate import phonetics

    src = _fake_espeak_dir(tmp_path, length)
    tools = tmp_path / "t"
    monkeypatch.setenv("NARRATE_TOOLS", str(tools))
    monkeypatch.setattr(espeakng_loader, "get_data_path", lambda: str(src))

    copies = []
    real_copytree = shutil.copytree

    def spy_copytree(*args, **kwargs):
        if args[0] == src:
            copies.append(args[0])
        return real_copytree(*args, **kwargs)

    monkeypatch.setattr(shutil, "copytree", spy_copytree)

    first = phonetics.ensure_espeak_data()
    second = phonetics.ensure_espeak_data()
    expected = Path(first)
    assert first == second
    assert expected.parent == tools and expected.name.startswith("espeak-")
    assert len(first.encode("utf-8")) < phonetics.ESPEAK_DATA_LIMIT
    assert expected.is_dir() and not expected.is_symlink()
    assert (expected / "phontab").read_bytes() == b"phontab-v1"
    assert (expected / "voices" / "en").read_text() == "name english\n"
    assert len(copies) == 1


def test_long_espeak_data_refreshed_on_change(monkeypatch, tmp_path):
    import espeakng_loader

    from narrate import phonetics

    src = _fake_espeak_dir(tmp_path, 165)
    tools = tmp_path / "t"
    monkeypatch.setenv("NARRATE_TOOLS", str(tools))
    monkeypatch.setattr(espeakng_loader, "get_data_path", lambda: str(src))

    copied = Path(phonetics.ensure_espeak_data())
    assert (copied / "phontab").read_bytes() == b"phontab-v1"

    (src / "phontab").write_bytes(b"phontab-v2-updated")
    copied_again = Path(phonetics.ensure_espeak_data())
    assert copied_again != copied
    assert copied_again.parent == tools and copied_again.name.startswith("espeak-")
    assert (copied_again / "phontab").read_bytes() == b"phontab-v2-updated"
    assert (copied / "phontab").read_bytes() == b"phontab-v1"


def test_symlink_resolving_over_limit_copied(monkeypatch, tmp_path):
    import espeakng_loader

    from narrate import phonetics

    real_src = _fake_espeak_dir(tmp_path, 175)
    link_src = tmp_path / "short-link"
    link_src.symlink_to(real_src)
    assert len(str(link_src)) < phonetics.ESPEAK_DATA_LIMIT

    tools = tmp_path / "t"
    monkeypatch.setenv("NARRATE_TOOLS", str(tools))
    monkeypatch.setattr(espeakng_loader, "get_data_path", lambda: str(link_src))

    result = Path(phonetics.ensure_espeak_data())
    assert result.parent == tools and result.name.startswith("espeak-")
    assert result.is_dir() and not result.is_symlink()
    assert (result / "phontab").read_bytes() == b"phontab-v1"
    monkeypatch.setattr(espeakng_loader, "get_data_path", lambda: str(real_src))
    assert Path(phonetics.ensure_espeak_data()) == result


def test_concurrent_ensure_espeak_data_copies_once(monkeypatch, tmp_path):
    import shutil
    import threading
    from concurrent.futures import ThreadPoolExecutor

    import espeakng_loader

    from narrate import phonetics

    src = _fake_espeak_dir(tmp_path, 170)
    tools = tmp_path / "t"
    monkeypatch.setenv("NARRATE_TOOLS", str(tools))
    monkeypatch.setattr(espeakng_loader, "get_data_path", lambda: str(src))

    copies = []
    real_copytree = shutil.copytree

    def spy_copytree(*args, **kwargs):
        if args[0] == src:
            copies.append(args[0])
        return real_copytree(*args, **kwargs)

    monkeypatch.setattr(shutil, "copytree", spy_copytree)

    workers = 8
    barrier = threading.Barrier(workers)

    def task():
        barrier.wait()
        return phonetics.ensure_espeak_data()

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(lambda _: task(), range(workers)))

    assert len(set(results)) == 1
    dest = Path(results[0])
    assert dest.parent == tools and dest.name.startswith("espeak-")
    assert len(copies) == 1


def test_deep_tools_dir_falls_back_to_short_dir(monkeypatch, tmp_path):
    import shutil

    import espeakng_loader

    from narrate import phonetics

    src = _fake_espeak_dir(tmp_path, 170)
    deep_tools = tmp_path / ("d" * 150)
    monkeypatch.setenv("NARRATE_TOOLS", str(deep_tools))
    monkeypatch.setattr(espeakng_loader, "get_data_path", lambda: str(src))

    result = Path(phonetics.ensure_espeak_data())
    try:
        assert len(str(result.resolve()).encode("utf-8")) < phonetics.ESPEAK_DATA_LIMIT
        assert (result / "phontab").read_bytes() == b"phontab-v1"
        assert not deep_tools.exists()
    finally:
        shutil.rmtree(result, ignore_errors=True)
        result.with_name(f".{result.name}.source").unlink(missing_ok=True)
        result.with_name(f".{result.name}.lock").unlink(missing_ok=True)


def test_phonemize_passes_espeak_config(monkeypatch, tmp_path):
    import espeakng_loader
    import kokoro_onnx.tokenizer

    from narrate import phonetics

    src = _fake_espeak_dir(tmp_path, 170)
    tools = tmp_path / "t"
    monkeypatch.setenv("NARRATE_TOOLS", str(tools))
    monkeypatch.setattr(espeakng_loader, "get_data_path", lambda: str(src))
    monkeypatch.setattr(phonetics, "_tokenizer", None)

    seen = []

    class FakeTokenizer:
        def __init__(self, espeak_config=None):
            seen.append(espeak_config)

        def phonemize(self, text, lang):
            return f"{lang}:{text}"

    monkeypatch.setattr(kokoro_onnx.tokenizer, "Tokenizer", FakeTokenizer)

    assert phonetics.phonemize("hello", "en-us") == "en-us:hello"
    assert len(seen) == 1
    dest = Path(seen[0].data_path)
    assert dest.parent == tools and dest.name.startswith("espeak-")
    assert (dest / "phontab").is_file()


def test_real_espeak_fails_raw_and_succeeds_via_narrate(tmp_path):
    import os
    import shutil
    import subprocess
    import sys

    import espeakng_loader

    long_parent = tmp_path / ("x" * 155)
    long_parent.mkdir()
    long_data = long_parent / "espeak-ng-data"
    shutil.copytree(espeakng_loader.get_data_path(), long_data)
    assert len(str(long_data)) >= 165

    raw_fail = subprocess.run(
        [sys.executable, "-c",
         f"from kokoro_onnx.config import EspeakConfig; from kokoro_onnx.tokenizer import Tokenizer; "
         f"Tokenizer(EspeakConfig(data_path={str(long_data)!r})).phonemize('hello', 'en-us')"],
        capture_output=True, text=True,
    )
    assert raw_fail.returncode != 0

    tools = tmp_path / "t"
    env = {**os.environ, "NARRATE_TOOLS": str(tools)}
    fixed = subprocess.run(
        [sys.executable, "-c",
         f"import espeakng_loader; espeakng_loader.get_data_path = lambda: {str(long_data)!r}; "
         f"from narrate.phonetics import phonemize; print(phonemize('hello', 'en-us'))"],
        capture_output=True, text=True, env=env,
    )
    assert fixed.returncode == 0, fixed.stderr
    assert fixed.stdout.strip() == "həlˈoʊ"
    copies = list(tools.glob("espeak-*/phontab"))
    assert len(copies) == 1 and copies[0].is_file()


def test_distinct_long_sources_keep_separate_dirs(monkeypatch, tmp_path):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    import espeakng_loader

    from narrate import phonetics

    src1 = _fake_espeak_dir(tmp_path / "venv1", 170)
    src2 = _fake_espeak_dir(tmp_path / "venv2", 170)
    (src1 / "phontab").write_bytes(b"phontab-venv1")
    (src2 / "phontab").write_bytes(b"phontab-venv2")
    tools = tmp_path / "t"
    monkeypatch.setenv("NARRATE_TOOLS", str(tools))

    local = threading.local()
    monkeypatch.setattr(espeakng_loader, "get_data_path", lambda: local.path)

    workers = 8
    barrier = threading.Barrier(workers)

    def task(i: int) -> tuple[int, str]:
        local.path = str(src1 if i % 2 == 0 else src2)
        barrier.wait()
        return i % 2, phonetics.ensure_espeak_data()

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(task, range(workers)))

    group0 = {Path(p) for idx, p in results if idx == 0}
    group1 = {Path(p) for idx, p in results if idx == 1}
    assert len(group0) == 1 and len(group1) == 1
    dest1, dest2 = next(iter(group0)), next(iter(group1))
    assert dest1 != dest2
    assert dest1.parent == tools and dest2.parent == tools
    assert dest1.name.startswith("espeak-") and dest2.name.startswith("espeak-")
    assert (dest1 / "phontab").read_bytes() == b"phontab-venv1"
    assert (dest2 / "phontab").read_bytes() == b"phontab-venv2"


def test_pending_espeak_data_dir_tracks_source_state(monkeypatch, tmp_path):
    import espeakng_loader

    from narrate import phonetics

    tools = tmp_path / "t"
    monkeypatch.setenv("NARRATE_TOOLS", str(tools))

    short_src = _fake_espeak_dir(tmp_path / "short", phonetics.ESPEAK_DATA_LIMIT - 1)
    monkeypatch.setattr(espeakng_loader, "get_data_path", lambda: str(short_src))
    assert phonetics.pending_espeak_data_dir() is None

    long_src = _fake_espeak_dir(tmp_path / "long", 170)
    monkeypatch.setattr(espeakng_loader, "get_data_path", lambda: str(long_src))
    pending = phonetics.pending_espeak_data_dir()
    assert pending is not None and pending.parent == tools and pending.name.startswith("espeak-")

    copied = Path(phonetics.ensure_espeak_data())
    assert copied == pending
    assert phonetics.pending_espeak_data_dir() is None

    (long_src / "phontab").write_bytes(b"phontab-v2-updated")
    next_pending = phonetics.pending_espeak_data_dir()
    assert next_pending is not None and next_pending != copied
    assert (copied / "phontab").read_bytes() == b"phontab-v1"


def test_tools_dir_near_limit_falls_back_when_espeak_dir_exceeds_limit(monkeypatch):
    import shutil
    import tempfile

    import espeakng_loader

    from narrate import phonetics

    with tempfile.TemporaryDirectory() as raw_tmp:
        base = Path(raw_tmp).resolve()
        src = _fake_espeak_dir(base, 170)
        pad = phonetics.ESPEAK_DATA_LIMIT - len(str(base)) - 1 - 15
        assert pad > 0
        near_limit_tools = base / ("n" * pad)
        assert len(str(near_limit_tools).encode("utf-8")) < phonetics.ESPEAK_DATA_LIMIT
        monkeypatch.setenv("NARRATE_TOOLS", str(near_limit_tools))
        monkeypatch.setattr(espeakng_loader, "get_data_path", lambda: str(src))

        assert phonetics.pending_espeak_data_dir() is None
        result = Path(phonetics.ensure_espeak_data())
        try:
            assert result.parent != near_limit_tools
            assert len(str(result.resolve()).encode("utf-8")) < phonetics.ESPEAK_DATA_LIMIT
            assert (result / "phontab").read_bytes() == b"phontab-v1"
            assert not near_limit_tools.exists()
        finally:
            shutil.rmtree(result, ignore_errors=True)
            result.with_name(f".{result.name}.source").unlink(missing_ok=True)
            result.with_name(f".{result.name}.lock").unlink(missing_ok=True)


def test_readonly_prefilled_tools_dir_without_stamp_is_ready(monkeypatch, tmp_path):
    import os
    import shutil

    import espeakng_loader

    from narrate import phonetics

    if not hasattr(os, "geteuid") or os.geteuid() == 0:
        pytest.skip("root can write anywhere")

    src = _fake_espeak_dir(tmp_path / "long", 170)
    tools = tmp_path / "t"
    tools.mkdir()
    monkeypatch.setenv("NARRATE_TOOLS", str(tools))
    monkeypatch.setattr(espeakng_loader, "get_data_path", lambda: str(src))

    dest, is_fallback = phonetics._espeak_data_dir(src)
    assert not is_fallback
    shutil.copytree(src, dest)
    dest.chmod(0o555)
    tools.chmod(0o555)
    try:
        assert phonetics.pending_espeak_data_dir() is None
        assert phonetics.ensure_espeak_data() == str(dest)
    finally:
        tools.chmod(0o755)
        dest.chmod(0o755)
