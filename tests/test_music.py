from concurrent.futures import ThreadPoolExecutor
import errno
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import wave

import numpy as np
import pytest

from narrate import media, music
from narrate.build import Builder, BuildError
from narrate.cli import main
from narrate.script import parse_file
from narrate.tts import SilentSynth


@pytest.fixture(scope="module")
def rendered(tmp_path_factory):
    import os

    tools = tmp_path_factory.mktemp("tools")
    old = os.environ.get("NARRATE_TOOLS")
    os.environ["NARRATE_TOOLS"] = str(tools)
    try:
        # ffmpeg itself stays where it is: resolve it before switching tools dirs
        yield {name: music.track(name) for name in music.TRACKS}
    finally:
        if old is None:
            os.environ.pop("NARRATE_TOOLS")
        else:
            os.environ["NARRATE_TOOLS"] = old


@pytest.mark.parametrize("name", music.TRACKS)
def test_tracks_render_as_quiet_loops(rendered, name):
    audio = media.decode_audio(rendered[name], music.SR)
    assert len(audio) / music.SR > 15
    assert media.loudness(audio, music.SR) == pytest.approx(music.LEVEL_LUFS, abs=1.0)


def test_rendering_is_deterministic():
    assert np.array_equal(music.ukulele_1(), music.ukulele_1())


def test_user_recordings_take_precedence(tmp_path, monkeypatch):
    own = tmp_path / "corporate-1.mp3"
    own.write_bytes(b"not really an mp3")
    monkeypatch.setenv("NARRATE_MUSIC_DIR", str(tmp_path))
    assert music.track("corporate-1") == own


def test_builtin_track_plays_under_a_script(tmp_path):
    script = tmp_path / "s.md"
    script.write_text("---\nsize: 320x180\nbackground: ukulele-1 fade-in\n---\n\n```\nHi\n```\n\n(duration: 3)\n")
    result = Builder(parse_file(script), SilentSynth(), log=lambda _: None).build(tmp_path / "out.mp4")
    assert not any("ukulele" in n for n in result.notes)
    audio = media.decode_audio(result.video, music.SR)
    assert float(np.sqrt(np.mean(audio[-music.SR:] ** 2))) > 0.003  # music is audible


# A build's background music is ready before it spends anything (#90): a problem with it used to surface
# only once every scene and overlay was captured, and all of that was lost.


class Counting(SilentSynth):
    """Silent speech that records what it synthesises, several requests at a time as ElevenLabs does, so a
    build starts synthesising the whole script in the background before it plans the first scene."""

    concurrency = 4

    def __init__(self):
        self.spoken = []

    def synth(self, text, voice, speed, notes, only_cached=False):
        if only_cached:
            return None  # nothing is in the cache
        self.spoken.append(text)
        return super().synth(text, voice, speed, notes)


def unmakeable(project, monkeypatch):
    # The reported error. From the command line, a music folder that can't be written is now stopped first
    # by the start-up check (#89): this is a write that fails anyway, in a Builder used without that check,
    # or in a folder that changes after it.
    def refuse(name):
        raise PermissionError(13, "Permission denied", f"/cache/tools/music/v2/{name}.part")

    monkeypatch.setattr(music, "track", refuse)
    return "uplifting-2", r"background track uplifting-2 couldn't be made: \[Errno 13\] Permission denied"


def missing(project, monkeypatch):
    return "music.mp3", "background file not found: music.mp3"


def undecodable(project, monkeypatch):
    (project / "music.mp3").write_bytes(b"not really an mp3")
    return "music.mp3", "background music.mp3 couldn't be decoded: ffmpeg failed"


MUSIC_PROBLEMS = [unmakeable, missing, undecodable]


def with_music_problem(project, monkeypatch, problem):
    """A script whose background music has `problem`, and the error that should name it. An HTML scene and
    an overlay over the whole video are what a build captures frame by frame, the costly part."""
    source, message = problem(project, monkeypatch)
    (project / "page.html").write_text("<!doctype html><style>body{background:navy}</style>")
    path = project / "s.md"
    path.write_text(f"---\nsize: 320x180\nbackground: {source}\noverlay: page.html\n---\n\n"
                    "![](page.html)\n\nThe first scene.\n\n---\n\nThe second scene.\n")
    return parse_file(path), message


@pytest.mark.parametrize("scenes", [None, [2]], ids=["whole", "some-scenes"])
@pytest.mark.parametrize("problem", MUSIC_PROBLEMS)
def test_a_music_problem_stops_a_build_before_it_synthesises_or_captures(tmp_path, monkeypatch, problem, scenes):
    script, message = with_music_problem(tmp_path, monkeypatch, problem)
    synth, work = Counting(), tmp_path / "work"
    with pytest.raises(BuildError, match=message):
        Builder(script, synth, log=lambda _: None, scenes=scenes).build(tmp_path / "out.mp4", workdir=work)
    assert synth.spoken == []
    assert list(work.iterdir()) == []  # where every scene and overlay is captured


@pytest.mark.parametrize("problem", MUSIC_PROBLEMS)
def test_a_music_problem_stops_an_audio_build_before_it_synthesises(tmp_path, monkeypatch, problem):
    script, message = with_music_problem(tmp_path, monkeypatch, problem)
    synth = Counting()
    with pytest.raises(BuildError, match=message):
        Builder(script, synth, log=lambda _: None).build_audio(tmp_path / "out.mp3")
    assert synth.spoken == []


# wave.open on a file it can't open used to leave a half-made writer, which raised again as it was collected:
# pytest reports that as this warning, where the command line printed it as a traceback after the error
@pytest.mark.filterwarnings("error::pytest.PytestUnraisableExceptionWarning")
def test_a_track_that_cant_be_written_is_one_line_of_error(tmp_path, monkeypatch, capsys):
    media.ffmpeg()  # resolved before switching tools folders, so it isn't fetched again
    tools = tmp_path / "tools"
    part = tools / "music" / f"v{music.VERSION}" / "uplifting-2.part"

    def refuse(*args, **kwargs):
        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(part))

    monkeypatch.setenv("NARRATE_TOOLS", str(tools))
    monkeypatch.delenv("NARRATE_MUSIC_DIR", raising=False)
    monkeypatch.setattr(tempfile, "NamedTemporaryFile", refuse)
    with_music_problem(tmp_path, monkeypatch, lambda project, monkeypatch: ("uplifting-2", None))
    monkeypatch.chdir(tmp_path)
    assert main(["build", "s.md", "--tts", "silent", "-q"]) == 2
    error = f"[Errno {errno.EACCES}] {os.strerror(errno.EACCES)}: {str(part)!r}"
    assert capsys.readouterr().err.splitlines() == [
        f"error: s.md: background track uplifting-2 couldn't be made: {error}"]


def test_concurrent_processes_make_the_same_track(rendered, tmp_path):
    tools = tmp_path / "tools"
    env = {**os.environ, "NARRATE_TOOLS": str(tools), "NARRATE_FFMPEG": media.ffmpeg()}
    env.pop("NARRATE_MUSIC_DIR", None)
    code = (
        "import sys\n"
        "from narrate import music\n"
        "print('ready', flush=True)\n"
        "sys.stdin.readline()\n"
        "print(music.track(sys.argv[1]))\n"
    )
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", code, "ukulele-2"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, env=env,
        )
        for _ in range(4)
    ]
    try:
        for p in procs:
            assert p.stdout.readline().strip() == "ready"
        for p in procs:
            p.stdin.write("go\n")
            p.stdin.flush()
        outputs = []
        for p in procs:
            out, err = p.communicate(timeout=60)
            assert p.returncode == 0, err
            outputs.append(Path(out.strip()))
    finally:
        for p in procs:
            if p.poll() is None:
                p.kill()
                p.wait()
    expected = tools / "music" / f"v{music.VERSION}" / "ukulele-2.wav"
    assert outputs == [expected] * 4
    assert expected.read_bytes() == rendered["ukulele-2"].read_bytes()
    assert list(expected.parent.iterdir()) == [expected]
    assert (expected.stat().st_mode & 0o777) == 0o644


def test_concurrent_writers_do_not_collide(rendered, tmp_path, monkeypatch):
    tools = tmp_path / "tools"
    monkeypatch.setenv("NARRATE_TOOLS", str(tools))
    monkeypatch.delenv("NARRATE_MUSIC_DIR", raising=False)
    samples = music.SYNTHS["ukulele-2"]()
    monkeypatch.setitem(music.SYNTHS, "ukulele-2", lambda: samples)
    orig_writeframes = wave.Wave_write.writeframes
    barrier = threading.Barrier(4)

    def synced_writeframes(self, data):
        barrier.wait(timeout=15)
        return orig_writeframes(self, data)

    monkeypatch.setattr(wave.Wave_write, "writeframes", synced_writeframes)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: music.track("ukulele-2"), range(4)))
    expected = tools / "music" / f"v{music.VERSION}" / "ukulele-2.wav"
    assert results == [expected] * 4
    assert expected.read_bytes() == rendered["ukulele-2"].read_bytes()
    assert list(expected.parent.iterdir()) == [expected]
    assert (expected.stat().st_mode & 0o777) == 0o644


@pytest.mark.filterwarnings("error::pytest.PytestUnraisableExceptionWarning")
@pytest.mark.parametrize("stage", ["write", "replace"])
def test_failed_write_cleans_up_temp_file(tmp_path, monkeypatch, stage):
    tools = tmp_path / "tools"
    music_dir = tools / "music" / f"v{music.VERSION}"
    monkeypatch.setenv("NARRATE_TOOLS", str(tools))
    monkeypatch.delenv("NARRATE_MUSIC_DIR", raising=False)
    monkeypatch.setitem(music.SYNTHS, "ukulele-2", lambda: np.zeros(music.SR, dtype=np.float32))
    monkeypatch.setattr(media, "loudness", lambda audio, sr: -30.0)
    if stage == "write":
        def fail_write(self, data):
            raise OSError(errno.ENOSPC, "No space left on device")

        monkeypatch.setattr(wave.Wave_write, "writeframes", fail_write)
    else:
        orig_replace = os.replace

        def fail_replace(src, dst):
            if Path(src).parent == music_dir:
                raise OSError(errno.EPERM, "Operation not permitted")
            return orig_replace(src, dst)

        monkeypatch.setattr(os, "replace", fail_replace)
    with pytest.raises(OSError):
        music.track("ukulele-2")
    assert list(music_dir.iterdir()) == []


def no_ffmpeg(project, monkeypatch):
    """A music file that's fine, and no ffmpeg to decode it with."""
    with wave.open(str(project / "music.wav"), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(music.SR)
        w.writeframes(bytes(2 * music.SR))
    monkeypatch.setattr(media, "find_ffmpeg", lambda: ("none", None))
    monkeypatch.setattr(media, "ffmpeg", media.ffmpeg.__wrapped__)  # not the one found already: it looks again
    return "music.wav", "^no ffmpeg on PATH"


def test_no_ffmpeg_is_reported_as_itself_not_as_the_music(tmp_path, monkeypatch):
    script, message = with_music_problem(tmp_path, monkeypatch, no_ffmpeg)
    synth = Counting()
    with pytest.raises(media.MediaError, match=message):  # not a BuildError blaming music.wav
        Builder(script, synth, log=lambda _: None).build(tmp_path / "out.mp4")
    assert synth.spoken == []
