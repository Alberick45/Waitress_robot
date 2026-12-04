import asyncio, os, shutil, subprocess
import edge_tts

# ---------- settings ----------
VOICE  = "en-US-JennyNeural"    # warm, friendly
# VOICE = "en-GB-SoniaNeural"   # British, polished
# VOICE = "en-NG-EzinneNeural"  # Nigerian English
# VOICE = "en-US-AriaNeural"    # bright, expressive

RATE   = "-5%"     # slightly slower = softer and more natural
PITCH  = "+2Hz"    # tiny lift = friendlier
VOLUME = "+30%"    # louder at the source
SKIP_EXISTING = True   # set False to regenerate every file
# ------------------------------

lines = [
    # ----- greeter robot (0001-0014) -----
    "Hello guys!",                           # 0001
    "Welcome!",                              # 0002
    "Welcome to the class.",                 # 0003
    "Good morning everyone.",                # 0004
    "Good afternoon everyone.",              # 0005
    "Please take a seat.",                   # 0006
    "Thank you, goodbye!",                   # 0007
    "I have a question.",                    # 0008
    "Hello, welcome. How can I help you?",   # 0009
    "Good evening everyone.",                # 0010
    "Hello sir, welcome.",                   # 0011
    "Hello ma'am, welcome.",                 # 0012
    "Please wait a moment.",                 # 0013
    "Thank you for coming.",                 # 0014

    # ----- waitress robot (0015+) -----
    "Delivering to table one.",              # 0015  table 1 = 14 + 1
    "Delivering to table two.",              # 0016
    "Delivering to table three.",            # 0017
    "Delivering to table four.",             # 0018
    "Delivering to table five.",             # 0019  table 5 = 14 + 5
    "Your order has arrived. Please collect it and press OK.",  # 0020
    "Excuse me, please.",                    # 0021
    "I'm lost. Please help me.",             # 0022
    "Returning to the kitchen.",             # 0023
    "On my way.",                            # 0024
    "My battery is low. Please charge me.",  # 0025
]

os.makedirs("sd", exist_ok=True)
os.makedirs("loud", exist_ok=True)

MIN_BYTES = 2000   # anything smaller than this is a failed or empty download

def good(path):
    return os.path.exists(path) and os.path.getsize(path) >= MIN_BYTES

async def make_one(i, text):
    out = f"sd/{i:04d}.mp3"
    tmp = out + ".part"
    for attempt in range(1, 6):
        try:
            await edge_tts.Communicate(
                text, VOICE, rate=RATE, pitch=PITCH, volume=VOLUME
            ).save(tmp)
            if os.path.getsize(tmp) < MIN_BYTES:
                raise RuntimeError("file too small")
            os.replace(tmp, out)      # only a complete file gets the real name
            return True
        except Exception as e:
            print(f"  try {attempt}/5 failed for {i}: {type(e).__name__}")
            if os.path.exists(tmp):
                os.remove(tmp)
            await asyncio.sleep(2 * attempt)
    return False

async def main():
    failed = []
    for i, text in enumerate(lines, start=1):
        out = f"sd/{i:04d}.mp3"
        if SKIP_EXISTING and good(out):
            continue
        if await make_one(i, text):
            print("made", i, text)
        else:
            failed.append(i)
    return failed

failed = asyncio.run(main())
if failed:
    print("\nCould not make tracks:", failed)
    print("Check your internet connection and run the script again.")
    raise SystemExit(1)

# ---- make them loud and DFPlayer-friendly ----
if shutil.which("ffmpeg") is None:
    print("\nffmpeg not found. Install it with: winget install ffmpeg")
    print("Then close and reopen the terminal and run this script again.")
else:
    for i in range(1, len(lines) + 1):
        name = f"{i:04d}.mp3"
        if SKIP_EXISTING and good(f"loud/{name}"):
            continue
        subprocess.run([
            "ffmpeg", "-y", "-loglevel", "error", "-i", f"sd/{name}",
            "-af", "adelay=200|200,loudnorm=I=-12:TP=-1.5:LRA=11",
            "-ar", "44100", "-ac", "2", "-b:a", "128k",
            f"loud/{name}"
        ], check=True)
        print("loud", name)
    print("\nDone. Copy everything from the 'loud' folder to the SD card.")