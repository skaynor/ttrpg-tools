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
