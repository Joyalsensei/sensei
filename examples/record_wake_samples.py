"""Record training samples for the custom "SENSEI" wake word (FRIDAY 1+2).

The one missing piece of wake-by-name is the trained model: openWakeWord's
free Colab notebook trains a custom model from ~15 x 3 s recordings of you
saying the wake word. This script makes that 30-minute job painless:

    1. Record ~15 clips of you saying "SENSEI" (with a level meter, redo on
       too-quiet takes, variation tips between takes).
    2. It zips them and opens the openWakeWord Colab with the instructions.
    3. You upload the zip, train (~1 h free), download the .onnx and drop it
       at models/sensei.onnx (or point SENSEI_WAKE_MODEL at it).

Usage::

    uv run python examples/record_wake_samples.py
    uv run python examples/record_wake_samples.py --count 20 --check

Tip: say it the way you will actually summon her — "sen-say" — naturally,
varying pitch and distance. Record in your normal room, not a studio.

Everything is local; nothing is uploaded except by you to the Colab.
"""

from __future__ import annotations

import argparse
import time
import wave
import zipfile
from pathlib import Path

_SAMPLE_RATE = 16000  # openWakeWord expects 16 kHz mono
_OUT_DIR = Path(__file__).resolve().parent.parent / "voice_samples" / "wake"
_COLAB_URL = (
    "https://colab.research.google.com/github/dscripka/openWakeWord/blob/main/"
    "custom_wakeword_training.ipynb"
)

_TIPS = [
    "Say it naturally, like you're actually calling her: 'sen-say'.",
    "Vary the pitch a little between takes - high, low, normal.",
    "Move closer and further from the mic on different takes.",
    "Do one take while the TV or music is on (real-world noise).",
    "Keep each take to the wake word alone - one clean 'SENSEI'.",
]


def _record_clip(
    seconds: float,
    device: str | int | None,
    label: str,
) -> list[float] | None:
    """Record ``seconds`` of audio from the mic; return float samples.

    Shows a live level meter so the user can see they're being heard.
    Returns None if the user aborts (Ctrl+C during a take).
    """
    import sounddevice as sd

    blocks: list[list[float]] = []
    peak: list[float] = [0.0]
    expected = int(seconds * _SAMPLE_RATE)

    def _cb(indata, frames, time_info, status) -> None:
        mono = indata[:, 0]
        blocks.append(list(mono))
        peak[0] = max(peak[0], float((mono * mono).mean() ** 0.5))

    try:
        kwargs = {"samplerate": _SAMPLE_RATE, "channels": 1, "dtype": "float32", "blocksize": 1024}
        if device not in (None, ""):
            kwargs["device"] = device
        with sd.InputStream(callback=_cb, **kwargs):
            print(f"  REC {label}  (speak now...)")
            start = time.monotonic()
            while time.monotonic() - start < seconds:
                level = "|" * min(40, int(peak[0] * 140))
                print(f"\r  [{level:<40}] rms={peak[0]:.3f}   ", end="", flush=True)
                time.sleep(0.15)
            print()
    except KeyboardInterrupt:
        print("\n  (take aborted)")
        return None
    except Exception as exc:
        print(f"\n  Mic error: {exc}")
        return None
    samples = [s for b in blocks for s in b][:expected]
    return samples or None


def _write_wav(path: Path, samples: list[float]) -> None:
    import array

    pcm = array.array("h", (max(-1.0, min(1.0, s)) * 32767 for s in samples))
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(_SAMPLE_RATE)
        f.writeframes(pcm.tobytes())


def _rms(samples: list[float]) -> float:
    if not samples:
        return 0.0
    return float(sum(s * s for s in samples) / len(samples)) ** 0.5


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="record_wake_samples", description="Record training clips for the SENSEI wake word"
    )
    parser.add_argument("--count", type=int, default=15, help="how many clips (default 15)")
    parser.add_argument("--seconds", type=float, default=3.0, help="clip length (default 3 s)")
    parser.add_argument("--device", default=None, help="mic name fragment or index (default: system mic)")
    parser.add_argument("--name", default="sensei", help="output base name (default: sensei)")
    parser.add_argument("--no-browser", action="store_true", help="don't auto-open the Colab")
    parser.add_argument(
        "--check",
        action="store_true",
        help="audio sanity check: record a few seconds and print the level, then exit",
    )
    args = parser.parse_args()

    print("==============================================================")
    print("  SENSEI wake-word sample recorder (openWakeWord training)")
    print("==============================================================")

    # ── Audio sanity check ─────────────────────────────────────────────
    if args.check:
        print("\n[check] Recording 3 s of room audio to test the mic...")
        samples = _record_clip(3.0, args.device, "TEST")
        if samples is None:
            print("[check] FAILED - could not record. Pick another mic with --device.")
            raise SystemExit(1)
        rms = _rms(samples)
        ok = rms >= 0.01
        print(f"[check] RMS level: {rms:.3f} -> {'OK (you can speak)' if ok else 'LOW - speak up or fix the mic'}")
        raise SystemExit(0 if ok else 1)

    out = _OUT_DIR
    out.mkdir(parents=True, exist_ok=True)
    print(f"\nSaving clips to: {out}")
    print("Saying the wake word: 'SENSEI' (pronounced 'sen-say').")
    for tip in _TIPS:
        print(f"  - {tip}")
    print("Press Enter to record each take. 'q' quits, 's' skips a take.")
    print("(If a take is too quiet you'll be asked to redo it.)\n")

    clips: list[Path] = []
    quiet_floor = 0.012  # RMS below this = too quiet to train on
    while len(clips) < args.count:
        n = len(clips) + 1
        try:
            key = input(f"  [{n}/{args.count}] Enter to record (q=quit, s=skip) > ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("\nStopped early.")
            break
        if key == "q":
            break
        if key == "s":
            continue
        samples = _record_clip(args.seconds, args.device, f"{n}/{args.count}")
        if samples is None:
            continue
        rms = _rms(samples)
        if rms < quiet_floor:
            print(f"  Too quiet (rms={rms:.3f}) - say it louder and closer, please redo.")
            continue
        path = out / f"{args.name}_{n:02d}.wav"
        _write_wav(path, samples)
        clips.append(path)
        print(f"  Saved {path.name} (rms={rms:.3f})")

    if not clips:
        print("\nNo clips recorded - nothing to do. Run it again when ready.")
        raise SystemExit(1)

    # ── Tips file + zip for the Colab ──────────────────────────────────
    readme = out / "README.txt"
    readme.write_text(
        "SENSEI wake-word training clips\n"
        "===============================\n"
        "Use these with the openWakeWord custom training Colab:\n"
        "  " + _COLAB_URL + "\n\n"
        "- Name the custom model: sensei\n"
        "- Say the wake word as 'sen-say'\n"
        "After training, download the .onnx and save it as:\n"
        "  models/sensei.onnx  (project root)\n"
        "or set SENSEI_WAKE_MODEL to its path. Then restart the standby.\n",
        encoding="utf-8",
    )

    zip_path = out.parent / f"wake_{args.name}.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for clip in clips:
            zf.write(clip, clip.name)
        zf.write(readme, "README.txt")
    print(f"\nDone: {len(clips)} clips recorded and zipped -> {zip_path}")
    print("\nNext steps:")
    print("  1. Open the openWakeWord Colab (opening automatically...).")
    print(f"     {_COLAB_URL}")
    print("  2. Upload wake_sensei.zip, train with model name 'sensei' (~1 h, free).")
    print("  3. Download the trained .onnx and save it as models/sensei.onnx.")
    print("  4. Restart the standby: wake-by-name is live.")
    if not args.no_browser:
        import webbrowser

        webbrowser.open(_COLAB_URL)


if __name__ == "__main__":
    main()
