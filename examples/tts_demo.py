"""SENSEI × Kyutai Pocket TTS — local voice demo.

Demonstrates the full integration flow:

  1. Initialise the engine once at startup (model + voice stay resident —
     never reloaded between turns).
  2. Voice selection: "fantine" (default), "jane", "cosette" — or any
     local .wav to clone a voice.
  3. speak()            — text → speech, played through your speakers.
  4. stream_llm_response() — low-latency speech while an LLM reply streams
     (speech starts at the first sentence, before the reply finishes).
  5. save_wav()         — write a file instead of (or in addition to) playing.

The first run downloads the model + voice sample (~400 MB, one-time).
Afterwards everything is fully offline.

Install once::

    pip install pocket-tts sounddevice
    # Linux only, to keep PyTorch CPU-only:
    pip install torch --index-url https://download.pytorch.org/whl/cpu

Usage::

    python examples/tts_demo.py --voice jane                 # hello + prompt loop
    python examples/tts_demo.py --text "Opening the news, boss." --save out.wav
    python examples/tts_demo.py --llm                        # streaming LLM loop
    python examples/tts_demo.py --list-voices
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

# Allow running straight from a checkout without installing the package.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from sensei.tts_engine import PocketTTSEngine  # noqa: E402

_FAKE_REPLY = (
    "Good morning, boss. Markets were healthy overnight, tech is leading. "
    "Weather is clear and the news feed has three stories I flagged for you. "
    "I've checked your reminders too — nothing urgent, standing by."
)


def fake_llm_stream(prompt: str):
    """Stand-in for a real streaming LLM call (e.g. Gemini / OpenAI / Groq).

    Swap the body for your actual API call with ``stream=True``: it just
    needs to ``yield`` text fragments as they arrive. SENSEI's real pipeline
    uses the Gemini client already in ``sensei/config.py``.
    """
    for word in _FAKE_REPLY.split():
        yield word + " "
        time.sleep(0.02)  # pretend the model is still typing


def run_prompt_loop(engine: PocketTTSEngine) -> None:
    """Simple conversation loop: prompt → LLM stream → spoken reply."""
    print("\nConversation loop — type a prompt, hear SENSEI reply. "
          "Type 'quit' to exit.\n")
    while True:
        try:
            prompt = input("you> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not prompt:
            continue
        if prompt.lower() in ("quit", "exit"):
            break

        # ── The core integration point ─────────────────────────────────
        # Stream the LLM reply sentence-by-sentence: speech starts as soon
        # as the first sentence completes (~200 ms synth latency per
        # sentence), while the rest of the reply is still being generated.
        engine.stream_llm_response(fake_llm_stream(prompt))


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="tts_demo",
        description="SENSEI × Pocket TTS local voice demo",
    )
    parser.add_argument(
        "--voice",
        default=None,
        help="PocketTTS voice (default: jane; try cosette/fantine) — or a "
        ".wav/.safetensors path to clone/cache a custom voice",
    )
    parser.add_argument("--text", help="Speak this text once, then exit")
    parser.add_argument(
        "--save", metavar="WAV", help="Also save the utterance to this .wav file"
    )
    parser.add_argument(
        "--llm", action="store_true", help="Run the streaming conversation-loop demo"
    )
    parser.add_argument(
        "--no-quantize", action="store_true",
        help="Load fp32 instead of int8 (higher quality, ~2× the RAM)",
    )
    parser.add_argument("--list-voices", action="store_true", help="List pre-made voices")
    args = parser.parse_args()

    if args.list_voices:
        print("Pre-made English voices (female voices first):")
        for voice in PocketTTSEngine.available_voices():
            print(f"  {voice}")
        return

    # ── Startup: load the model ONCE and keep it resident ─────────────
    engine = PocketTTSEngine(
        voice=args.voice,
        quantize=not args.no_quantize,
    )
    engine.load()  # first run downloads ~400 MB; afterwards instant
    print(f"PocketTTS ready — voice: {engine.voice}  "
          f"{engine.sample_rate} Hz  int8={engine.quantize}")

    if args.text:
        engine.speak(args.text)
        if args.save:
            path = engine.save_wav(args.text, args.save)
            print(f"Saved: {path}")
        return

    # Say hello so you can judge the voice immediately.
    engine.speak("Hello boss. SENSEI here, now speaking with Kyutai's "
                 "Pocket TTS voice — fully local, fully offline.")

    if args.llm:
        run_prompt_loop(engine)
    else:
        # One-shot prompt loop without the fake LLM — just echo your text.
        print("\nType something and SENSEI will say it. 'quit' to exit.\n")
        while True:
            try:
                line = input("you> ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                break
            if not line:
                continue
            if line.lower() in ("quit", "exit"):
                break
            engine.speak(line)


if __name__ == "__main__":
    main()
