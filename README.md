# LocalVoice

![tests](https://github.com/MantiCorexn/LocalVoice/actions/workflows/tests.yml/badge.svg)

Private push-to-talk dictation for Windows. Hold a shortcut, speak, and let go. Your words are typed into
whatever app has the cursor. Speech recognition is OpenAI's Whisper model running **on your own CPU**.
Nothing you say leaves the PC.

## Install (Windows 10/11, 64-bit)

1. Right-click `LocalVoice.zip` › **Properties** › tick **Unblock** › **OK**. Without this, Windows warns about every file.
2. Right-click the zip › **Extract All…** › **Extract**.
3. Open the extracted `LocalVoice` folder and double-click **`install.bat`**.
   - If Python 3.12 isn't installed, the installer offers to install it with `winget`. Type `Y` and press Enter.
   - Pip then downloads about 300 MB. Every file is checked against the SHA-256 hash in `requirements.txt`.
   - Answer `Y`/`n` to the desktop shortcut question.
4. LocalVoice opens. On a fresh install it starts downloading the *Balanced* model (~480 MB). Progress shows under **Downloads**, and the status at the top right says **Ready** when it's done.

No administrator rights are needed. The app installs to `%LOCALAPPDATA%\Programs\LocalVoice`.
Settings and the log are in `%LOCALAPPDATA%\LocalVoice`. Models go to the **Download folder** you choose in the app (default: the same place).

## Use

| Action | What to do |
|---|---|
| Dictate | Click into any text box, **hold Ctrl + Alt + Space**, speak, release. |
| Long dictation, hands-free | **Tap** the shortcut once, speak, tap it again to finish. |
| Cancel | **Esc** while it's listening or transcribing. |
| Settings | Click the tray icon, or open LocalVoice from the Start menu. |
| Text didn't land? | Tray icon › **Copy last dictation**, then paste. |
| Light or dark look | LocalVoice window › **Behaviour** › **Theme**. |

## Downloads, storage and the GPU
- **Downloads** (in the LocalVoice window): every model has its own row with **Download / Pause / Resume / Cancel / Delete**,
  plus progress, speed and time left. Paused or interrupted downloads continue from the same byte, even after a restart.
  Only one download runs at a time; others wait in line.
- **Switching to a model that isn't downloaded** keeps you dictating with the best model you already have, and
  LocalVoice switches over by itself when the download finishes.
- **Download folder › Change…** picks another drive (e.g. `D:\LocalVoice`). LocalVoice offers to move what you already downloaded.
- **Processor: CPU / NVIDIA GPU.** GPU mode needs a one-time 528 MB download (NVIDIA cuBLAS, 735 MB on disk).
  Before using the GPU, LocalVoice tests it in a separate process. If the test fails, it falls back to the CPU and
  shows why, so a GPU problem can't crash the app. Switch back to **CPU** any time, e.g. while gaming.

### Getting the best accuracy
- **Microphone matters most.** A headset or USB mic beats a laptop's built-in mic.
- **Custom words:** add names and jargon (e.g. `AIUB, ASP.NET Core, NestJS`) so Whisper spells them right.
- **Accuracy setting:** *Balanced* (`small.en`) suits most PCs. *Accurate* (Whisper `large-v3-turbo`) is clearly
  better, especially at punctuating long dictations, but needs a fast CPU or the GPU.
- Whisper does not "learn your voice"; it's already trained on many accents. Speak in full phrases, not single words.

### Why English only?
Earlier versions also offered Bangla. In real-world testing, general Whisper models (from `small` up to
`large-v3-turbo`) produced Bangla too inaccurate to be useful: misheard words, regional pronunciation spelled
phonetically, and Bangla often mistaken for Hindi. Rather than ship a feature that doesn't work, LocalVoice now
focuses on doing English well. Models left on disk by older versions show up under **Downloads** as
*Old model (no longer used)* so you can delete them.

## Security & privacy design

- **Offline except for downloads you start:** models come from Hugging Face, the GPU library from PyPI, HTTPS only
  (redirects to plain HTTP are refused). Each model file is checked against the SHA-256 or Git hash in the publisher's file
  listing, pinned to one revision. The GPU package is pinned to one exact file and SHA-256 in the app's code. Only the two
  expected DLLs are extracted from it. The speech engine itself never touches the network. Model files are plain
  weights + JSON (no pickle), so they can't run code.
- **No keylogger hook:** the shortcut uses Win32 `RegisterHotKey`. Windows tells LocalVoice about that one key
  combination only, so the app can't see anything else you type.
- **Audio in RAM only:** the mic opens only while you dictate. Audio is never written to disk and its buffers are zeroed afterwards.
- **No transcript storage:** dictations are never logged or saved. The last one stays in memory for 5 minutes for *Copy last dictation*.
- **Clipboard untouched:** text is typed with `SendInput` (Unicode). The clipboard is never read or overwritten.
- **Never presses Enter/Tab:** line breaks become spaces, so a dictation can't send a message or submit a form by itself.
- **Hardened settings:** `settings.json` is validated field by field. Bad or tampered values fall back to defaults.
- **Supply chain:** exact versions, SHA-256 hash-pinned, binary wheels only (`--require-hashes --only-binary=:all:`).
- **Least privilege:** runs as your normal user. The local "open window" channel accepts one fixed command, from your Windows account only.

## Known limits
- Windows blocks typing into apps running **as administrator** (e.g. Task Manager). If one of those, or the
  desktop or LocalVoice's own window, is active when your text is ready, LocalVoice holds the text for 20 seconds
  and types it as soon as you click into a normal text box. Otherwise use *Copy last dictation*.
- Long dictations are split at natural pauses into pieces under 25 seconds, so every part gets punctuated and no
  word is cut at Whisper's 30-second window edge.
- Some games and remote-desktop windows ignore synthetic Unicode typing.
- Very short presses (< 0.35 s) count as a tap (hands-free mode), not a dictation.
- On a slow CPU, *Accurate* can take several seconds per sentence. Use the GPU, or switch to *Balanced* or *Fast*.
- GPU mode needs an NVIDIA driver that supports CUDA 12 (any driver from 2023 or later). If the GPU test fails, update the driver from nvidia.com.
- GPU files can't be deleted while LocalVoice has them loaded: switch to CPU, restart LocalVoice, then delete.

## Uninstall
**Settings › Apps › Installed apps › LocalVoice › Uninstall**, or run `uninstall.bat` from this folder.
It asks whether to also delete the downloaded models and settings. It only ever deletes the `models` and `gpu`
folders inside your chosen download folder, never the folder itself.

## Troubleshooting
- Logs (events and errors only, no transcripts): `%LOCALAPPDATA%\LocalVoice\app.log`
- "Shortcut already used by another app": open LocalVoice, click the shortcut box, press a different combo (e.g. Ctrl + Alt + D).
- Mic bar doesn't move in **Test**: Windows Settings › Privacy & security › Microphone › turn on *Let desktop apps access your microphone*.

## Credits & licenses
LocalVoice is MIT-licensed (see `LICENSE`). It builds on:
- [faster-whisper](https://github.com/SYSTRAN/faster-whisper) and [CTranslate2](https://github.com/OpenNMT/CTranslate2) (MIT)
- OpenAI Whisper models (MIT), converted by SYSTRAN, distil-whisper and Mobius Labs
- [Qt for Python / PySide6](https://doc.qt.io/qtforpython/) (LGPLv3), installed from PyPI, not bundled
- NVIDIA cuBLAS (NVIDIA license), downloaded by the user from PyPI on demand, never redistributed here
- silero-vad via faster-whisper (MIT), sounddevice/PortAudio (MIT)

## Development
```
python -m pip install --require-hashes --only-binary=:all: -r requirements.txt
python -m pip install pytest
python -m pytest -q tests
```
Tests cover settings validation, text clean-up, Win32 input structures, and the downloader
(resume, pause, cancel, checksum failures, path-traversal attempts) against a local fake server.
