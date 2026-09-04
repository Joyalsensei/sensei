"""Check which environment variables are set for SENSEI."""
import os
import sys
from pathlib import Path
from dotenv import load_dotenv

# Load .env from project root
root = Path(__file__).resolve().parent
load_dotenv(root / ".env")

required = [
    "LIVEKIT_URL",
    "LIVEKIT_API_KEY",
    "LIVEKIT_API_SECRET",
    "GROQ_API_KEY",
    "GEMINI_API_KEY",
    "ELEVENLABS_API_KEY",
]
optional = [
    "SARVAM_API_KEY",
    "GOOGLE_TTS_CREDENTIALS",
    "LIVEKIT_WS_URL",
    "OPENROUTER_API_KEY",
    "SENSEI_STOCK_WATCHLIST",
    "SENSEI_WEATHER_ALERTS",
    "SENSEI_DEFAULT_LOCATION",
]

all_ok = True

print("=== REQUIRED ENV VARS ===")
for key in required:
    val = os.environ.get(key, "")
    if val:
        masked = val[:4] + "*" * max(0, len(val) - 8) + val[-4:] if len(val) > 8 else "***"
        print(f"  [OK]  {key} = {masked}")
    else:
        print(f"  [MISSING]  {key} = NOT SET")
        all_ok = False

print()
print("=== OPTIONAL ENV VARS ===")
for key in optional:
    val = os.environ.get(key, "")
    if val:
        masked = val[:4] + "*" * max(0, len(val) - 8) + val[-4:] if len(val) > 8 else "***"
        print(f"  [OK]  {key} = {masked}")
    else:
        print(f"  [--]  {key} = not set (optional)")

print()
if all_ok:
    print("-> All required env vars are set!")
else:
    print("-> Some required env vars are MISSING!")
    sys.exit(1)
