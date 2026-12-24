"""Review of produced media: contact sheets, and frame sampling from video.

`sweep`, `windows` and a busy queue all leave dozens of renders behind, and
until now the harness could only NAME them — `run --download` fetches them,
`history outputs` lists them. Judging them meant opening each file by hand.
This module composes the produced IMAGE files into one contact sheet, and
samples frames out of a produced VIDEO so a rendered film is reviewable the
same way its key images are. It is the 27 hand-rolled PIL composers and 45
hand-rolled ffmpeg shells of the archived driver scripts, once.

What it refuses to keep: heavy imaging dependencies in the core install.
Pillow ships as an optional extra (`pip install 'cli-anything-comfyui[review]'`)
and frame extraction shells out to ffmpeg/ffprobe, which must be on PATH.
Both are refused with a message that says exactly what to install, never with
an ImportError.
"""

from __future__ import annotations

import glob
import os
import shutil
import subprocess  # nosec B404 - ffmpeg/ffprobe only, argv lists, no shell (calls carry # nosec B603)
import tempfile

from cli_anything.comfyui.core import run as run_core
from cli_anything.comfyui.utils.comfyui_backend import ComfyError

#: Extensions that end up on a sheet. GIF appears twice in this estate's outputs
#: — some packs write animated previews, some write flat gif stills — so gifs
#: are images first (the sheet shows frame 1) but still ffmpeg-sampleable.
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tiff"}

#: Containers `review frames` will attempt. Anything the frontend bucket system
#: writes that ffprobe cannot open fails per-frame and is reported, not thrown.
VIDEO_EXTS = {".mp4", ".webm", ".mov", ".mkv", ".avi", ".gif"}

HOW_TO_INSTALL_PILLOW = (
    "review needs Pillow, which the harness ships as an optional extra: "
    "pip install 'cli-anything-comfyui[review]'"
)


def _load_pillow():
    try:
        from PIL import Image

        return Image
    except ImportError as exc:  # pragma: no cover - exercised via sys.modules below
        raise ComfyError(HOW_TO_INSTALL_PILLOW) from exc


def is_image(name):
    """True when a filename (or path) is one a contact sheet can carry."""
    return os.path.splitext(str(name).lower())[1] in IMAGE_EXTS


def is_video(name):
    """True when a filename (or path) is one `frames` will attempt."""
    return os.path.splitext(str(name).lower())[1] in VIDEO_EXTS


def images_in_dir(directory):
    """Every image file in a directory tree, sorted — the `--from DIR` source."""
    if not os.path.isdir(directory):
        raise ComfyError(f"not a directory: {directory}")
    hits = []
    for path in sorted(glob.glob(os.path.join(directory, "**", "*"), recursive=True)):
        if os.path.isfile(path) and is_image(path):
            hits.append(path)
    return hits


def fetch_images(client, files, dest_dir):
    """Download only the IMAGE outputs of a render, and verify each landed.

    A prompt's history entry mixes buckets — images, a video, maybe an audio
    pass-through. A contact sheet is built from the images; the rest would be
    dead weight (and megabytes) in the scratch dir, so they are filtered here
    rather than in every caller. Verification is `run_core.fetch`'s, not the
    server's word.
    """
    files = [f for f in files if is_image(f.get("filename"))]
    return run_core.fetch(client, files, dest_dir)


def make_sheet(paths, out, cols=4, thumb=256, padding=6, background=(16, 16, 16)):
    """Compose image files into one contact sheet on disk.

    A file that is missing, empty or not an image is reported in `failed` and
    skipped — losing tile 7 of 12 should not lose the sheet. If NOTHING reads,
    that is an error: a sheet of nothing is a lie.
    """
    Image = _load_pillow()
    if cols < 1:
        raise ComfyError(f"cols must be at least 1 — got {cols}")
    if thumb < 8:
        raise ComfyError(f"thumb must be at least 8 pixels — got {thumb}")
    tiles = []
    failed = []
    for p in paths:
        try:
            im = Image.open(p)
            im = im.convert("RGB")
            im.thumbnail((thumb, thumb))
            tiles.append(im)
        except (OSError, ValueError) as exc:
            failed.append({"path": str(p), "error": str(exc)})
    if not tiles:
        raise ComfyError(
            f"no readable image among {len(paths)} file(s); "
            + "; ".join(f"{f['path']}: {f['error']}" for f in failed[:5])
        )
    cols_eff = min(cols, len(tiles))
    rows = (len(tiles) + cols_eff - 1) // cols_eff
    width = cols_eff * thumb + (cols_eff + 1) * padding
    height = rows * thumb + (rows + 1) * padding
    sheet = Image.new("RGB", (width, height), background)
    for i, im in enumerate(tiles):
        r, c = divmod(i, cols_eff)
        x = padding + c * (thumb + padding) + (thumb - im.width) // 2
        y = padding + r * (thumb + padding) + (thumb - im.height) // 2
        sheet.paste(im, (x, y))
    out = os.path.abspath(os.path.expanduser(out))
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    sheet.save(out)
    return {
        "out": out,
        "tiles": len(tiles),
        "rows": rows,
        "cols": cols_eff,
        "width": width,
        "height": height,
        "bytes": os.path.getsize(out),
        "failed": failed,
    }


def frame_path(workdir, index):
    """Where extracted frame `index` lives — one naming scheme, two writers."""
    return os.path.join(workdir, f"frame-{index:04d}.png")


def sample_frames(video, count=8, workdir=None, ffmpeg="ffmpeg", ffprobe="ffprobe"):
    """Extract evenly spaced frames from a video file with ffmpeg.

    The seek-then-grab shape (`-ss` before `-i`, one frame out) because it is
    accurate enough for review and does not decode the whole container N times.
    Timestamps land in the middle of each slice, so frame 0 of a 1s clip is its
    0.0625s face, never the opening frame the player shows. A frame that fails
    to extract is reported and the rest kept — the windows rule again.
    """
    if count < 1:
        raise ComfyError(f"count must be at least 1 — got {count}")
    if not os.path.isfile(video):
        raise ComfyError(f"no such file: {video}")
    missing = [b for b in (ffmpeg, ffprobe) if shutil.which(b) is None]
    if missing:
        raise ComfyError(
            f"frame sampling shells out to ffmpeg and needs {' and '.join(missing)} "
            "on PATH (the sheet itself only needs Pillow)"
        )
    workdir = workdir or tempfile.mkdtemp(prefix="comfy-review-frames-")
    os.makedirs(workdir, exist_ok=True)
    src = os.fspath(video)
    if src.startswith("-"):  # never let a file name be read as an ffmpeg option
        src = os.path.join(".", src)
    probe = subprocess.run(  # noqa: S603  # nosec B603 - argv list, no shell; dash paths get ./
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            src,
        ],
        capture_output=True,
        text=True,
    )
    try:
        duration = float(probe.stdout.strip().splitlines()[0])
    except (ValueError, IndexError) as exc:
        raise ComfyError(
            f"could not read a duration from {video} — is it a media file? "
            f"(ffprobe: {(probe.stderr or 'no output').strip()[:120]})"
        ) from exc
    frames = []
    failed = []
    for i in range(count):
        t = duration * (i + 0.5) / count
        target = frame_path(workdir, i)
        res = subprocess.run(  # noqa: S603  # nosec B603 - argv list, no shell; dash paths get ./
            [
                ffmpeg,
                "-v",
                "error",
                "-ss",
                f"{t:.4f}",
                "-i",
                src,
                "-frames:v",
                "1",
                "-y",
                target,
            ],
            capture_output=True,
            text=True,
        )
        ok = res.returncode == 0 and os.path.isfile(target) and os.path.getsize(target) > 0
        if ok:
            frames.append(target)
        else:
            failed.append({"at_s": round(t, 4), "error": (res.stderr or "no output").strip()[:120]})
    if not frames:
        raise ComfyError(
            f"ffmpeg extracted no frames from {video}; "
            + "; ".join(f"at {f['at_s']}s: {f['error']}" for f in failed[:3])
        )
    return {
        "video": os.path.abspath(video),
        "duration_s": duration,
        "count": count,
        "frames": frames,
        "dir": workdir,
        "failed": failed,
    }
