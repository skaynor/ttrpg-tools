# TTRPG Tools

[![AI:W WRITE](https://img.shields.io/badge/AI-WRITE-grey?style=flat&logoSize=auto&labelColor=13171f)](https://0rwx.com)

Set of scripts to help me with campaigns.

## Music downloader

`music-downloader/yt2opus` downloads the audio from YouTube videos as 96 kbps Opus files, named after the video title.

### Prerequisites (macOS)

Install [Homebrew](https://brew.sh) if you don't have it, then:

```sh
brew install yt-dlp ffmpeg
```

`yt-dlp` does the downloading and `ffmpeg` converts the audio to Opus.

### Usage

```sh
# Download one or more videos into the current directory
./music-downloader/yt2opus <url> [<url> ...]

# Download into a specific folder
OUT_DIR=~/Music/my-campaign ./music-downloader/yt2opus <url>

# Download every URL listed in a file (one per line)
xargs ./music-downloader/yt2opus < urls.txt

# Download the whole playlist a URL belongs to
./music-downloader/yt2opus --playlist <url>
```

By default, if a URL points to a video inside a playlist, only that video is downloaded. Add `-p` or `--playlist` to download the whole playlist instead. If one URL fails, the rest still download.

## Point buy calculator

`stat-calc/` is a D&D 5e "Low Start" point buy calculator. Every stat starts at 4 instead of 8, and there are two modes:

| Mode | Budget | Stat cap |
|---|---|---|
| 16-cap | 76 points | 16 |
| 17-cap | 76 points | 17 |

Raising a stat costs 1 point per step up to 10, 2 per step up to 14, 3 per step up to 16, and 4 to go from 16 to 17.

### Usage

- **Browser:** open `stat-calc/index.html`.
- **Terminal:** run `python3 stat-calc/point-buy.py`, pick a mode, then set stats with commands like `STR 16`. Type `done` to finish. `--test` checks the cost table against known 76-point arrays.
- **Shareable link:** create a Google Apps Script project and paste in `Code.gs`. Add an HTML file named `index` holding the contents of `index.html`. Then choose Deploy > New deployment > Web app, with "Execute as" set to Me and "Who has access" set to Anyone.

## Discord audio relay

`discord-audio-relay/` is a Discord bot you run on your own computer. It joins a voice channel and plays a mix of the audio sources you point it at, so music and sound effects come from the bot instead of from your own microphone. Everyone in the call can then right-click the bot and set its volume separately from your voice.

You control it from a page in your browser, which has a mixer and a list of voice channels. The mixer starts with one channel, and **Add channel** gives you more, up to 12. Each channel has its own source, volume and mute, and there is a master volume and **Mute all** for the whole mix. Muting fades out over half a second and unmuting fades back in. The bot only transmits while some channel is making sound.

A channel's source can be:

- **Any input device**, on macOS and Windows. This covers microphones and virtual audio cables such as VB-Cable or a Voicemeeter output.
- **A running app**, on macOS 14.2 or later. Pick Spotify, a browser, or "All apps except Discord" and the bot gets a copy of that audio. The app keeps playing through your speakers as normal, and no virtual audio device is needed.

### Prerequisites

- **macOS:** `brew install uv opus`. Capturing an app also needs Apple's command line tools (`xcode-select --install`), which Homebrew has already installed.
- **Windows:** `winget install astral-sh.uv`.

`uv` downloads Python and the bot's dependencies the first time you run it.

### Create the bot

1. Open the [Discord Developer Portal](https://discord.com/developers/applications) and create a new application.
2. On the **Bot** page, choose **Reset Token** and copy the token. The bot needs no privileged intents.

### Usage

```sh
# macOS
./discord-audio-relay/relay.py

# Windows
uv run discord-audio-relay\relay.py
```

The control page opens at <http://127.0.0.1:8765>. The first time, paste the bot token and use the **Add the bot to a server** link to invite it. After that, choose a source for the first mixer channel and press **Join** on a voice channel. Press Ctrl+C in the terminal to quit.

Use `--port` to change the port and `--no-browser` to stop the page opening by itself.

Add `--lan` to open the control page from another device on the same network, such as a phone. The relay prints the address to use. There is no password, so anyone on that network can control the mixer and move the bot; leave it off on networks you do not trust. The bot token can still only be changed on the computer running the relay.

The token and your mixer channels are saved in `discord-audio-relay/config.json`, which git ignores. Set `DISCORD_TOKEN` instead if you would rather not save the token.

### macOS permissions

- The first time you pick an app, macOS asks whether "Discord Audio Relay" may record this computer's audio. If you decline, the bot receives silence. Change it later in System Settings > Privacy & Security > Screen & System Audio Recording.
- The first time you pick an input device, macOS asks whether your terminal may use the microphone.

If you want a virtual output device on macOS instead of capturing an app, install [BlackHole](https://github.com/ExistentialAudio/BlackHole) with `brew install blackhole-2ch`, send audio to "BlackHole 2ch", and pick it as the source.

## Grid finder

`grid-finder/find-grid.py` works out the grid of a battle map image, so you do not have to count squares.

- If the map has a square grid, it reports how many squares the map is across and down and how many pixels each square is. A grid counts even when it is not drawn, as long as the walls and floors are visibly built on one.
- If it finds no grid, it reports how many squares the map would be at the standard 70 pixels per square. When that is not a whole number, it lists the common square sizes that do fit exactly.

```sh
# macOS
./grid-finder/find-grid.py cave.png ruins.jpg

# Windows
uv run grid-finder\find-grid.py cave.png ruins.jpg
```

```
cave.png  (2100 x 1540 px)
  Grid found: 30 x 22 squares, 70 px per square

ruins.jpg  (3000 x 2000 px)
  No grid found. At 70 px per square: 42.86 x 28.57 squares
  That is not a whole number of squares. Sizes that fit exactly: 50 px (60 x 40), 100 px (30 x 20), 200 px (15 x 10)
```

It needs `uv` (`brew install uv`, or `winget install astral-sh.uv` on Windows), which downloads the rest the first time.

- `--preview` saves a copy of each map with the grid drawn on it in pink, as `NAME.grid-preview.png` next to the original. Use it to check a result, especially one marked as faint.
- `--square PX` changes the square size assumed when no grid is found.

If the grid does not start at the corner of the image, the report also gives how far it is shifted, which is the grid offset to enter in a virtual tabletop. Only square grids are detected, not hex grids, and a very faint grid on a busy map can be missed.

## Roll20 character sheets

`roll20-sheets/` copies character sheets out of a Roll20 game into files: one JSON file with everything on the sheet, and one Markdown file that reads like a character sheet. It covers what Roll20's PDF export leaves out, such as feature and spell descriptions, inventory details and notes.

Roll20 has no API that reaches a game's characters from outside it, and Mod scripts cannot make network requests. So a Mod script writes the sheets into a GM-only handout, and you copy them from there.

It needs a Roll20 Pro subscription on the game's creator, because Mod scripts do. It works with any sheet, and gives the D&D 2024 sheet a full readable layout.

### Set up (once per game)

1. In the game's settings, open **Mod (API) Scripts**, choose **New Script**, paste in the contents of `roll20-sheets/sheet-export.js` and save.
2. On the same page, set the **Mod Script Sandbox** to **1.5**. The D&D 2024 sheet works out values such as max HP, AC and skill bonuses rather than storing them, and only sandbox 1.5 can ask it for them. On 1.0 the export still has everything the sheet stores.

### Export

1. In the game, as the GM, type one of these in chat:

   | Command | Exports |
   |---|---|
   | `!sheet-export` | every character a player controls |
   | `!sheet-export --all` | every character in the game |
   | `!sheet-export --selected` | the characters of the selected tokens |
   | `!sheet-export Name, Name` | characters by name |

2. Open the **Sheet Export** handout from the link it whispers to you, choose **Edit**, select all of the text and copy it.
3. Run:

   ```sh
   # macOS
   ./roll20-sheets/save-sheets.py

   # Windows
   python roll20-sheets\save-sheets.py
   ```

   It reads the clipboard and writes `NAME.json` and `NAME.md` for each character into `roll20-sheets/characters/`, which git ignores. Use `--out DIR` to write elsewhere, or pass the names of files that hold the copied text instead of using the clipboard.

A large export is split over several handouts, named **Sheet Export (1 of 3)** and so on. Copy each into its own file and pass all of them: `./roll20-sheets/save-sheets.py part1.txt part2.txt part3.txt`.

## Related projects

- [Elective Action Order](https://github.com/skaynor/ElectiveActionOrder): a Roll20 API script for popcorn initiative, where whoever has the current turn picks who acts next.
