"""Listens to the recorded narration: ``.venv-tts\\Scripts\\python.exe evals/lesson_lab/hear.py moon Aiden Vivian``.

It does two things with a speech recogniser (Whisper). It writes into ``clips/index.json`` when each word is spoken, from
which the player knows when to change the picture. And it compares what it hears with the text, letter by letter, since
Qwen now and then babbles or drops a word; what differs is printed with the clip's name for ``voice.py --only``. A
recogniser errs too: a finding is a reason to listen. It runs in the speech environment, which has transformers; the
model is fetched once, about 1 GB, or read from ``--model``.
"""
import argparse
import difflib
import json
import re
import subprocess
import sys
from pathlib import Path

LAB = Path(__file__).resolve().parent
ROOT = LAB.parents[1]
sys.path.insert(0, str(ROOT / "src/podcast_automate"))

import numpy  # noqa: E402
import torch  # noqa: E402
from transcription_check import normalise  # noqa: E402
from transformers import WhisperForConditionalGeneration, WhisperProcessor  # noqa: E402

RATE = 16000
HUM = re.compile(r"\W*(h+m+|m+h+m*|mm+|[äe]h+m*)\b", re.IGNORECASE)  # Qwen likes to hum before a short sentence.
PIECE = 26 * RATE  # Whisper hears at most 30 seconds at once.
# Which parts of whisper-small follow the sound word by word; published by OpenAI, missing in some copies of the model.
HEADS = [[5, 3], [5, 9], [8, 0], [8, 4], [8, 7], [8, 8], [9, 0], [9, 7], [9, 9], [10, 5]]


def likeness(text, heard):
    """1 when the recogniser heard every letter; "Schnur geradeaus" for "Schnurgeradeaus" is no mistake."""
    return difflib.SequenceMatcher(a="".join(normalise(text)), b="".join(normalise(heard)), autojunk=False).ratio()


def samples(path, ffmpeg):
    raw = subprocess.run([ffmpeg, "-v", "error", "-i", str(path), "-f", "s16le", "-ar", str(RATE), "-ac", "1", "pipe:1"],
                         capture_output=True, check=True).stdout
    return numpy.frombuffer(raw, dtype=numpy.int16).astype(numpy.float32) / 32768


def loudness(sound, step=RATE // 100):
    """How loud each hundredth of a second is."""
    rows = sound[:len(sound) // step * step].reshape(-1, step)
    return numpy.sqrt((rows ** 2).mean(axis=1))


def pauses(level, least=0.16):
    """The silent stretches between words, as (from, to) in seconds."""
    quiet = level < max(0.004, 0.06 * numpy.percentile(level, 90))
    edges = numpy.flatnonzero(numpy.diff(numpy.concatenate(([0], quiet.astype(int), [0]))))
    return [(a / 100, b / 100) for a, b in edges.reshape(-1, 2) if (b - a) / 100 >= least]


def pieces(sound, silences):
    """Cuts a long passage in the middle of its pauses, so that no piece is too long for the recogniser."""
    cuts, start = [0], 0
    while len(sound) - start > PIECE:
        inside = [(b - a, round((a + b) / 2 * RATE)) for a, b in silences if start + PIECE // 3 < (a + b) / 2 * RATE < start + PIECE]
        start = max(inside)[1] if inside else start + PIECE
        cuts.append(start)
    return list(zip(cuts, [*cuts[1:], len(sound)], strict=True))


def hear(sound, silences, processor, model, language):
    """The words heard, as (word, seconds)."""
    found = []
    for start, end in pieces(sound, silences):
        batch = processor(sound[start:end], sampling_rate=RATE, return_tensors="pt", return_attention_mask=True)
        with torch.no_grad():
            out = model.generate(batch.input_features.to(model.device, model.dtype), attention_mask=batch.attention_mask.to(model.device),
                                 language=language, task="transcribe", return_token_timestamps=True, return_dict_in_generate=True)
        tokens = out["sequences"][0].tolist() if "sequences" in out else out.sequences[0].tolist()
        times = (out["token_timestamps"] if "token_timestamps" in out else out.token_timestamps)[0].tolist()
        special = set(processor.tokenizer.all_special_ids)
        word, begin, held = "", None, []
        for token, time in zip(tokens, times, strict=False):
            if token in special or token >= processor.tokenizer.convert_tokens_to_ids("<|0.00|>"):
                continue
            held.append(token)
            text = processor.tokenizer.decode(held)
            if "\ufffd" in text:  # Half of an umlaut; the rest is in the next token.
                begin = time if begin is None and not word else begin
                continue
            held = []
            if text.startswith(" ") and word:
                found.append((word, begin + start / RATE))
                word, begin = "", None
            word += text.strip()
            begin = time if begin is None else begin
        if word:
            found.append((word, begin + start / RATE))
    return found


def timing(text, heard, silences, length):
    """When each word of the text begins, as [position, seconds]: from the words heard, else in proportion between them."""
    said = [(match.start(), match.group()) for match in re.finditer(r"\S+", text)]
    plain = lambda word: "".join(normalise(word))  # noqa: E731
    pairs = difflib.SequenceMatcher(a=[plain(word) for _, word in said], b=[plain(word) for word, _ in heard], autojunk=False)
    known = {said[a + i][0]: heard[b + i][1] for a, b, size in pairs.get_matching_blocks() for i in range(size)}
    known.setdefault(0, 0.0)
    rows, last = [], 0.0
    marks = sorted(known) + [len(text)]
    for position, word in said:
        if position in known:
            time = known[position]
        else:
            before = max(mark for mark in marks if mark <= position)
            after = min(mark for mark in marks if mark > position)
            end = known.get(after, length)
            time = known[before] + (end - known[before]) * (position - before) / max(1, after - before)
        # A sentence begins where the pause before it ends; the recogniser is up to some tenths of a second off.
        if position and re.search(r"[.!?:,]\s*$", text[:position]):
            near = [b for a, b in silences if a - 0.35 < time < b + 0.35]
            time = min(near, key=lambda b: abs(b - time)) if near else time
        last = max(last, time)
        rows.append([position, round(last, 2)])
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("lesson")
    parser.add_argument("voices", nargs="+")
    parser.add_argument("--model", default="openai/whisper-small", help="a Whisper model, or the folder that holds one")
    options = parser.parse_args()
    folder = LAB / "lessons" / options.lesson
    lesson = json.loads((folder / "lesson.json").read_text(encoding="utf-8"))
    ffmpeg = next((str(path) for path in (ROOT / "tools/ffmpeg/bin").glob("ffmpeg*")), "ffmpeg")
    device, kind = ("cuda", torch.float16) if torch.cuda.is_available() else ("cpu", torch.float32)
    processor = WhisperProcessor.from_pretrained(options.model)
    # The plain attention: only it tells which sound a word was heard in.
    model = WhisperForConditionalGeneration.from_pretrained(options.model, use_safetensors=True, dtype=kind, attn_implementation="eager").to(device).eval()
    if not getattr(model.generation_config, "alignment_heads", None):
        model.generation_config.alignment_heads = HEADS
    for voice in options.voices:
        doubtful, times = [], {}
        rows = json.loads((folder / "clips/index.json").read_text(encoding="utf-8"))[voice]
        for text, row in rows.items():
            sound = samples(folder / "clips" / row["file"], ffmpeg)
            silences = pauses(loudness(sound))
            heard = hear(sound, silences, processor, model, lesson["language"][:2])
            words, length = " ".join(word for word, _ in heard), len(sound) / RATE
            times[text] = timing(text, heard, silences, length)
            same, pace, gap = likeness(text, words), len(text) / length, max((b - a for a, b in silences), default=0)
            if same < 0.92 or not 10.5 < pace < 20 or gap > 1.6 or HUM.match(words):
                doubtful.append((row["file"], pace, same, gap, text, words))
        # Read again before writing: the recorder may have added another voice in the meantime.
        index = json.loads((folder / "clips/index.json").read_text(encoding="utf-8"))
        for text, found in times.items():
            if index[voice].get(text, {}).get("file") == rows[text]["file"]:
                index[voice][text]["words"] = found
        (folder / "clips/index.json").write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
        print(f"{voice}: {len(rows)} passages heard and timed, {len(doubtful)} doubtful")
        for name, pace, same, gap, text, heard in doubtful:
            print(f"  {name}  {pace:.1f} characters a second, {same:.0%} alike, longest pause {gap:.1f} s\n    text:  {text}\n    heard: {heard}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
