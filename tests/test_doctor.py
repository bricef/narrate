import os
import sys

import pytest

from narrate import doctor, media
from narrate.cli import main
from narrate.doctor import SetupError, explain_browser_error
from narrate.frames import FrameRenderer


def test_explains_a_missing_browser():
    msg = "BrowserType.launch: Executable doesn't exist at /x/chrome-headless-shell\nLooks like Playwright was just installed"
    assert "playwright install chromium" in explain_browser_error(msg)


MISSING_BROWSER = "BrowserType.launch: Executable doesn't exist at /x/chrome-headless-shell"


def fake_install(monkeypatch, tmp_path, tool: bool, checkout: bool):
    """narrate run from an environment in tmp_path/env, a uv tool's or not, with a checkout beside it or not."""
    env, source = tmp_path / "env", tmp_path / "source"
    (env / "bin").mkdir(parents=True)
    (env / "bin" / "playwright").write_text("#!/bin/sh\n")
    (env / "bin" / "playwright").chmod(0o755)
    if tool:
        (env / "uv-receipt.toml").write_text("[tool]\n")
    source.mkdir()
    if checkout:
        (source / "uv.lock").write_text("")
    monkeypatch.setattr(sys, "prefix", str(env))
    monkeypatch.setattr(doctor, "CHECKOUT", source)
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.chdir(tmp_path)
    return env, source


def test_a_uv_tool_install_runs_its_own_playwright(monkeypatch, tmp_path):
    """`uv tool install` has no checkout to `uv run` in: Chromium comes from the tool's own playwright."""
    env, _ = fake_install(monkeypatch, tmp_path, tool=True, checkout=False)
    assert explain_browser_error(MISSING_BROWSER).endswith(f"Fix: {env}/bin/playwright install chromium")
    # --with-executables-from playwright puts it on PATH, as a link to the tool's own
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "playwright").symlink_to(env / "bin" / "playwright")
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:/usr/bin:/bin")
    assert explain_browser_error(MISSING_BROWSER).endswith("Fix: playwright install chromium")
    assert "Fix: playwright install-deps chromium" in explain_browser_error("error while loading shared libraries")


def test_a_uv_tool_install_of_a_checkout_runs_its_own_playwright(monkeypatch, tmp_path):
    env, _ = fake_install(monkeypatch, tmp_path, tool=True, checkout=True)
    assert explain_browser_error(MISSING_BROWSER).endswith(f"Fix: {env}/bin/playwright install chromium")


def test_a_checkout_runs_playwright_with_uv(monkeypatch, tmp_path):
    _, source = fake_install(monkeypatch, tmp_path, tool=False, checkout=True)
    monkeypatch.chdir(source)
    assert explain_browser_error(MISSING_BROWSER).endswith("Fix: uv run playwright install chromium")
    # Elsewhere, as the README's alias runs it
    monkeypatch.chdir(tmp_path)
    assert explain_browser_error(MISSING_BROWSER).endswith(f"Fix: uv run --project {source} playwright install chromium")


def test_explains_missing_libraries_and_names_them():
    msg = ("BrowserType.launch: Target page, context or browser has been closed\n"
           "/x/chrome-headless-shell: error while loading shared libraries: libatk-1.0.so.0: cannot open shared object file")
    text = explain_browser_error(msg)
    assert "system libraries are missing" in text and "install-deps" in text


def test_renderer_turns_launch_failures_into_setup_errors(monkeypatch, tmp_path):
    from playwright.sync_api import Error

    def broken_launch(playwright, args):
        raise SetupError(explain_browser_error("error while loading shared libraries: libgbm.so.1: x"))

    monkeypatch.setattr(doctor, "launch_chromium", broken_launch)
    with pytest.raises(SetupError, match="install-deps"):
        with FrameRenderer(64, 64, tmp_path):
            pass
    assert Error  # the real exception type the helper wraps


@pytest.mark.kokoro  # a fully set-up machine, models included
def test_doctor_passes_here(capsys):
    assert main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert "ok   chromium" in out and "ok   ffmpeg libx264 encoder" in out


def test_models_skips_ffmpeg_when_one_is_configured(monkeypatch, tmp_path):
    """The container image sets NARRATE_FFMPEG; `narrate models` mustn't fetch another 150 MB."""
    from narrate import cli, stt

    monkeypatch.setenv("NARRATE_FFMPEG", "/usr/local/bin/ffmpeg")
    monkeypatch.setattr(cli, "ensure_models", lambda: tmp_path)
    monkeypatch.setattr(stt, "ensure_model", lambda: tmp_path)
    monkeypatch.setattr(media, "ensure_ffmpeg", lambda: pytest.fail("downloaded ffmpeg"))
    assert main(["models"]) == 0


def test_models_skips_ffmpeg_where_narrate_has_none(monkeypatch, tmp_path, capsys):
    """On macOS, `narrate models` stopped at ffmpeg and never fetched the rest."""
    from narrate import cli, mermaid, stt

    fetched = []
    monkeypatch.delenv("NARRATE_FFMPEG", raising=False)
    monkeypatch.setenv("NARRATE_TOOLS", str(tmp_path))
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.setattr(media, "HOMEBREW_FFMPEG", ())
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(cli, "ensure_models", lambda: fetched.append("kokoro"))
    monkeypatch.setattr(stt, "ensure_model", lambda: fetched.append("stt"))
    monkeypatch.setattr(mermaid, "ensure", lambda: fetched.append("mermaid"))
    monkeypatch.setattr(media, "ensure_ffmpeg", lambda: pytest.fail("tried to download ffmpeg"))
    assert main(["models"]) == 0
    assert fetched == ["kokoro", "stt", "mermaid"]
    assert "Fix: brew install ffmpeg-full" in capsys.readouterr().err


def test_files_still_to_download_are_not_faults(monkeypatch, tmp_path):
    """A fresh install passes: ffmpeg and the Kokoro model download on the first build."""
    monkeypatch.delenv("NARRATE_FFMPEG", raising=False)
    monkeypatch.setenv("NARRATE_TOOLS", str(tmp_path))
    monkeypatch.setattr(sys, "platform", "linux")  # one with a managed ffmpeg
    monkeypatch.setattr(media.platform, "machine", lambda: "x86_64")
    ffmpeg, = doctor.check_ffmpeg()
    kokoro = doctor.check_kokoro()
    assert ffmpeg.ok and "first build" in ffmpeg.detail
    assert kokoro.ok and "first Kokoro build" in kokoro.detail


def test_finds_fonts_in_the_users_library(monkeypatch, tmp_path):
    """Where `brew install --cask font-dejavu` puts them; subtitles and contact sheets use find_font too."""
    monkeypatch.setenv("HOME", str(tmp_path))
    font = tmp_path / "Library" / "Fonts" / "NarrateTestSans.ttf"
    font.parent.mkdir(parents=True)
    font.touch()
    assert doctor.find_font("NarrateTestSans.ttf") == font


@pytest.mark.parametrize("system, fix", [("darwin", "brew install --cask font-dejavu"),
                                         ("linux", "install fonts-dejavu (or the DejaVu fonts for your OS)")])
def test_missing_fonts_say_how_to_install_them(monkeypatch, system, fix):
    monkeypatch.setattr(doctor, "find_font", lambda *names: None)
    monkeypatch.setattr(sys, "platform", system)
    check = doctor.check_fonts()
    assert not check.ok and check.fix == fix


# -- the ffmpeg a build will use (#93) ------------------------------------------

FULL = ("subtitles", "xfade", "rubberband")


def fake_ffmpeg(folder, version="9.0.2", filters=FULL, encoders=("libx264",)):
    """A script that answers doctor's three questions the way ffmpeg does."""
    folder.mkdir(parents=True, exist_ok=True)

    def listing(names):
        return "; ".join(f"echo ' ... {name}  V->V  about it'" for name in names) or ":"

    exe = folder / "ffmpeg"
    exe.write_text(f"""#!/bin/sh
case "$2" in
  -version) echo 'ffmpeg version {version} Copyright (c) 2000-2026 the FFmpeg developers' ;;
  -filters) {listing(filters)} ;;
  -encoders) {listing(encoders)} ;;
esac
""")
    exe.chmod(0o755)
    return exe


@pytest.fixture
def mac(tmp_path, monkeypatch):
    """A Mac, where narrate has no ffmpeg of its own; PATH is an empty folder to put one in.
    Homebrew's ffmpeg-full would be in tmp_path / "homebrew"."""
    monkeypatch.delenv("NARRATE_FFMPEG", raising=False)
    monkeypatch.setenv("NARRATE_TOOLS", str(tmp_path / "tools"))
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.setattr(media, "HOMEBREW_FFMPEG", (str(tmp_path / "homebrew" / "ffmpeg"),))
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(media.platform, "machine", lambda: "arm64")
    return tmp_path / "bin"


def test_no_ffmpeg_for_this_platform_is_a_fault(mac):
    """It used to say ffmpeg would download on the first build, which then failed."""
    ffmpeg, = doctor.check_ffmpeg()
    assert not ffmpeg.ok and "darwin/arm64" in ffmpeg.detail and ffmpeg.fix == "brew install ffmpeg-full"


def test_elsewhere_the_fix_is_narrate_ffmpeg(mac, monkeypatch):
    monkeypatch.setattr(sys, "platform", "freebsd14")
    ffmpeg, = doctor.check_ffmpeg()
    assert not ffmpeg.ok and ffmpeg.fix.startswith("set NARRATE_FFMPEG")


def test_checks_the_ffmpeg_on_path_where_narrate_has_none(mac):
    exe = fake_ffmpeg(mac)
    checks = doctor.check_ffmpeg()
    assert all(c.ok for c in checks) and len(checks) == 5
    assert checks[0].detail == f"ffmpeg version 9.0.2 Copyright (c) 2000-2026 the FFmpeg developers ({exe})"


def test_homebrews_plain_ffmpeg_lacks_libass_and_rubberband(mac):
    fake_ffmpeg(mac, filters=("xfade",))
    failed = {c.name: c.fix for c in doctor.check_ffmpeg() if not c.ok}
    assert set(failed) == {"ffmpeg subtitles filter (libass)", "ffmpeg rubberband filter (pitch)"}
    assert all("brew install ffmpeg-full" in fix for fix in failed.values())


def test_homebrews_ffmpeg_full_is_found_off_path(mac, tmp_path):
    fake_ffmpeg(mac, filters=("xfade",))
    brewed = fake_ffmpeg(tmp_path / "homebrew")
    checks = doctor.check_ffmpeg()
    assert all(c.ok for c in checks) and str(brewed) in checks[0].detail


def test_an_ffmpeg_older_than_narrates_fails(mac):
    fake_ffmpeg(mac, version="7.0.2")
    ffmpeg, *features = doctor.check_ffmpeg()
    assert not ffmpeg.ok and "older than 9.0" in ffmpeg.detail and "crashes" in ffmpeg.detail
    assert all(c.ok for c in features)


def test_a_build_from_git_has_no_version_to_compare(mac):
    fake_ffmpeg(mac, version="N-121000-g0123456789")
    assert all(c.ok for c in doctor.check_ffmpeg())


def test_narrate_ffmpeg_comes_first(mac, tmp_path, monkeypatch):
    fake_ffmpeg(mac, version="7.0.2")
    chosen = fake_ffmpeg(tmp_path / "chosen")
    monkeypatch.setenv("NARRATE_FFMPEG", str(chosen))
    ffmpeg, *_ = doctor.check_ffmpeg()
    assert ffmpeg.ok and str(chosen) in ffmpeg.detail


def test_where_narrate_has_its_own_the_fix_is_to_use_it(mac, tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("NARRATE_FFMPEG", str(fake_ffmpeg(tmp_path / "chosen", filters=("xfade", "subtitles"))))
    failed = [c for c in doctor.check_ffmpeg() if not c.ok]
    assert [c.name for c in failed] == ["ffmpeg rubberband filter (pitch)"]
    assert failed[0].fix.startswith("unset NARRATE_FFMPEG")


def test_a_missing_narrate_ffmpeg_is_a_fault(mac, tmp_path, monkeypatch):
    monkeypatch.setenv("NARRATE_FFMPEG", str(tmp_path / "nowhere" / "ffmpeg"))
    ffmpeg, = doctor.check_ffmpeg()
    assert not ffmpeg.ok and "nowhere" in ffmpeg.detail and "NARRATE_FFMPEG" in ffmpeg.fix


# -- a cache narrate can write to (#89) -----------------------------------------

needs_permissions = pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0,
                                       reason="root can write anywhere")


@pytest.fixture
def caches(tmp_path, monkeypatch):
    """Speech in cache/ and downloads in cache/tools/, as in the image. Yields the cache and
    a function that makes a folder read-only, until the test ends."""
    monkeypatch.setenv("NARRATE_CACHE", str(tmp_path / "cache"))
    monkeypatch.setenv("NARRATE_TOOLS", str(tmp_path / "cache" / "tools"))
    monkeypatch.setenv("NARRATE_FFMPEG", "ffmpeg")
    monkeypatch.setattr(doctor, "in_container", lambda: False)
    locked = []

    def lock(folder):
        folder.mkdir(parents=True, exist_ok=True)
        folder.chmod(0o555)
        locked.append(folder)

    yield tmp_path / "cache", lock
    for folder in locked:
        folder.chmod(0o755)


def test_a_fresh_cache_is_writable(caches):
    check = doctor.check_cache()
    assert check.ok and check.detail.endswith("writable")


@needs_permissions
def test_a_folder_narrate_cant_write_to_fails_with_the_fix(caches):
    root, lock = caches
    lock(root / "tts" / "kokoro")
    check = doctor.check_cache()
    assert not check.ok and f"can't write to {root / 'tts' / 'kokoro'}" in check.detail
    assert check.fix == f"sudo chown -R {os.geteuid()}:{os.getegid()} {root}"


@needs_permissions
def test_in_docker_the_fix_runs_chown_on_the_volume(caches, monkeypatch):
    root, lock = caches
    lock(root / "tools" / "music" / "v2")
    monkeypatch.setattr(doctor, "in_container", lambda: True)
    check = doctor.check_cache()
    assert not check.ok and "music" in check.detail
    assert check.fix.startswith("docker run --rm --user 0 -v narrate-cache:/cache --entrypoint chown ")
    assert check.fix.endswith(f" -R {os.geteuid()}:{os.getegid()} {root}")


def fill_tools(root, lock, *, but: str = ""):
    """Download everything ahead of time (except a file called `but`), then make the tools read-only."""
    from narrate import mermaid, music, phonetics, stt, tts

    tracks = root / "tools" / "music" / f"v{music.VERSION}"
    for path in [*(tts.model_dir() / f for f in tts.MODEL_FILES), mermaid.managed_script(),
                 *(tracks / f"{name}.wav" for name in music.SYNTHS), stt.model_dir() / "small" / "model.bin"]:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.name != but:
            path.touch()
    if but != "espeak-ng-data" and phonetics.pending_espeak_data_dir() is not None:
        phonetics.ensure_espeak_data()
    for folder in [root / "tools", *(p for p in (root / "tools").rglob("*") if p.is_dir())]:
        lock(folder)


@needs_permissions
def test_a_tools_folder_filled_ahead_of_time_can_be_read_only(caches, monkeypatch):
    monkeypatch.delenv("NARRATE_MERMAID_JS", raising=False)
    fill_tools(*caches)
    assert doctor.check_cache().ok


@needs_permissions
def test_but_not_while_something_is_still_to_fetch(caches, monkeypatch):
    monkeypatch.delenv("NARRATE_MERMAID_JS", raising=False)
    root, lock = caches
    fill_tools(root, lock, but="uplifting-2.wav")
    check = doctor.check_cache()
    assert not check.ok and str(root / "tools" / "music") in check.detail


@needs_permissions
def test_a_build_stops_before_it_starts(caches, capsys):
    root, lock = caches
    lock(root / "render")
    assert main(["build", "never-read.md"]) == 3
    err = capsys.readouterr().err
    assert err.startswith(f"setup problem: narrate can't write to {root / 'render'}") and "Fix: sudo chown" in err


def test_check_kokoro_phonemizer_offline(monkeypatch, tmp_path):
    monkeypatch.setenv("NARRATE_TOOLS", str(tmp_path / "t"))
    check = doctor.check_kokoro_phonemizer()
    assert check.name == "kokoro phonemizer"
    assert check.ok and "espeak-ng ready" in check.detail


def test_check_kokoro_phonemizer_with_long_data_path(tmp_path):
    import shutil
    import subprocess

    import espeakng_loader

    long_parent = tmp_path / ("p" * 155)
    long_parent.mkdir()
    long_data = long_parent / "espeak-ng-data"
    shutil.copytree(espeakng_loader.get_data_path(), long_data)

    tools = tmp_path / "t"
    env = {**os.environ, "NARRATE_TOOLS": str(tools)}
    proc = subprocess.run(
        [sys.executable, "-c",
         f"from pathlib import Path; "
         f"import espeakng_loader; espeakng_loader.get_data_path = lambda: {str(long_data)!r}; "
         f"from narrate.doctor import check_kokoro_phonemizer; "
         f"from narrate.phonetics import _espeak_data_dir; "
         f"expected = str(_espeak_data_dir(Path({str(long_data)!r}))[0]); "
         f"c = check_kokoro_phonemizer(); assert c.ok and expected in c.detail, c"],
        capture_output=True, text=True, env=env,
    )
    assert proc.returncode == 0, proc.stderr
    assert len(list(tools.glob("espeak-*/phontab"))) == 1


@pytest.mark.parametrize("exc, fix_fragment", [
    (ImportError("No module named 'kokoro_onnx'"), "reinstall narrate"),
    (PermissionError("Read-only file system"), "NARRATE_TOOLS"),
    (RuntimeError("failed to find espeak library"), "espeakng-loader"),
])
def test_check_kokoro_phonemizer_reports_failures_with_fixes(monkeypatch, exc, fix_fragment):
    from narrate import phonetics

    def boom(*args, **kwargs):
        raise exc

    monkeypatch.setattr(phonetics, "phonemize", boom)
    check = doctor.check_kokoro_phonemizer()
    assert not check.ok
    assert fix_fragment in check.fix


def test_check_kokoro_phonemizer_empty_output(monkeypatch):
    from narrate import phonetics

    monkeypatch.setattr(phonetics, "ensure_espeak_data", lambda: "/tmp/espeak-ng-data")
    monkeypatch.setattr(phonetics, "phonemize", lambda text, lang: "  ")
    check = doctor.check_kokoro_phonemizer()
    assert not check.ok and "no phonemes" in check.detail


def test_run_checks_includes_kokoro_phonemizer(monkeypatch):
    from narrate.doctor import Check

    monkeypatch.setattr(doctor, "check_ffmpeg", lambda: [Check("ffmpeg", True, "ok")])
    monkeypatch.setattr(doctor, "check_chromium", lambda: Check("chromium", True, "ok"))
    monkeypatch.setattr(doctor, "check_fonts", lambda: Check("fonts", True, "ok"))
    monkeypatch.setattr(doctor, "check_kokoro", lambda: Check("kokoro models", True, "ok"))
    monkeypatch.setattr(doctor, "check_kokoro_phonemizer", lambda: Check("kokoro phonemizer", True, "ok"))
    monkeypatch.setattr(doctor, "check_stt", lambda: Check("speech-to-text", True, "ok"))
    monkeypatch.setattr(doctor, "check_mermaid", lambda: Check("mermaid.js", True, "ok"))
    monkeypatch.setattr(doctor, "check_cache", lambda: Check("cache", True, "ok"))
    monkeypatch.setattr(doctor, "check_elevenlabs", lambda: Check("elevenlabs key", True, "ok"))
    assert "kokoro phonemizer" in [c.name for c in doctor.run_checks()]


@needs_permissions
def test_long_espeak_path_checks_tools_cache_writability(caches, monkeypatch, tmp_path):
    import espeakng_loader

    root, lock = caches
    long_src = tmp_path / ("e" * 155) / "espeak-ng-data"
    long_src.mkdir(parents=True)
    (long_src / "phontab").write_bytes(b"phontab")
    monkeypatch.setattr(espeakng_loader, "get_data_path", lambda: str(long_src))
    lock(root / "tools")
    check = doctor.check_cache()
    assert not check.ok and str(root / "tools") in check.detail


@needs_permissions
def test_a_tools_folder_filled_ahead_of_time_with_long_espeak_can_be_read_only(caches, monkeypatch, tmp_path):
    import espeakng_loader

    from narrate import phonetics

    monkeypatch.delenv("NARRATE_MERMAID_JS", raising=False)
    long_src = tmp_path / ("e" * 155) / "espeak-ng-data"
    long_src.mkdir(parents=True)
    (long_src / "phontab").write_bytes(b"phontab")
    monkeypatch.setattr(espeakng_loader, "get_data_path", lambda: str(long_src))
    fill_tools(*caches)
    assert doctor.check_cache().ok
    copied = phonetics.ensure_espeak_data()
    assert copied == str(phonetics._espeak_data_dir(long_src)[0])
