# TTRPG Tools

[![AI:W WRITE](https://img.shields.io/badge/AI-WRITE-grey?style=flat&logoSize=auto&labelColor=13171f)](https://0rwx.com)

Set of scripts to help me with campaigns.

## Music downloader

`music_downloader/yt2opus` downloads the audio from YouTube videos as 96 kbps Opus files, named after the video title.

### Prerequisites (macOS)

Install [Homebrew](https://brew.sh) if you don't have it, then:

```sh
brew install yt-dlp ffmpeg
```

`yt-dlp` does the downloading and `ffmpeg` converts the audio to Opus.

### Usage

```sh
# Download one or more videos into the current directory
./music_downloader/yt2opus <url> [<url> ...]

# Download into a specific folder
OUT_DIR=~/Music/my-campaign ./music_downloader/yt2opus <url>

# Download every URL listed in a file (one per line)
xargs ./music_downloader/yt2opus < urls.txt

# Download the whole playlist a URL belongs to
./music_downloader/yt2opus --playlist <url>
```

By default, if a URL points to a video inside a playlist, only that video is downloaded. Add `-p` or `--playlist` to download the whole playlist instead. If one URL fails, the rest still download.

## Point buy calculator

`stat_calc/` is a D&D 5e "Low Start" point buy calculator. Every stat starts at 4 instead of 8, and there are three modes:

| Mode | Budget | Stat cap |
|---|---|---|
| 16-cap | 76 points | 16 |
| 17-cap | 76 points | 17 |
| 18-cap | 100 points | 18 |

Raising a stat costs 1 point per step up to 10, 2 per step up to 14, 3 per step up to 16, and 4 per step up to 18.

### Usage

- **Browser:** open `stat_calc/index.html`.
- **Terminal:** run `python3 stat_calc/point_buy.py`, pick a mode, then set stats with commands like `STR 16`. Type `done` to finish. `--test` checks the cost table against known 76-point arrays.
- **Shareable link:** create a Google Apps Script project and paste in `Code.gs`. Add an HTML file named `index` holding the contents of `index.html`. Then choose Deploy > New deployment > Web app, with "Execute as" set to Me and "Who has access" set to Anyone.

## Related projects

- [Elective Action Order](https://github.com/skaynor/ElectiveActionOrder): a Roll20 API script for popcorn initiative, where whoever has the current turn picks who acts next.
