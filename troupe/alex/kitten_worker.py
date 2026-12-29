"""Offline KittenTTS Micro PCM producer for ALEX.

Runs in a dedicated Python environment. Face keeps one process warm for low
latency; stopping an active utterance terminates the process. Audio goes to
stdout at 24 kHz (framed in server mode).
"""
import json
import os
import re
import struct
import sys


def chunks(text, limit=160, first_limit=30):
    """Keep the FIRST piece very short (a few words) so playback starts fast; later pieces stream behind it."""
    text = re.sub(r"\bMr\.", "Mister", text.strip(), flags=re.I)
    text = re.sub(r"\bMrs\.", "Missus", text, flags=re.I)
    text = re.sub(r"\bDr\.", "Doctor", text, flags=re.I)
    sentences = re.split(r"(?<=[.!?])\s+(?=[\"“A-Z0-9])", text)
    first = True
    for sentence in sentences:
        sentence = sentence.strip()
        if first and len(sentence) > first_limit:
            cut = max(sentence.rfind(mark, 12, first_limit) for mark in (", ", "; ", ": "))
            if cut < 12:
                cut = sentence.rfind(" ", 12, first_limit)
            if cut > 0:
                yield sentence[:cut].strip()
                sentence = sentence[cut:].strip(" ,;:")
        first = False
        while len(sentence) > limit:
            cut = max(sentence.rfind(mark, 1, limit) for mark in (", ", "; ", ": "))
            if cut < limit // 2:
                cut = sentence.rfind(" ", 1, limit)
            if cut < 1:
                cut = limit
            yield sentence[:cut].strip()
            sentence = sentence[cut:].strip()
        if sentence:
            yield sentence


def main(args):
    serve = bool(args and args[0] == "--serve")
    if serve:
        args = args[1:]
    if len(args) != 3:
        raise SystemExit("usage: kitten_worker.py [--serve] MODEL_DIR VOICE SPEED")
    model_dir, voice, raw_speed = args
    speed = float(raw_speed)
    if not 0.8 <= speed <= 1.4:
        raise ValueError("speed must be between 0.8 and 1.4")
    import numpy as np
    import espeakng_loader
    from phonemizer.backend.espeak.wrapper import EspeakWrapper
    from kittentts.onnx_model import KittenTTS_1_Onnx

    EspeakWrapper.set_library(espeakng_loader.get_library_path())
    with open(os.path.join(model_dir, "config.json"), encoding="utf-8") as fh:
        cfg = json.load(fh)
    model = KittenTTS_1_Onnx(
        model_path=os.path.join(model_dir, cfg["model_file"]),
        voices_path=os.path.join(model_dir, cfg["voices"]),
        voice_aliases=cfg["voice_aliases"],
    )
    out = sys.stdout.buffer

    def audio_parts(text):
        for part in chunks(text):
            samples = model.generate(part, voice=voice, speed=speed)
            pcm = (np.clip(np.asarray(samples).reshape(-1), -1.0, 1.0) * 32767).astype("<i2")
            yield pcm.tobytes() + b"\0\0" * 1800  # 75 ms gap at 24 kHz

    if serve:
        out.write(b"READY\n")
        out.flush()
        for line in sys.stdin:
            text = json.loads(line).get("text", "").strip()
            for block in audio_parts(text):
                out.write(struct.pack("<I", len(block)))
                out.write(block)
                out.flush()
            out.write(struct.pack("<I", 0))
            out.flush()
        return 0

    text = sys.stdin.buffer.read().decode("utf-8", "replace").strip()
    if not text:
        return 0
    for block in audio_parts(text):
        try:
            out.write(block)
            out.flush()
        except BrokenPipeError:
            return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
