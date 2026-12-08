# video-maker

C (SDL2) GUI that compiles a folder of sounds + one image into a single mp4
(1 h by default), with sound events at random timestamps. The pipeline itself is
Python (`src/video/`), driven by ffmpeg.

## Commands

```bash
# Linux deps (Debian/Ubuntu)
sudo apt install build-essential pkg-config libsdl2-dev libsdl2-ttf-dev ffmpeg python3-numpy

# build the GUI -> bin/video-maker
make -C src/gui

# run the GUI
./bin/video-maker
```

Windows (MSYS2 mingw64, SDL2 installed with pacman):

```bash
make -C src/gui \
  SDL_CFLAGS="-IC:/msys64/mingw64/include/SDL2" \
  SDL_LIBS="-LC:/msys64/mingw64/lib -lmingw32 -lSDL2main -lSDL2 -lSDL2_ttf"
```

The pipeline also runs standalone:

```bash
python3 src/video/main.py --folder sounds/ --image cover.png \
  --title "One hour interrupted" --length 1h --events 100 --gpu 0
```

Output goes to `output/<title>-<date-time>/` (`<title>.mp4`, `<title>-thumbnail.png`,
`timestamps.json`, `.pipeline.log`). `timestamps.json` lists every event: sound,
start, duration, effects, seed.

The thumbnail is a 1920x1080 still: "1hr of silence" on top, the image centred,
"interrupted by <keywords>" below. It can be made alone:

```bash
python3 src/video/thumbnail.py --image cover.png --keywords "rain, thunder" \
  --text-color "#ffcc00" --output thumb.png
```

## Tweaks

In the GUI:

| Field | Meaning |
| --- | --- |
| TITLE | title stored in the mp4 metadata |
| LENGTH | `1h`, `90m`, `3600`, `01:00:00` |
| EVENTS | number of sound events (one is always at second 1) |
| LIMIT | max appearances per sound |
| SEED | random seed, empty = new one each run |
| KEYWORDS | thumbnail caption: `interrupted by <keywords>` |
| TEXT COLOR | thumbnail text colour, hex (`#ffffff`) |
| SPECIALS / OVERRIDES | forced events / per-sound limits |
| CPU / GPU 0 / GPU 1 | encoder choice (falls back to CPU on failure) |
| EFFECTS | opens a second window with one checkbox per effect (all effects by default) |

On the command line: `--length --events --limit --seed --effects "a,b"`
(`--effects ""` = no effect at all) `--gpu cpu|0|1|auto --specials --overrides
--keywords --text-color --output-dir`.

In the code:

- `src/video/timeline.py` — `GAP_SECONDS` = 1 s minimum between two events
- `src/video/render.py` — `MANDATORY_START`, `VIDEO_WIDTH/HEIGHT/FPS`, `IMAGE_BOX`
- `src/video/thumbnail.py` — `HEADLINE`, `HEADLINE_SIZE/CAPTION_SIZE`, positions,
  `FONT_CANDIDATES` (or set `THUMBNAIL_FONT` to a .ttf)
- `src/video/audio_io.py` — `SAMPLE_RATE`, channels
- `src/video/effects.py` — the 32 effects (keep `EFFECT_NAMES` in `src/gui/main.c` in sync)
