#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = [
#     "numpy>=1.26",
#     "pillow>=10",
# ]
# ///
"""Work out the grid of a battle map image.

If the image has a square grid drawn on it, report how many squares it is
across and down and how many pixels each square is. If it has no grid, report
how many squares it would be at the standard 70 pixels per square.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
from PIL import Image, ImageDraw

STANDARD_SQUARE = 70
COMMON_SQUARES = (50, 60, 64, 70, 72, 100, 128, 140, 150, 200, 256, 300)

MIN_SQUARE = 10  # the smallest square, in pixels, that is looked for
MIN_SQUARES = 3  # a grid must repeat at least this many times across the image
CANDIDATES = 12  # how many promising square sizes are examined closely
MAX_DIVISOR = 16  # a candidate may turn out to be this many squares wide

# A position counts as holding a line when its edge strength is a local peak
# this many deviations above its surroundings, judged over NEIGHBOURHOOD
# pixels either side.
LINE_THRESHOLD = 3.0
NEIGHBOURHOOD = 40

# How much evidence there must be, on both axes, that lines sit at regular
# intervals rather than landing there by chance. Calibrated on generated maps
# with and without grids.
SCORE_FOUND = 10.0
SCORE_CONFIDENT = 16.0

Image.MAX_IMAGE_PIXELS = None  # battle maps are often larger than Pillow's safety limit


@dataclass
class Grid:
    square_x: float  # pixels per square, measured across
    square_y: float  # pixels per square, measured down
    offset_x: float  # where the middle of the first vertical line is, in pixels from the left edge
    offset_y: float
    score: float  # the weaker axis's score; see SCORE_FOUND


def edge_profile(luminance: np.ndarray) -> np.ndarray:
    """How strongly each column boundary looks like part of a vertical line.

    A grid line runs the full height of the map, so the brightness step across
    it has the same sign all the way down and survives averaging, while
    artwork and texture mostly cancel out. The image is averaged in bands
    rather than all at once so that a grid drawn dark on light floors and
    light on dark floors still adds up.
    """
    height = luminance.shape[0]
    step = np.diff(luminance.astype(np.int16), axis=1).astype(np.float32)
    bands = min(max(height // 64, 4), 32)
    starts = np.linspace(0, height, bands, endpoint=False).astype(int)
    sizes = np.diff(np.append(starts, height))[:, None]
    banded = np.add.reduceat(step, starts, axis=0) / sizes
    profile = np.abs(banded).mean(axis=0).astype(np.float64)

    # JPEG compresses in 8 pixel blocks, which leaves faint lines every 8
    # pixels. Remove anything that repeats exactly every 8 so it is not
    # mistaken for a grid. (A real grid whose size is a multiple of 8 loses
    # only a little of its strength to this.)
    mean = profile.mean()
    for residue in range(8):
        profile[residue::8] -= profile[residue::8].mean() - mean
    # One huge edge, such as a picture frame, must not outweigh a whole grid.
    return np.minimum(profile, np.quantile(profile, 0.99))


def autocorrelation(profile: np.ndarray) -> np.ndarray:
    """How similar the profile is to itself shifted by each number of pixels."""
    n = len(profile)
    centred = profile - profile.mean()
    spectrum = np.fft.rfft(centred, 2 * n)
    result = np.fft.irfft(np.abs(spectrum) ** 2)[:n]
    result *= n / (n - np.arange(n))  # shifts with less overlap are not penalised
    return result / result[0] if result[0] > 0 else result


def line_positions(profile: np.ndarray) -> np.ndarray:
    """The positions that hold a line.

    Whether a line is present matters more than how strong it is: a grid drawn
    only on the floors of a dungeon has strong lines where there is a lot of
    floor and weak ones where there is little, but they are all still there.
    So a line is anything that peaks clearly above its own surroundings.
    """
    windows = sliding_window_view(np.pad(profile, NEIGHBOURHOOD, mode="reflect"), 2 * NEIGHBOURHOOD + 1)
    local = np.median(windows, axis=1)
    local_spread = np.median(np.abs(windows - local[:, None]), axis=1)
    # Empty stretches, such as the blank space around a dungeon, are perfectly
    # quiet, so do not let their tiny variations count as lines.
    overall = np.median(profile)
    quietest = max(0.5 * np.median(np.abs(profile - overall)), 0.02 * (profile.max() - overall))
    stands_out = profile > local + LINE_THRESHOLD * 1.4826 * np.maximum(local_spread, quietest)

    # Keep only the strongest position of each line.
    padded = np.pad(profile, 2, constant_values=-np.inf)
    is_peak = profile >= sliding_window_view(padded, 5).max(axis=1)
    return np.flatnonzero(stands_out & is_peak)


def comb_scores(positions: np.ndarray, n: int, sizes: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Score each candidate square size, and find the grid's offset for it.

    For a given size and offset, a grid predicts a line every `size` pixels.
    The score is how much better "there is a grid here" explains the lines
    found at those places than "lines are scattered at random", as a log
    likelihood ratio. Every expected line that is present adds to it and every
    one that is missing takes away, so the true size beats both its multiples
    (which only use some of the lines) and its fractions (which expect lines
    where there are none).
    """
    # A line a pixel to either side of where it is expected still counts.
    near = np.unique(np.clip(positions[:, None] + np.array([-1, 0, 1]), 0, n - 1))
    rate = float(np.clip(len(near) / n, 0.02, 0.5))  # the chance of finding a line anywhere

    scores = np.zeros(len(sizes))
    offsets = np.zeros(len(sizes))
    if len(near) == 0:
        return scores, offsets
    batch = max(1, 2_000_000 // len(near))
    for start in range(0, len(sizes), batch):
        chunk = sizes[start : start + batch]
        rows = np.arange(len(chunk))
        # Split every square into slots about a pixel wide. A slot of a
        # particular square holds a line or it does not.
        slots = np.floor(chunk).astype(np.int64)
        width = int(slots.max())
        squares = near[None, :] / chunk[:, None]
        square = np.floor(squares).astype(np.int64)
        slot = np.minimum(((squares - square) * slots[:, None]).astype(np.int64), slots[:, None] - 1)
        # Count each slot of each square once, however many pixels of line fall in it.
        cell = np.sort(square * width + slot, axis=1)
        first = np.ones(cell.shape, dtype=bool)
        first[:, 1:] = cell[:, 1:] != cell[:, :-1]
        flat = (cell % width + rows[:, None] * width)[first]
        found = np.bincount(flat, minlength=len(chunk) * width).reshape(len(chunk), width)

        # How many squares across the image have each slot.
        slot_start = np.arange(width)[None, :] / slots[:, None] * chunk[:, None]
        expected = np.floor((n - 1 - slot_start) / chunk[:, None]).astype(np.int64) + 1
        expected[np.arange(width)[None, :] >= slots[:, None]] = 0

        share = np.clip(found / np.maximum(expected, 1), rate, 1 - 1e-9)
        evidence = found * np.log(share / rate) + np.maximum(expected - found, 0) * np.log((1 - share) / (1 - rate))
        evidence[expected < MIN_SQUARES] = 0
        best = np.argmax(evidence, axis=1)
        scores[start : start + batch] = evidence[rows, best]
        offsets[start : start + batch] = (best + 0.5) / slots * chunk
    return scores, offsets


def best_size(profile: np.ndarray, positions: np.ndarray, sizes: np.ndarray) -> tuple[float, float, float]:
    """The best-scoring size among `sizes`, as (score, size, offset), with the
    size and offset then fitted exactly to the lines that were found. The
    offset is where the middle of the first line is, in pixels from the edge."""
    n = len(profile)
    scores, offsets = comb_scores(positions, n, sizes)
    best = int(np.argmax(scores))
    size, offset = float(sizes[best]), float(offsets[best])
    if len(positions) == 0:
        return float(scores[best]), size, offset
    # Match each expected line to the nearest found one, then fit a straight
    # line through them: position = offset + size * number.
    number = np.arange(np.ceil(-offset / size), np.floor((n - 1 - offset) / size) + 1)
    expected = offset + size * number
    nearest = positions[np.clip(np.searchsorted(positions, expected), 1, len(positions) - 1) - 1]
    after = positions[np.clip(np.searchsorted(positions, expected), 0, len(positions) - 1)]
    nearest = np.where(np.abs(after - expected) < np.abs(nearest - expected), after, nearest)
    matched = np.abs(nearest - expected) <= max(1.5, 0.03 * size)
    if matched.sum() >= MIN_SQUARES:
        size, offset = (float(value) for value in np.polyfit(number[matched], nearest[matched], 1))
        # So far the offset follows one edge of each line. A drawn line has an
        # edge on each side, so move to the middle of the two by balancing the
        # edge strength around the fitted positions.
        reach = max(3, round(0.08 * size))
        around = np.arange(-reach, reach + 1)
        centres = np.rint(offset + size * number[matched]).astype(np.int64)
        inside = (centres - reach >= 0) & (centres + reach < n)
        if inside.any():
            strength = profile[centres[inside, None] + around].mean(axis=0)
            strength = np.maximum(strength - np.median(strength), 0)
            if strength.sum() > 0:
                offset += float((around * strength).sum() / strength.sum())
    # Profile position i is the boundary between pixels i and i + 1.
    return float(scores[best]), size, (offset + 1.0) % size


def find_grid(image: Image.Image) -> Grid | None:
    """The best square grid in the image, or None if it is too small to tell."""
    luminance = np.asarray(image.convert("L"))
    across = edge_profile(luminance)  # vertical lines, indexed by x
    down = edge_profile(luminance.T)  # horizontal lines, indexed by y
    shortest = min(len(across), len(down))
    largest = shortest // MIN_SQUARES
    if largest <= MIN_SQUARE + 2:
        return None

    # Candidate sizes: shifts at which both profiles line up with themselves.
    similarity = autocorrelation(across)[: largest + 2] + autocorrelation(down)[: largest + 2]
    lags = np.arange(MIN_SQUARE, largest + 1)
    peaks = lags[(similarity[lags] > similarity[lags - 1]) & (similarity[lags] >= similarity[lags + 1])]
    candidates = peaks[np.argsort(similarity[peaks])[::-1][:CANDIDATES]]

    lines_across, lines_down = line_positions(across), line_positions(down)
    longest = max(len(across), len(down))
    best: Grid | None = None
    for candidate in candidates:
        # A candidate may be several squares wide, so try it as 1, 2, 3...
        for divisor in range(1, MAX_DIVISOR + 1):
            guess = candidate / divisor
            if guess < MIN_SQUARE:
                break
            # The true size can be fractional (a resized map), and being off
            # by a fraction of a pixel adds up across the image, so search finely.
            margin = 0.75 / divisor
            sizes = np.arange(guess - margin, guess + margin, guess / (2 * longest))
            x_score, x_size, x_offset = best_size(across, lines_across, sizes)
            y_score, y_size, y_offset = best_size(down, lines_down, sizes)
            # A grid has lines both ways, so it is only as good as its weaker axis.
            score = min(x_score, y_score)
            if best is None or score > best.score:
                best = Grid(x_size, y_size, x_offset, y_offset, score)
    if best is not None and abs(best.square_x - best.square_y) <= 0.03 * max(best.square_x, best.square_y):
        # The two directions agree to within measurement error, so the squares
        # are square. Trust the longer side of the image, which has more lines
        # to measure from.
        best.square_x = best.square_y = best.square_x if len(across) >= len(down) else best.square_y
    return best


# --- Reporting ---------------------------------------------------------------


def tidy(value: float, tolerance: float = 0.05) -> str:
    """A number as text, shown whole when it is within `tolerance` of whole."""
    nearest = round(value)
    return str(nearest) if abs(value - nearest) <= tolerance else f"{value:.2f}"


def describe_offset(offset: float, square: float) -> float:
    """The grid's offset from the image edge, or 0 if it lines up with it."""
    offset %= square
    return 0.0 if min(offset, square - offset) <= max(1.5, square * 0.03) else offset


def report(path: Path, image: Image.Image, grid: Grid | None, assumed: int) -> list[str]:
    width, height = image.size
    lines = [f"{path.name}  ({width} x {height} px)"]
    if grid is not None and grid.score >= SCORE_FOUND:
        square_x, square_y = grid.square_x, grid.square_y
        if square_x == square_y:
            size = f"{tidy(square_x, 0.15)} px per square"
        else:
            size = f"{tidy(square_x, 0.15)} x {tidy(square_y, 0.15)} px per square (not square)"
        offset_x = describe_offset(grid.offset_x, square_x)
        offset_y = describe_offset(grid.offset_y, square_y)
        across, down = width / square_x, height / square_y
        whole = abs(across - round(across)) <= 0.05 and abs(down - round(down)) <= 0.05
        if whole and not (offset_x or offset_y) and square_x == square_y:
            # The grid fills the image exactly, so the image size gives the
            # square size more precisely than measuring the lines does.
            size = f"{tidy(width / round(across), 0.005)} px per square"
        confidence = "" if grid.score >= SCORE_CONFIDENT else "  (faint: check it with --preview)"
        lines.append(f"  Grid found: {tidy(across)} x {tidy(down)} squares, {size}{confidence}")
        if offset_x or offset_y:
            lines.append(
                f"  The grid is shifted {offset_x:.0f} px right and {offset_y:.0f} px down from the "
                "top-left corner, so the edges cut through squares."
            )
        return lines

    lines.append(
        f"  No grid found. At {assumed} px per square: {tidy(width / assumed, 0.005)} x "
        f"{tidy(height / assumed, 0.005)} squares"
    )
    if width % assumed or height % assumed:
        fits = [s for s in COMMON_SQUARES if width % s == 0 and height % s == 0]
        if fits:
            options = ", ".join(f"{s} px ({width // s} x {height // s})" for s in fits)
            lines.append(f"  That is not a whole number of squares. Sizes that fit exactly: {options}")
        else:
            lines.append("  That is not a whole number of squares, and no other common square size fits exactly.")
    return lines


def save_preview(path: Path, image: Image.Image, grid: Grid | None, assumed: int) -> Path:
    """Save a copy of the map with the detected (or assumed) grid drawn on it."""
    found = grid is not None and grid.score >= SCORE_FOUND
    square_x, square_y = (grid.square_x, grid.square_y) if found else (assumed, assumed)
    offset_x, offset_y = (grid.offset_x % square_x, grid.offset_y % square_y) if found else (0, 0)
    preview = image.convert("RGB")
    draw = ImageDraw.Draw(preview)
    thickness = max(1, round(min(square_x, square_y) / 35))
    # Offsets are measured to the middle of a line, and pixel 0 spans 0 to 1.
    for x in np.arange(offset_x, image.width, square_x) - 0.5:
        draw.line([(x, 0), (x, image.height)], fill=(255, 0, 255), width=thickness)
    for y in np.arange(offset_y, image.height, square_y) - 0.5:
        draw.line([(0, y), (image.width, y)], fill=(255, 0, 255), width=thickness)
    target = path.with_name(f"{path.stem}.grid-preview.png")
    preview.save(target)
    return target


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("maps", nargs="+", type=Path, metavar="MAP", help="a map image (PNG, JPEG, WebP, ...)")
    parser.add_argument(
        "--square",
        type=int,
        default=STANDARD_SQUARE,
        metavar="PX",
        help=f"square size to assume when no grid is found (default {STANDARD_SQUARE})",
    )
    parser.add_argument(
        "--preview",
        action="store_true",
        help="also save a copy of each map with the grid drawn on it, as NAME.grid-preview.png",
    )
    args = parser.parse_args()
    if args.square < 1:
        parser.error("--square must be at least 1")

    failed = False
    reported = False
    for path in args.maps:
        try:
            with Image.open(path) as image:
                image.load()
        except (OSError, ValueError) as exc:
            print(f"{path}: could not read this as an image ({exc})", file=sys.stderr)
            failed = True
            continue
        grid = find_grid(image)
        if reported:
            print()
        reported = True
        print("\n".join(report(path, image, grid, args.square)))
        if args.preview:
            print(f"  Preview saved to {save_preview(path, image, grid, args.square)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
