"""Records a lesson's narration, each passage in one go: ``python evals/lesson_lab/voice.py moon --voices Aiden Vivian``.

By default the local Qwen model speaks (free, no key, about three times slower than real time on the operator's card);
``--engine elevenlabs`` uses the ElevenLabs key instead. ``--dry-run`` shows what would be recorded. Only new or changed
texts are recorded. The clips are git-ignored; the player offers every recorded voice and else the browser's own.
Afterwards run ``hear.py``: it finds out when each word is spoken, and names clips in which Qwen babbled, which
``--only <clip> … --seed 8`` records again.
"""
import argparse
import hashlib
import json
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path

LAB = Path(__file__).resolve().parent
ROOT = LAB.parents[1]
sys.path.insert(0, str(ROOT / "src"))

from podcast_automate.elevenlabs_speech import ElevenLabsSpeech, request_body  # noqa: E402
from podcast_automate.models import RuntimeSettings  # noqa: E402

LANGUAGES = {"de": "German", "en": "English"}
SEED = 7
TAKE_CHARACTERS = 1500  # Below the 2,000 characters ElevenLabs advises for one request.
STYLE = "warm, curious, unhurried"


def spoken(tell):
    """A passage without its {cues}, which mark where the picture changes."""
    return re.sub(r"\{\w+\}", "", tell)


def texts(lesson):
    """Every text the player may speak, in the order of the lesson, once each."""
    found = []

    def add(value):
        for text in value if isinstance(value, list) else [value]:
            if text and text not in found:
                found.append(text)

    for step in lesson["steps"]:
        add([spoken(step.get("tell", "")), step.get("explain")])
    add(lesson["explanation"]["model"])
    add([spoken(answer["say"]) for answer in lesson["answers"]])
    return found


# --- the local Qwen model -------------------------------------------------------------------------------------------
def qwen(rows, voice, language, seed=SEED):
    """Speaks the texts in the product's own Qwen worker and hands over each one as soon as it is done."""
    runtime = json.loads(RuntimeSettings().model_dump_json())
    snapshots = Path.home() / ".cache/huggingface/hub" / f"models--{runtime['tts_model'].replace('/', '--')}" / "snapshots"
    revisions = sorted(path.name for path in snapshots.glob("*")) if snapshots.is_dir() else []
    if not revisions:
        raise SystemExit("The local Qwen model is not installed; see docs/OPERATIONS.md, \"Set up local Qwen\".")
    python = next(path for path in (ROOT / ".venv-tts/Scripts/python.exe", ROOT / ".venv-tts/bin/python") if path.is_file())
    with tempfile.TemporaryDirectory(prefix="lesson_voice_", ignore_cleanup_errors=True) as temporary:
        folder = Path(temporary)
        request = {"runtime": {**runtime, "tts_revision": revisions[-1], "seed": seed}, "language": LANGUAGES[language[:2]],
                   "voices": {"guide": voice}, "cache_dir": str(folder / "takes"), "progress_file": str(folder / "progress.json"),
                   "segments": [{"segment_id": str(i), "speaker_id": "guide", "text": text} for i, text in enumerate(rows)]}
        (folder / "request.json").write_text(json.dumps(request, ensure_ascii=False), encoding="utf-8")
        begin = lambda: subprocess.Popen(  # noqa: E731
            [str(python), str(ROOT / "src/podcast_automate/qwen_worker.py"), "--request", str(folder / "request.json"),
             "--output", str(folder / "answer.json")],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        worker, given, seen, again = begin(), 0, None, 2
        try:
            while True:
                ended = worker.poll() is not None
                # Read once after each change, and not at once, since the worker may be writing again: on Windows it
                # cannot replace the file while it is open here. If it still fails, it goes on from the takes it kept.
                try:
                    changed = (folder / "progress.json").stat().st_mtime
                    fresh = not ended and time.time() - changed < 0.7
                    done = [] if changed == seen or fresh else json.loads((folder / "progress.json").read_text(encoding="utf-8"))["segments"]
                    seen = seen if fresh else changed
                except (OSError, ValueError):
                    done = []
                for segment in done[given:]:
                    with wave.open(segment["path"]) as stream:
                        yield rows[given], stream.readframes(stream.getnframes()), stream.getframerate()
                    given += 1
                if ended and given < len(rows) and again:
                    worker, again = begin(), again - 1
                elif ended:
                    break
                time.sleep(1)
        finally:
            if worker.poll() is None:
                worker.terminate()
        if given < len(rows):
            answer = folder / "answer.json"
            reason = json.loads(answer.read_text(encoding="utf-8")).get("error") if answer.is_file() else None
            raise SystemExit(f"Qwen stopped after {given} of {len(rows)} texts: {reason or 'no reason given'}")


def side_by_side(rows, workers, speak):
    """``speak`` in several workers at once; one alone leaves most of the graphics card idle."""
    done, failed = queue.Queue(), []

    def work(part):
        try:
            for row in speak(part):
                done.put(row)
        except (Exception, SystemExit) as error:  # noqa: BLE001 - raised again below, in the caller's thread.
            failed.append(error)
        done.put(None)

    parts = [part for part in (rows[i::workers] for i in range(workers)) if part]
    for part in parts:
        threading.Thread(target=work, args=(part,), daemon=True).start()
    for _ in parts:
        while (row := done.get()) is not None:
            yield row
    if failed:
        raise failed[0]


# --- ElevenLabs -----------------------------------------------------------------------------------------------------
def takes(rows):
    """The texts grouped into requests."""
    groups = [[]]
    for text in rows:
        if groups[-1] and sum(map(len, groups[-1])) + len(text) > TAKE_CHARACTERS:
            groups.append([])
        groups[-1].append(text)
    return [group for group in groups if group]


def cut(pcm, segments, count, rate=24000):
    """The PCM of each text of a take, cut in the middle of the silence between two turns (V-89 of the plan)."""
    starts, ends = {}, {}
    for row in segments:
        index = row["dialogue_input_index"]
        starts[index] = min(starts.get(index, 1e9), row["start_time_seconds"])
        ends[index] = max(ends.get(index, 0), row["end_time_seconds"])
    if sorted(starts) != list(range(count)):
        raise SystemExit("ElevenLabs did not return the times of every text; nothing was saved.")
    borders = [0.0] + [(ends[i] + starts[i + 1]) / 2 for i in range(count - 1)] + [len(pcm) / 2 / rate]
    frames = [min(len(pcm) // 2, round(border * rate)) for border in borders]
    return [pcm[frames[i] * 2:frames[i + 1] * 2] for i in range(count)]


def elevenlabs(rows, voice, language, speech, folder):
    for group in takes(rows):
        turns = [("guide", f"[{STYLE}] {text}" if i == 0 else text) for i, text in enumerate(group)]
        pcm, answer = speech.request(request_body(turns, {"guide": voice}, speech.model, language), folder)
        for text, part in zip(group, cut(pcm, answer["voice_segments"], len(group)), strict=True):
            yield text, part, 24000


# --- clips ----------------------------------------------------------------------------------------------------------
def save(pcm, rate, path, ffmpeg):
    """One steady gain for the whole passage: evening out its loudness would make every breath sound cut in."""
    trim = "silenceremove=start_periods=1:start_threshold=-50dB"
    sound = subprocess.run([ffmpeg, "-hide_banner", "-f", "s16le", "-ar", str(rate), "-ac", "1", "-i", "pipe:0", "-af",
                            "volumedetect", "-f", "null", "-"], input=pcm, capture_output=True, check=True).stderr.decode()
    mean, peak = (float(re.search(rf"{key}_volume: (-?[\d.]+)", sound)[1]) for key in ("mean", "max"))
    gain = min(-20 - mean, -1.5 - peak)
    subprocess.run([ffmpeg, "-v", "error", "-y", "-f", "s16le", "-ar", str(rate), "-ac", "1", "-i", "pipe:0", "-af",
                    f"{trim},areverse,{trim},afade=d=0.08,areverse,afade=d=0.02,volume={gain:.1f}dB,apad=pad_dur=0.25",
                    "-ar", "44100", "-b:a", "128k", str(path)], input=pcm, check=True)


def record(lesson_name, voice, engine, speak, ffmpeg, *, rows=None, only=()):
    """Records what is missing, or the clips named in ``only``, with ``speak(texts)``; only counts them when ``speak`` is None."""
    folder = LAB / "lessons" / lesson_name
    lesson = json.loads((folder / "lesson.json").read_text(encoding="utf-8"))
    clips = folder / "clips"
    index_file = clips / "index.json"
    wanted = rows or texts(lesson)
    name_of = {text: f"{voice}/{hashlib.sha256(f'{engine}|{voice}|{text}'.encode()).hexdigest()[:20]}.mp3" for text in wanted}
    missing = [text for text in wanted if name_of[text] in only or not only and not (clips / name_of[text]).is_file()]
    print(f"{voice}: {len(wanted)} texts, {len(missing)} to record with {sum(map(len, missing))} characters", flush=True)
    if speak is None:
        return
    (clips / voice).mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    for number, (text, pcm, rate) in enumerate(speak(missing) if missing else (), 1):
        save(pcm, rate, clips / name_of[text], ffmpeg)
        print(f"{voice} {number}/{len(missing)}: {len(pcm) / 2 / rate:.1f} s of speech, {time.monotonic() - started:.0f} s in", flush=True)
    index = json.loads(index_file.read_text(encoding="utf-8")) if index_file.is_file() else {}
    # When each word is spoken stays known only for clips that were not recorded again; hear.py finds out the rest.
    before = {row["file"]: row for row in index.get(voice, {}).values() if isinstance(row, dict)}
    index[voice] = {text: {"file": name_of[text]} if text in missing else before.get(name_of[text], {"file": name_of[text]}) for text in wanted}
    index_file.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("lesson")
    parser.add_argument("--engine", choices=("qwen", "elevenlabs"), default="qwen")
    parser.add_argument("--voices", nargs="+", default=["Aiden"], help="Qwen voice names, or ElevenLabs voice ids")
    parser.add_argument("--only", nargs="+", default=[], metavar="CLIP", help="record these clips again, named as hear.py prints them")
    parser.add_argument("--seed", type=int, default=SEED, help="another number makes Qwen speak differently")
    parser.add_argument("--workers", type=int, default=3, help="Qwen models side by side, 2.5 GB of graphics memory each")
    parser.add_argument("--dry-run", action="store_true")
    options = parser.parse_args()
    language = json.loads((LAB / "lessons" / options.lesson / "lesson.json").read_text(encoding="utf-8"))["language"]
    ffmpeg = next((str(path) for path in (ROOT / "tools/ffmpeg/bin").glob("ffmpeg*")), "ffmpeg")
    speech = None
    if options.engine == "elevenlabs" and not options.dry_run:
        from podcast_automate.key_store import SERVICE, Vault
        speech = ElevenLabsSpeech(Vault().backend().get_password(SERVICE, "elevenlabs") or None, model="eleven_v4")
        speech.require_key()
    for voice in options.voices:
        if options.dry_run:
            speak = None
        elif options.engine == "qwen":
            speak = lambda rows, voice=voice: side_by_side(  # noqa: E731
                rows, options.workers, lambda part: qwen(part, voice, language, options.seed))
        else:
            speak = lambda rows, voice=voice: elevenlabs(rows, voice, language, speech, LAB / "lessons" / options.lesson)  # noqa: E731
        record(options.lesson, voice, options.engine, speak, ffmpeg, only=options.only)


if __name__ == "__main__":
    main()
