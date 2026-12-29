# ALEX local voice

ALEX uses [KittenTTS Micro 0.8](https://huggingface.co/KittenML/kitten-tts-micro-0.8) with the **Bruno** male voice. The [KittenTTS code](https://github.com/KittenML/KittenTTS) and this model are Apache 2.0 licensed. The 41 MB ONNX model runs on the CPU. Speech and phonemization stay on this machine; no model tokens or paid speech API are used.

From this repository, run `bin/install-kitten-voice` once. It creates a separate Python environment in `~/.troupe/alex/kitten-runtime`, downloads the three Micro model files to `~/.troupe/alex/kitten-micro`, verifies their SHA-256 checksums, and selects `tts_engine=kitten`. It installs only prebuilt wheels. Existing Piper settings are preserved as the fallback. The runtime occupies more disk space than the 41 MB model because Python packages include ONNX Runtime, eSpeak NG, and their dependencies.

When Face starts, `voice.warmup()` loads `kitten_worker.py` in the dedicated environment without making a model API call. `voice.speak(text)` sends text to that local worker over a framed pipe and relays 24 kHz PCM to the OS audio player (`paplay`/`aplay` on Linux, `sox`/`ffplay` elsewhere). Short sentence chunks start playback before the whole passage is synthesized. `kitten_speed=1.1` makes it brisk without changing the device sample rate. Stopping or replacing active speech terminates playback and synthesis; an idle worker stays warm until Face stops. The desktop listener ignores speaker echo while ALEX talks. On Home wake, ALEX acknowledges you before the news and weather pass finishes.

Change the pace with `troupe alex set kitten_speed 1.0` (range 0.8–1.4). Change the voice with `troupe alex set kitten_voice hugo` or another built-in name. Restore Piper directly with `troupe alex set tts_engine piper`. If Kitten is missing or fails, ALEX tries the configured Piper voice, then the OS voice (`spd-say` on Linux, `say` on macOS, SAPI on Windows).

ALEX speaks only if you allowed voice output in `alex setup`; otherwise replies stay on screen.

Home's Briefing and the System Guide's read-aloud buttons use this same local path. Face's optional chat reply read-aloud still uses the browser's voice. Speech recognition is a separate Vosk/Whisper or browser path; changing the speaker voice does not change how the wake word is recognized.

The model is not committed to this repository; each installation uses the one-time installer (Linux and macOS; on Windows use `tts_engine=sapi` or `auto`).
