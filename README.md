# SDR Trunk Transciber

Speech-to-text timeline for [SDRTrunk](https://github.com/DSheirer/sdrtrunk) P25 recordings on Windows, set up with NSW emergency services (Ambulance, Fire and Rescue NSW, NSW RFS) in mind.

> **Vibe coded with Claude.** This project was built by describing what I wanted to Claude, Anthropic's AI model. It's an early version, so review the code and test it before relying on it.


## Disclaimer
> **Vibe coded with Claude.** This project was built by describing what I wanted to Claude, Anthropic's AI model. It's an early version, so review the code and test it before relying on it.

The speech to text engine is not 100% reliable. This is due to the radio channels not having the best quality using P25 encoding.

## Future Releases

Please update these files with your own features that you would want or drop a comment and let me know what you would like added and I'll see what I can do!

## Purpose

Busy radio channels are hard to follow. SDR Trunk Transcriber turns SDRTrunk calls into a searchable text log, highlights priority messages and lets you replay, keep or discard recordings.

It's a hobby tool. **Don't use it for emergency response or safety decisions.** For emergencies call 000, and for official fire information use the NSW RFS.

## Features

- Local transcription with faster-whisper (audio isn't uploaded for transcription)
- Colour-coded priority messages, with a beep for priority 1
- Aliases from your SDRTrunk playlist (APCO-25 talkgroups, radio IDs and ranges)
- Extra aliases for spoken phrases
- Play, keep or discard recordings
- Settings window, dark theme and resizable layout
- Timeline saved to `timeline.csv`

## Requirements

- Windows 10 or 11
- Python 3.12
- SDRTrunk, set up to decode P25 audio (including the JMBE library)
- Internet for installation and the first download of the speech model

## Installation

Download `scanner_timeline.py` and `rules.json` into the same folder, then run:

```
pip install faster-whisper sounddevice numpy "av<19"
python scanner_timeline.py
```
You may need to run `pip install "av<19"` if you have the below error when trying to transcribe audio

`av<19` matters: PyAV 19 causes an `unexpected keyword argument 'metadata_errors'` error with faster-whisper 1.2.1.

## SDRTrunk setup

1. Turn on **Record** for the aliases you want transcribed.
2. Turn on call event logging for your channels.

## First run

Click **Settings** and choose:

| Setting | What to select |
|---|---|
| Source | SDRTrunk recordings folder (recommended), or an audio input device |
| Recordings folder | Where SDRTrunk saves recordings |
| Event logs folder | Where SDRTrunk saves event logs |
| Kept messages folder | Any folder outside the recordings folder |
| Playlist file | Usually `SDRTrunk\playlist\default.xml` in your user folder |
| Alias list | The list for your radio system, or all lists |

Close Settings and press **Start**. Only calls recorded after you press Start are transcribed.

**Audio device mode** (for example with VB-Audio Cable) takes IDs from the latest log line, so they can be wrong when calls overlap. It has no recordings to play or keep.

## Using the timeline

| Action | How |
|---|---|
| Read the full message | Double-click the row |
| Play | **▶ Play**, right-click, or Space |
| Stop playback | **■ Stop audio** |
| Keep | **Keep Message** or right-click. Moves the recording to your kept folder |
| Discard | **Discard**, right-click, or Delete |

**Warning:** Discard permanently deletes a recording that's still in the SDRTrunk folder. It doesn't remove text already saved to `timeline.csv`. Discarding a kept message only removes the row.

## Priorities and aliases

Edit `rules.json`:

- `talkgroups` and `radios` override SDRTrunk names. Delete the `EXAMPLE` entries first.
- `spoken_aliases` adds a label after a matching phrase.
- `priorities` are regular expressions with an agency (`ANY`, `FRNSW`, `RFS` or `AMB`), a level (1 is highest) and a label.
- `vocabulary` gives the speech model words to expect, such as callsigns and suburbs.
- `audio_threshold` sets the trigger level in audio device mode.

The included priority codes are a starting point, not official references. The Ambulance entries are unverified, and the RFS ones are assumed. Adjust them to match what you hear.

## Build an .exe

```
pip install pyinstaller
pyinstaller --onedir --windowed --collect-all faster_whisper scanner_timeline.py
```

Copy `rules.json` into `dist\scanner_timeline`. Back it up before rebuilding.

## Limitations

Speech recognition will mishear callsigns, street names and noisy transmissions. A message without a priority highlight may still be urgent.

## Privacy and legal

Radio traffic can include names, addresses and patient details. Don't publish recordings or transcripts, and check the laws that apply to you. Never commit these to GitHub. Add them to `.gitignore`:

```
timeline.csv
settings.json
*.mp3
*.wav
```

This project isn't affiliated with SDRTrunk, Anthropic or any emergency service.
