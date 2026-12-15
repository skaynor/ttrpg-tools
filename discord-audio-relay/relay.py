#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = [
#     # discord.py 2.7 was written for davey 0.1. With davey 0.2 the voice
#     # encryption handshake never completes: the bot joins and shows as
#     # speaking, but nobody can hear it. Lift this pin once discord.py supports 0.2.
#     "davey>=0.1.4,<0.2",
#     "discord.py[voice]>=2.7.1,<2.8",
#     "numpy>=1.26",
#     "sounddevice>=0.5",
# ]
# ///
"""Relay a local audio input device into a Discord voice channel.

Run with `uv run relay.py`, then use the control page it opens in the browser
to build a mix and pick the voice channel. Each mixer channel plays one source:
any input device (a microphone or a virtual audio cable) or, on macOS, a
running app.
"""

from __future__ import annotations

import argparse
import asyncio
import ctypes.util
import ipaddress
import json
import logging
import os
import platform
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

import discord
import numpy as np
import sounddevice as sd
from aiohttp import web

HERE = Path(__file__).resolve().parent
CONFIG_PATH = HERE / "config.json"
INDEX_PATH = HERE / "index.html"
HELPER_SOURCE = HERE / "mac-app-audio.swift"
HELPER_PLIST = HERE / "mac-app-audio.plist"
HELPER_BINARY = HERE / ".build" / "mac-app-audio"
HELPER_SIGNING_ID = "local.ttrpg-tools.mac-app-audio"

# The bot's token. A token pasted into the control page, or DISCORD_TOKEN,
# takes priority over this one.
BOT_TOKEN = ""

# Sources are identified as "device:<name>" or "app:<bundle id>".
DEVICE_PREFIX = "device:"
APP_PREFIX = "app:"
SYSTEM_APP = "system"  # the helper's id for every app except Discord

# Discord wants 20 ms frames of 48 kHz, 16-bit, stereo PCM.
SAMPLE_RATE = 48000
CHANNELS = 2
FRAME_SAMPLES = 960
FRAME_BYTES = FRAME_SAMPLES * CHANNELS * 2
SILENCE = bytes(FRAME_BYTES)

# Jitter buffer: start playing once PRIME_BYTES are queued (100 ms, which
# trades a little delay for freedom from dropouts), and if the sound card runs
# faster than Discord's clock, trim back to TRIM_BYTES at MAX_BYTES.
PRIME_BYTES = FRAME_BYTES * 5
TRIM_BYTES = FRAME_BYTES * 6
MAX_BYTES = FRAME_BYTES * 15

# Opus encoder settings. discord.py's defaults (forward error correction with
# 15% expected packet loss) make libopus use its speech codec, which sounds
# heavily compressed on music. Turning FEC off keeps it on the music codec.
OPUS_SETTINGS = {"bitrate": 192, "fec": False, "expected_packet_loss": 0.05, "signal_type": "music"}

# The bot only transmits while some channel is louder than GATE_THRESHOLD (an
# int16 peak, about -60 dBFS), and for GATE_HOLD seconds afterwards. An idle
# app or virtual cable is pure digital silence, so the bot goes quiet between
# tracks.
GATE_THRESHOLD = 32
GATE_HOLD = 0.8

# Muting fades out over this long, and unmuting fades back in.
FADE_SECONDS = 0.5
FADE_STEP = (FRAME_SAMPLES / SAMPLE_RATE) / FADE_SECONDS  # fade progress per frame

MAX_VOLUME = 2.0
MAX_CHANNELS = 12

log = logging.getLogger("relay")


class UserError(Exception):
    """A problem to show to the person using the control page."""


def clamp_volume(value) -> float:
    try:
        return min(max(float(value), 0.0), MAX_VOLUME)
    except (TypeError, ValueError):
        raise UserError("Volume must be a number.") from None


def fade_step(fade: float, muted: bool) -> float:
    """Move a fade position (0 silent, 1 full) one frame towards its target."""
    return max(fade - FADE_STEP, 0.0) if muted else min(fade + FADE_STEP, 1.0)


def fade_gain(start: float, end: float):
    """The gain for one frame as a fade moves from `start` to `end`. Squaring
    the position makes the fade sound even rather than abrupt at the quiet end."""
    if start == end:
        return start**2
    ramp = np.linspace(start, end, FRAME_SAMPLES, endpoint=False, dtype=np.float32) ** 2
    return np.repeat(ramp, CHANNELS)  # the same gain for the left and right sample


def load_config() -> dict:
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def save_config(config: dict) -> None:
    CONFIG_PATH.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    if os.name == "posix":
        CONFIG_PATH.chmod(0o600)  # it holds the bot token


def load_opus() -> str | None:
    """Make sure discord.py can find libopus. Returns an error message if not."""
    if sys.platform == "win32" or discord.opus.is_loaded():
        return None  # discord.py ships its own libopus for Windows
    candidates = [
        ctypes.util.find_library("opus"),
        "/opt/homebrew/lib/libopus.dylib",
        "/usr/local/lib/libopus.dylib",
        "libopus.so.0",
    ]
    for candidate in candidates:
        if not candidate:
            continue
        try:
            discord.opus.load_opus(candidate)
            return None
        except OSError:
            continue
    if sys.platform == "darwin":
        return "The Opus library is missing. Install it with: brew install opus"
    return "The Opus library is missing. Install libopus with your package manager."


def host_api() -> int:
    """The PortAudio host API whose devices we list."""
    for index, api in enumerate(sd.query_hostapis()):
        if "WASAPI" in api["name"]:
            return index  # full device names and low latency on Windows
    return sd.default.hostapi


def list_devices() -> list[dict]:
    api = host_api()
    default_input = sd.query_hostapis(api)["default_input_device"]
    devices = [
        {
            "index": device["index"],
            "name": device["name"],
            "channels": device["max_input_channels"],
            "default": device["index"] == default_input,
        }
        for device in sd.query_devices()
        if device["hostapi"] == api and device["max_input_channels"] > 0
    ]
    return sorted(devices, key=lambda device: device["name"].casefold())


class AppAudio:
    """Per-app capture on macOS, done by the Swift helper next to this script.

    The helper taps the audio an app is playing without changing where it
    plays, so no virtual audio device is needed.
    """

    def __init__(self) -> None:
        self.supported = sys.platform == "darwin"
        self.ready = False
        self.note: str | None = None  # why app capture is unavailable, if it is
        self.apps: list[dict] = []

    def build(self) -> None:
        """Compile the helper if it is missing or out of date. Blocking."""
        if not self.supported:
            return
        version = tuple(int(part) for part in platform.mac_ver()[0].split(".")[:2])
        if version < (14, 2):
            self.note = "Capturing a single app needs macOS 14.2 or later."
            return
        sources = (HELPER_SOURCE, HELPER_PLIST)
        if HELPER_BINARY.exists() and all(HELPER_BINARY.stat().st_mtime >= f.stat().st_mtime for f in sources):
            self.ready = True
            return
        if subprocess.run(["xcode-select", "-p"], capture_output=True).returncode != 0:
            self.note = "To capture a single app, install Apple's developer tools: xcode-select --install"
            return
        HELPER_BINARY.parent.mkdir(exist_ok=True)
        # The plist is embedded so macOS can show the audio recording prompt.
        embed = ["-Xlinker", "-sectcreate", "-Xlinker", "__TEXT", "-Xlinker", "__info_plist"]
        commands = [
            ["swiftc", "-O", str(HELPER_SOURCE), "-o", str(HELPER_BINARY), *embed, "-Xlinker", str(HELPER_PLIST)],
            ["codesign", "--force", "--sign", "-", "--identifier", HELPER_SIGNING_ID, str(HELPER_BINARY)],
        ]
        for command in commands:
            result = subprocess.run(command, capture_output=True, text=True)
            if result.returncode != 0:
                log.error("%s failed:\n%s", command[0], result.stderr)
                HELPER_BINARY.unlink(missing_ok=True)
                self.note = "Could not build the app capture helper. See the terminal for details."
                return
        self.ready = True

    def refresh(self) -> None:
        """Update the list of apps that have audio open. Blocking."""
        if not self.ready:
            return
        try:
            result = subprocess.run([str(HELPER_BINARY), "list"], capture_output=True, timeout=10)
            self.apps = json.loads(result.stdout)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            log.warning("Could not list apps for capture")

    def open(self, app_id: str) -> subprocess.Popen:
        return subprocess.Popen(
            [str(HELPER_BINARY), "capture", app_id],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )


class Channel:
    """One mixer channel: a source, its fader, and a small jitter buffer."""

    def __init__(self, mixer: Mixer, channel_id: str, source: str | None, name: str | None, volume: float) -> None:
        self.id = channel_id
        self.source = source
        self.name = name  # the source's display name, for when it is not available
        self.error: str | None = None
        self.volume = volume
        self.muted = False
        self.level = 0.0  # recent peak, 0..1, after the fader
        self._mixer = mixer
        self._stream: sd.InputStream | None = None
        self._helper: subprocess.Popen | None = None
        self._buffer = bytearray()
        self._priming = True
        self._fade = 1.0  # 0 when fully muted, 1 when fully unmuted
        self._last_loud = 0.0
        self._last_data = 0.0

    @property
    def stalled(self) -> bool:
        """True if a device is selected but has stopped delivering audio.
        (An app source legitimately goes quiet while the app is not running.)"""
        return self._stream is not None and time.monotonic() - self._last_data > 1.5

    @property
    def receiving(self) -> bool:
        return time.monotonic() - self._last_data < 0.5

    def select(self, source: str | None, name: str | None) -> None:
        self.stop()
        self.source = source or None
        self.name = name
        self.start()

    def start(self) -> None:
        self.stop()
        self.error = None
        if not self.source:
            return
        self._last_data = time.monotonic()
        if self.source.startswith(APP_PREFIX):
            self._start_app(self.source[len(APP_PREFIX) :])
        else:
            self._start_device(self.source[len(DEVICE_PREFIX) :])

    def _start_device(self, name: str) -> None:
        device = next((d for d in list_devices() if d["name"] == name), None)
        if device is None:
            self.error = f'"{name}" is not connected.'
            return
        extra = None
        if "WASAPI" in sd.query_hostapis(host_api())["name"]:
            # Let Windows resample devices that are not running at 48 kHz.
            extra = sd.WasapiSettings(auto_convert=True)
        try:
            stream = sd.InputStream(
                device=device["index"],
                samplerate=SAMPLE_RATE,
                channels=min(CHANNELS, device["channels"]),
                dtype="int16",
                blocksize=FRAME_SAMPLES,
                callback=lambda indata, _frames, _time, _status: self._ingest(indata),
                extra_settings=extra,
            )
            stream.start()
        except sd.PortAudioError as exc:
            self.error = f"Could not open the device: {exc}"
            return
        self._stream = stream

    def _start_app(self, app_id: str) -> None:
        app_audio = self._mixer.app_audio
        if not app_audio.ready:
            self.error = app_audio.note or "App capture is still being set up. Try again in a moment."
            return
        try:
            helper = app_audio.open(app_id)
        except OSError as exc:
            self.error = f"Could not start app capture: {exc}"
            return
        self._helper = helper
        threading.Thread(target=self._read_helper, args=(helper,), daemon=True).start()

    def _read_helper(self, helper: subprocess.Popen) -> None:
        # The helper writes the same PCM format Discord wants; read it a frame at a time.
        while True:
            data = helper.stdout.read(FRAME_BYTES)
            if self._helper is not helper:
                return  # the source was changed
            if len(data) < FRAME_BYTES:
                self.error = "App capture stopped unexpectedly. Pick the source again to restart it."
                return
            self._ingest(np.frombuffer(data, dtype=np.int16).reshape(-1, CHANNELS))

    def stop(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except sd.PortAudioError:
                pass
        helper, self._helper = self._helper, None
        if helper is not None:
            helper.terminate()
        with self._mixer.lock:
            self._last_loud = 0.0
            self.reset_buffer()
        self.level = 0.0

    def set_muted(self, muted: bool) -> None:
        with self._mixer.lock:
            self.muted = muted
            if not self._mixer.open:
                self.settle_fade()  # nothing is playing, so there is nothing to fade

    def settle_fade(self) -> None:
        # Caller holds the mixer lock.
        if self.muted:
            self._fade = 0.0

    def step_fade(self) -> tuple[float, float]:
        """Advance the fade by one frame. Caller holds the mixer lock."""
        start = self._fade
        self._fade = fade_step(start, self.muted)
        return start, self._fade

    def reset_buffer(self) -> None:
        # Caller holds the mixer lock.
        self._buffer.clear()
        self._priming = True

    def audible(self, now: float) -> bool:
        # A muted channel still counts until it has finished fading out.
        return (not self.muted or self._fade > 0) and now - self._last_loud < GATE_HOLD

    def _ingest(self, samples: np.ndarray) -> None:
        # Runs on PortAudio's audio thread or the helper's reader thread.
        if samples.shape[1] == 1:
            samples = np.repeat(samples, CHANNELS, axis=1)
        peak = (int(np.abs(samples.astype(np.int32)).max()) if len(samples) else 0) * self.volume
        self.level = max(min(peak / 32768, 1.0), self.level * 0.8)

        now = time.monotonic()
        self._last_data = now
        mixer = self._mixer
        with mixer.lock:
            if peak > GATE_THRESHOLD:
                self._last_loud = now
            mixer.update_gate(now)
            # While nothing is being sent there is no reader, so do not queue
            # audio that would only be stale by the time the gate opens.
            if not mixer.open:
                return
            self._buffer += samples.tobytes()
            if len(self._buffer) > MAX_BYTES:
                del self._buffer[: len(self._buffer) - TRIM_BYTES]

    def pull(self) -> bytes | None:
        """The next 20 ms of this channel, if it has any. Caller holds the mixer lock."""
        if self._priming:
            if len(self._buffer) < PRIME_BYTES:
                return None
            self._priming = False
        if len(self._buffer) < FRAME_BYTES:
            self._priming = True
            return None
        frame = bytes(self._buffer[:FRAME_BYTES])
        del self._buffer[:FRAME_BYTES]
        return frame


class Mixer:
    """Sums the channels into the frames that the Discord player sends."""

    def __init__(self, on_gate, app_audio: AppAudio) -> None:
        self.app_audio = app_audio
        self.channels: list[Channel] = []  # replaced, never mutated, so other threads can iterate it
        self.volume = 1.0  # master
        self.muted = False
        self.open = False  # whether the gate is letting audio through
        self.lock = threading.Lock()
        self._on_gate = on_gate
        self._next_id = 1
        self._fade = 1.0  # master mute fade: 0 fully muted, 1 fully unmuted

    def set_muted(self, muted: bool) -> None:
        with self.lock:
            self.muted = muted
            if not self.open and muted:
                self._fade = 0.0  # nothing is playing, so there is nothing to fade

    def add(self, source: str | None = None, name: str | None = None, volume: float = 1.0) -> Channel:
        if len(self.channels) >= MAX_CHANNELS:
            raise UserError(f"The mixer is limited to {MAX_CHANNELS} channels.")
        channel = Channel(self, str(self._next_id), source, name, volume)
        self._next_id += 1
        self.channels = [*self.channels, channel]
        return channel

    def remove(self, channel: Channel) -> None:
        if len(self.channels) <= 1:
            raise UserError("The mixer needs at least one channel.")
        channel.stop()
        self.channels = [c for c in self.channels if c is not channel]

    def get(self, channel_id: str) -> Channel:
        channel = next((c for c in self.channels if c.id == channel_id), None)
        if channel is None:
            raise UserError("That mixer channel no longer exists.")
        return channel

    def refresh_devices(self) -> None:
        """Rescan for plugged or unplugged devices. PortAudio only sees them
        after a restart, which also closes open streams, so reopen them."""
        devices = [c for c in self.channels if c.source and c.source.startswith(DEVICE_PREFIX)]
        for channel in devices:
            channel.stop()
        sd._terminate()
        sd._initialize()
        for channel in devices:
            channel.start()

    def stop(self) -> None:
        for channel in self.channels:
            channel.stop()

    def update_gate(self, now: float) -> None:
        # Caller holds the lock.
        fading_out = self.muted and self._fade > 0
        is_open = (not self.muted or fading_out) and any(channel.audible(now) for channel in self.channels)
        if is_open == self.open:
            return
        self.open = is_open
        for channel in self.channels:
            channel.reset_buffer()
            channel.settle_fade()
        if self.muted:
            self._fade = 0.0
        self._on_gate()

    def read_frame(self) -> bytes:
        # Runs on discord.py's player thread, once every 20 ms while unpaused.
        with self.lock:
            self.update_gate(time.monotonic())  # closes the gate if every source went quiet
            parts = []
            for channel in self.channels:
                # Muted channels are still drained, so that unmuting plays current audio.
                frame = channel.pull()
                start, end = channel.step_fade()
                if frame and (start or end):
                    parts.append((frame, channel.volume, start, end))
            master_start = self._fade
            master_end = self._fade = fade_step(master_start, self.muted)
            master_volume = self.volume
        if not parts or not (master_start or master_end):
            return SILENCE
        mix = np.zeros(FRAME_SAMPLES * CHANNELS, dtype=np.float32)
        for frame, volume, start, end in parts:
            mix += np.frombuffer(frame, dtype=np.int16).astype(np.float32) * (volume * fade_gain(start, end))
        mix *= master_volume * fade_gain(master_start, master_end)
        return np.clip(mix, -32768, 32767).astype(np.int16).tobytes()


class MixerSource(discord.AudioSource):
    def __init__(self, mixer: Mixer) -> None:
        self.mixer = mixer

    def read(self) -> bytes:
        return self.mixer.read_frame()


class Relay:
    def __init__(self, config: dict) -> None:
        self.config = config
        self.loop = asyncio.get_running_loop()
        self.app_audio = AppAudio()
        self.mixer = Mixer(self._gate_changed, self.app_audio)
        self.mixer.volume = clamp_volume(config.get("volume", 1.0))
        saved = config.get("channels")
        if not saved and config.get("source"):  # from before the mixer existed
            saved = [{"source": config["source"], "name": config.get("source_name")}]
        for item in saved or [{}]:
            self.mixer.add(item.get("source"), item.get("name"), clamp_volume(item.get("volume", 1.0)))
        self.client: discord.Client | None = None
        self.bot_error: str | None = None
        self.opus_error = load_opus()
        self._bot_task: asyncio.Task | None = None
        self._voice_lock = asyncio.Lock()
        self._app_task: asyncio.Task | None = None
        self._last_viewed = 0.0  # when the control page last asked for state

    # --- Audio sources ----------------------------------------------------

    async def start_audio(self) -> None:
        """Restore the saved channels. App sources wait for the helper to build."""
        if self.app_audio.supported:
            self._app_task = asyncio.create_task(self._watch_apps())
        for channel in self.mixer.channels:
            if channel.source and channel.source.startswith(DEVICE_PREFIX):
                channel.start()

    async def _watch_apps(self) -> None:
        await asyncio.to_thread(self.app_audio.build)
        await asyncio.to_thread(self.app_audio.refresh)
        for channel in self.mixer.channels:
            if channel.source and channel.source.startswith(APP_PREFIX):
                channel.start()
        while self.app_audio.ready:
            await asyncio.sleep(3)
            if time.monotonic() - self._last_viewed < 10:  # only while the page is open
                await asyncio.to_thread(self.app_audio.refresh)

    def sources(self) -> list[dict]:
        sources = []
        if self.app_audio.ready:
            sources.append({"id": APP_PREFIX + SYSTEM_APP, "name": "All apps except Discord", "kind": "app"})
            for app in self.app_audio.apps:
                sources.append(
                    {"id": APP_PREFIX + app["id"], "name": app["name"], "kind": "app", "playing": app["playing"]}
                )
        for device in list_devices():
            sources.append(
                {
                    "id": DEVICE_PREFIX + device["name"],
                    "name": device["name"],
                    "kind": "device",
                    "default": device["default"],
                }
            )
        known = {source["id"] for source in sources}
        for channel in self.mixer.channels:
            if channel.source and channel.source not in known:
                # A saved app that is not running, or an unplugged device.
                known.add(channel.source)
                kind = "app" if channel.source.startswith(APP_PREFIX) else "device"
                name = channel.name or channel.source.split(":", 1)[1]
                sources.append({"id": channel.source, "name": name, "kind": kind, "missing": True})
        return sources

    def select_source(self, channel: Channel, source: str | None) -> None:
        name = next((s["name"] for s in self.sources() if s["id"] == source), None)
        channel.select(source, name)

    def save_audio(self) -> None:
        self.config["volume"] = self.mixer.volume
        self.config["channels"] = [
            {"source": c.source, "name": c.name, "volume": c.volume} for c in self.mixer.channels
        ]
        self.config.pop("source", None)
        self.config.pop("source_name", None)
        save_config(self.config)

    # --- Discord bot ------------------------------------------------------

    @property
    def token(self) -> str | None:
        return os.environ.get("DISCORD_TOKEN") or self.config.get("token") or BOT_TOKEN

    async def start_bot(self, token: str) -> None:
        await self.stop_bot()
        self.bot_error = None
        intents = discord.Intents.none()
        intents.guilds = True
        intents.voice_states = True
        self.client = discord.Client(intents=intents)
        self._bot_task = asyncio.create_task(self._run_bot(self.client, token))

    async def _run_bot(self, client: discord.Client, token: str) -> None:
        try:
            await client.start(token)
        except discord.LoginFailure:
            self.bot_error = "Discord rejected that token. Copy a fresh one from the Developer Portal."
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # shown on the control page
            log.exception("Bot stopped")
            self.bot_error = f"{type(exc).__name__}: {exc}"
        finally:
            if not client.is_closed():
                await client.close()

    async def stop_bot(self) -> None:
        task, self._bot_task = self._bot_task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.client = None

    def _ready_client(self) -> discord.Client:
        if self.client is None or not self.client.is_ready():
            raise UserError("The bot is not connected to Discord yet.")
        return self.client

    # --- Voice ------------------------------------------------------------

    def _voice_client(self) -> discord.VoiceClient | None:
        if self.client is None:
            return None
        return next(iter(self.client.voice_clients), None)

    def _gate_changed(self) -> None:
        # Called from audio threads; hop to the event loop.
        self.loop.call_soon_threadsafe(self._apply_gate)

    def _apply_gate(self) -> None:
        """Pause the player while there is nothing to send, so the bot's
        speaking ring turns off and it stops using upload bandwidth."""
        vc = self._voice_client()
        if vc is None or not vc.is_connected():
            return
        if self.mixer.open and vc.is_paused():
            vc.resume()
        elif not self.mixer.open and vc.is_playing():
            vc.pause()

    async def join(self, channel_id: str) -> None:
        client = self._ready_client()
        if self.opus_error:
            raise UserError(self.opus_error)
        try:
            channel = client.get_channel(int(channel_id))
        except (TypeError, ValueError):
            channel = None
        if not isinstance(channel, discord.VoiceChannel):
            raise UserError("That voice channel no longer exists.")
        perms = channel.permissions_for(channel.guild.me)
        if not (perms.view_channel and perms.connect and perms.speak):
            raise UserError(f"The bot needs View Channel, Connect and Speak in #{channel.name}.")

        async with self._voice_lock:
            try:
                for other in list(client.voice_clients):
                    if other.guild != channel.guild:
                        await other.disconnect(force=True)
                vc = channel.guild.voice_client
                if vc is not None and vc.is_connected():
                    await vc.move_to(channel)
                else:
                    if vc is not None:
                        await vc.disconnect(force=True)
                    vc = await channel.connect(self_deaf=True, timeout=20)
                if not vc.is_playing() and not vc.is_paused():
                    vc.play(MixerSource(self.mixer), after=self._player_finished, **OPUS_SETTINGS)
            except asyncio.TimeoutError:
                raise UserError("Timed out connecting to the voice channel.") from None
            except (discord.ClientException, discord.DiscordException) as exc:
                raise UserError(f"Could not join: {exc}") from None
            self._apply_gate()

    def _player_finished(self, error: Exception | None) -> None:
        if error is not None:
            log.error("Audio player stopped: %s", error)

    async def leave(self) -> None:
        if self.client is None:
            return
        async with self._voice_lock:
            for vc in list(self.client.voice_clients):
                await vc.disconnect(force=True)

    # --- State for the control page ---------------------------------------

    def state(self) -> dict:
        self._last_viewed = time.monotonic()
        client = self.client
        ready = client is not None and client.is_ready()
        if ready:
            status = "ready"
        elif self.bot_error:
            status = "error"
        elif client is not None:
            status = "connecting"
        else:
            status = "needs-token"

        bot = {"status": status, "error": self.bot_error, "name": None, "invite_url": None}
        guilds = []
        voice = None
        if ready:
            bot["name"] = str(client.user)
            bot["invite_url"] = discord.utils.oauth_url(
                client.application_id,
                permissions=discord.Permissions(view_channel=True, connect=True, speak=True),
                scopes=("bot",),
            )
            for guild in sorted(client.guilds, key=lambda g: g.name.lower()):
                channels = []
                for channel in sorted(guild.voice_channels, key=lambda c: c.position):
                    perms = channel.permissions_for(guild.me)
                    channels.append(
                        {
                            "id": str(channel.id),
                            "name": channel.name,
                            "members": [m.display_name for m in channel.members if m != guild.me],
                            "joinable": perms.view_channel and perms.connect and perms.speak,
                        }
                    )
                guilds.append({"id": str(guild.id), "name": guild.name, "channels": channels})
            vc = self._voice_client()
            if vc is not None and vc.is_connected() and vc.channel is not None:
                voice = {
                    "guild_id": str(vc.guild.id),
                    "guild": vc.guild.name,
                    "channel_id": str(vc.channel.id),
                    "channel": vc.channel.name,
                }

        mixer = self.mixer
        channels = []
        for channel in mixer.channels:
            error = channel.error
            if error is None and channel.stalled:
                error = "No audio is arriving from this device. Is it still connected?"
            channels.append(
                {
                    "id": channel.id,
                    "source": channel.source,
                    "volume": channel.volume,
                    "muted": channel.muted,
                    "error": error,
                }
            )
        audio = {
            "channels": channels,
            "sources": self.sources(),
            "volume": mixer.volume,
            "muted": mixer.muted,
            "error": self.opus_error,
            "note": self.app_audio.note,
        }
        return {"bot": bot, "guilds": guilds, "voice": voice, "audio": audio}

    def level(self) -> dict:
        vc = self._voice_client()
        return {
            "levels": {c.id: c.level if c.receiving else 0.0 for c in self.mixer.channels},
            "transmitting": bool(vc and vc.is_connected() and vc.is_playing() and self.mixer.open),
        }

    async def shutdown(self) -> None:
        if self._app_task is not None:
            self._app_task.cancel()
        self.mixer.stop()
        try:
            await self.leave()
        except Exception:
            pass
        await self.stop_bot()


# --- Control page ----------------------------------------------------------


def is_ip(text: str | None) -> bool:
    try:
        ipaddress.ip_address(text or "")
        return True
    except ValueError:
        return False


def lan_address() -> str | None:
    """This computer's address on the local network, if it has one."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("10.255.255.255", 1))  # picks the outgoing interface; sends nothing
            return probe.getsockname()[0]
        except OSError:
            return None


def build_app(relay: Relay, port: int, lan: bool) -> web.Application:
    hostname = socket.gethostname().lower()
    short_name = hostname.split(".")[0]
    names = {"localhost"}
    if lan:
        names |= {hostname, short_name, f"{short_name}.local"}

    def allowed(request: web.Request) -> bool:
        # Only this page, opened by its real address, may drive the bot.
        # Requiring the Host to be an IP address or this computer's own name
        # stops DNS rebinding, and the Origin check stops other websites.
        host = (request.url.host or "").lower()
        if request.url.port != port:
            return False
        if host not in names and not (is_ip(host) and (lan or host == "127.0.0.1")):
            return False
        origin = request.headers.get("Origin")
        if origin is not None and origin.lower() != f"http://{request.host}".lower():
            return False
        if lan:
            # Only devices on the local network, never the wider internet.
            remote = ipaddress.ip_address(request.remote)
            return remote.is_private or remote.is_loopback or remote.is_link_local
        return True

    @web.middleware
    async def guard(request: web.Request, handler):
        if not allowed(request):
            raise web.HTTPForbidden()
        try:
            return await handler(request)
        except UserError as exc:
            return web.json_response({"error": str(exc)}, status=400)

    async def body(request: web.Request) -> dict:
        try:
            data = await request.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            raise UserError("Expected a JSON object.")
        return data

    def state() -> web.Response:
        return web.json_response(relay.state())

    async def index(_request):
        # Sent as an ordinary response: aiohttp's FileResponse (sendfile) drops
        # the HTTP headers on macOS when the request arrives over the network.
        page = INDEX_PATH.read_text(encoding="utf-8")
        return web.Response(text=page, content_type="text/html", headers={"Cache-Control": "no-store"})

    async def get_state(_request):
        return state()

    async def get_level(_request):
        return web.json_response(relay.level())

    async def set_token(request):
        if not ipaddress.ip_address(request.remote).is_loopback:
            raise UserError("The bot token can only be changed on the computer running the relay.")
        token = str((await body(request)).get("token", "")).strip()
        if not token:
            raise UserError("Paste the bot token first.")
        relay.config["token"] = token
        save_config(relay.config)
        await relay.start_bot(token)
        return state()

    async def add_channel(_request):
        relay.mixer.add()
        relay.save_audio()
        return state()

    async def update_channel(request):
        channel = relay.mixer.get(request.match_info["id"])
        data = await body(request)
        if "source" in data:
            source = data["source"] or None
            if source is not None and not str(source).startswith((DEVICE_PREFIX, APP_PREFIX)):
                raise UserError("Unknown audio source.")
            relay.select_source(channel, source)
        if "volume" in data:
            channel.volume = clamp_volume(data["volume"])
        if "muted" in data:
            channel.set_muted(bool(data["muted"]))
        relay.save_audio()
        return state()

    async def remove_channel(request):
        relay.mixer.remove(relay.mixer.get(request.match_info["id"]))
        relay.save_audio()
        return state()

    async def refresh_sources(_request):
        relay.mixer.refresh_devices()
        await asyncio.to_thread(relay.app_audio.refresh)
        return state()

    async def set_master(request):
        data = await body(request)
        if "volume" in data:
            relay.mixer.volume = clamp_volume(data["volume"])
            relay.save_audio()
        if "muted" in data:
            relay.mixer.set_muted(bool(data["muted"]))
        return state()

    async def join(request):
        await relay.join((await body(request)).get("channel_id"))
        return state()

    async def leave(_request):
        await relay.leave()
        return state()

    app = web.Application(middlewares=[guard])
    app.add_routes(
        [
            web.get("/", index),
            web.get("/api/state", get_state),
            web.get("/api/level", get_level),
            web.post("/api/token", set_token),
            web.post("/api/channels", add_channel),
            web.post("/api/channels/{id}", update_channel),
            web.post("/api/channels/{id}/remove", remove_channel),
            web.post("/api/sources/refresh", refresh_sources),
            web.post("/api/master", set_master),
            web.post("/api/join", join),
            web.post("/api/leave", leave),
        ]
    )
    return app


async def main(args: argparse.Namespace) -> None:
    relay = Relay(load_config())
    runner = web.AppRunner(build_app(relay, args.port, args.lan), access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "0.0.0.0" if args.lan else "127.0.0.1", args.port).start()
    except OSError as exc:
        await runner.cleanup()
        sys.exit(f"Could not listen on port {args.port} ({exc}). Is the relay already running? Try --port.")

    url = f"http://127.0.0.1:{args.port}"
    print(f"Control page: {url}  (Ctrl+C to quit)")
    if args.lan:
        address = lan_address()
        if address:
            print(f"On other devices on this network: http://{address}:{args.port}")
        else:
            print("--lan is on, but this computer does not seem to be on a network.")
    if relay.token:
        await relay.start_bot(relay.token)
    await relay.start_audio()
    if not args.no_browser:
        webbrowser.open(url)
    try:
        await asyncio.Event().wait()
    finally:
        await relay.shutdown()
        await runner.cleanup()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8765, help="port for the control page (default 8765)")
    parser.add_argument("--no-browser", action="store_true", help="do not open the control page automatically")
    parser.add_argument(
        "--lan",
        action="store_true",
        help="let other devices on the local network (such as a phone) open the control page",
    )
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    try:
        asyncio.run(main(parser.parse_args()))
    except KeyboardInterrupt:
        pass
