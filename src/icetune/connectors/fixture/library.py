# SPDX-License-Identifier: GPL-3.0-or-later
"""Writes the fixture provider's test files: short tones as WAV, and library.json with their known tags.

  python -m icetune.connectors.fixture.library FOLDER

The same files come out every time. Nothing here is anyone's recording.
"""
import json
import math
import struct
import sys
import wave
from pathlib import Path

RATE = 16000
FORMAT = {"codec": "pcm", "container": "wav", "sample_rate": RATE, "bit_depth": 16, "channels": 1, "bitrate": 256,
          "lossless": True}
ALBUMS = [  # artist, album, year, genre, [(title, notes in Hz)]
    ("The Placeholders", "Test Tones", 2024, "Electronic", [
        ("Concert Pitch", [440]), ("Three Steps Up", [262, 294, 330]), ("Three Steps Down", [330, 294, 262])]),
    ("The Placeholders", "Chords, Broken", 2025, "Electronic", [
        ("Major", [262, 330, 392, 523]), ("Minor", [262, 311, 392, 523])]),
    ("Señor Übung", "Naïve Números", 2026, "Folk", [  # letters that go wrong when text is handled carelessly
        ("Übung Nº 1 – Ärger", [392, 440, 494]), ("静かな音", [196])]),
]


def tone(path: Path, notes: list[int], seconds_each: float) -> float:
    path.parent.mkdir(parents=True, exist_ok=True)
    frames = bytearray()
    for note in notes:
        count = int(RATE * seconds_each)
        for n in range(count):
            fade = min(1, n / 400, (count - n) / 400)  # no clicks between notes
            frames += struct.pack("<h", int(8000 * fade * math.sin(2 * math.pi * note * n / RATE)))
    with wave.open(str(path), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(RATE)
        f.writeframes(frames)
    return len(frames) / 2 / RATE


def write(folder: Path) -> dict:
    tracks = []
    for a, (artist, album, year, genre, songs) in enumerate(ALBUMS, 1):
        for n, (title, notes) in enumerate(songs, 1):
            file = f"album-{a}/{n:02}.wav"
            duration = tone(folder / file, notes, 1.0)
            tracks.append({"file": file, "title": title, "artist": artist, "album": album, "track": n, "year": year,
                           "genres": [genre], "isrc": f"ZZZ99{year % 100:02}{a:02}{n:03}", "duration": duration,
                           "license": "CC0-1.0", "format": FORMAT})
    tone(folder / "station/loop.wav", [523, 392, 330, 392], 0.5)
    library = {"tracks": tracks, "stations": [{"id": "loop", "title": "Loop FM", "tagline": "Four notes, for ever",
                                               "file": "station/loop.wav", "format": FORMAT}]}
    (folder / "library.json").write_text(json.dumps(library, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return library


if __name__ == "__main__":
    done = write(Path(sys.argv[1]))
    print(f"{len(done['tracks'])} tracks, {len(done['stations'])} station")
