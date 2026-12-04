# Edit Recorder

A macOS menu-bar tool for video editors. When you start it, it records how you edit in Final Cut Pro or
DaVinci Resolve and turns the session into a draft step-by-step procedure (SOP) plus a list of repeated
actions that could be automated.

**Status: early.** Built for one studio's daily editing and now being generalized. Expect rough edges.

## What it records (only after you press Start, only while an editing app is in front)
- Edit action names from the Final Cut Pro Undo menu
- Keyboard shortcuts, single keys outside text fields, and clicks with control names
- Screenshots of the editing window every few seconds
- Optional voice narration, transcribed locally with whisper.cpp

Typed text and field values are not logged, and nothing is recorded while macOS secure input is on.
The tool makes no network requests. Screenshots can still show anything visible in the editing window.

## Requirements
- macOS, Python 3 with `pyobjc` (Cocoa, Quartz, ApplicationServices)
- Accessibility, Input Monitoring and Screen Recording permissions
- Optional narration: `ffmpeg` and `whisper-cli` from Homebrew, plus a whisper.cpp model

## Run
    python3 editrec.py

Settings (environment variables): `EDITREC_DIR` (where sessions are saved),
`EDITREC_WHISPER_MODEL` (model file for narration).
