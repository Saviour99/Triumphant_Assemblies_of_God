"""
Media compression pipeline: images (Pillow), audio + video (ffmpeg).

Two entry points use it:

* Upload hooks — after an upload has passed the existing validation (magic
  bytes, size limits) and been saved, `optimise_new_image()` shrinks the
  image synchronously, and `schedule_compression()` queues audio/video on a
  single background worker so the admin's request isn't blocked. The
  original file keeps being served until the smaller one atomically
  replaces it (temp file in the same directory + os.replace).
* `flask media compress` — walks the existing files under app/static/ and
  compresses them, keeping a backup of every replaced original under
  instance/media_originals/ (mirrored paths) plus a JSON manifest so a
  re-run skips work it already did. Safe to interrupt: every file is
  finished (or abandoned) atomically and the manifest is rewritten after
  each file.

ffmpeg comes from the imageio-ffmpeg wheel (a static binary shipped via
pip, so a server needs no apt/brew); a system ffmpeg on PATH is the
fallback. With neither, audio/video are skipped with a logged warning and
images still work. ffprobe is never needed — durations/streams are parsed
from `ffmpeg -i` output.

Every replacement is guarded: an output is only kept when it is smaller
(by `min_savings`), and audio/video outputs must also pass a duration
sanity check against the source. PDFs are never touched.
"""
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
import warnings
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import click
from flask import current_app
from flask.cli import AppGroup

log = logging.getLogger(__name__)

IMAGE_EXTS = {'.jpg', '.jpeg', '.png', '.webp', '.gif'}
AUDIO_EXTS = {'.mp3'}
VIDEO_EXTS = {'.mp4', '.m4v', '.mov'}

DEFAULTS = {
    'MEDIA_COMPRESS_ENABLED': True,
    'MEDIA_IMAGE_MAX_PX': 1920,
    'MEDIA_AVATAR_MAX_PX': 512,
    'MEDIA_JPEG_QUALITY': 82,
    'MEDIA_WEBP_QUALITY': 80,
    'MEDIA_AUDIO_BITRATE': '96k',
    'MEDIA_VIDEO_CRF': 28,
    'MEDIA_VIDEO_MAX_WIDTH': 1280,
    'MEDIA_VIDEO_PRESET': 'slow',
}

# Decompression-bomb guard: ~40 megapixels is far above any real phone
# photo yet far below what would exhaust a small server's memory. Pillow
# raises DecompressionBombError above 2x this; we promote the warning band
# (1x-2x) to an error too.
MAX_IMAGE_PIXELS = 40_000_000

# A large opaque PNG upload that looks photographic is stored as JPEG
# (new uploads only — the filename is ours to choose then).
PNG_TO_JPEG_MIN_BYTES = 300 * 1024
PHOTO_MIN_COLOURS = 4096

STDERR_KEEP = 400  # characters of ffmpeg stderr kept in logs ("shortened")


def _cfg(key):
    try:
        return current_app.config.get(key, DEFAULTS[key])
    except RuntimeError:  # no app context (plain unit use)
        return DEFAULTS[key]


def _short(text, limit=STDERR_KEEP):
    text = (text or '').strip()
    if len(text) <= limit:
        return text
    return '...(shortened)...' + text[-limit:]


@dataclass
class MediaResult:
    path: str
    kind: str
    before: int = 0
    after: int = 0
    replaced: bool = False
    reason: str = ''
    new_path: str = None  # set when the file was stored under a new name
    notes: list = field(default_factory=list)

    @property
    def saved(self):
        return max(0, self.before - self.after) if self.after else 0


def _same_dir_temp(path, suffix):
    fd, tmp = tempfile.mkstemp(prefix='.mediatmp-', suffix=suffix,
                               dir=os.path.dirname(os.path.abspath(path)))
    os.close(fd)
    return tmp


def _safe_unlink(path):
    try:
        if path and os.path.exists(path):
            os.remove(path)
    except OSError:
        log.warning('media: could not remove temp file %s', path)


def _finalise(result, src, tmp, *, min_savings, dry_run, backup, force=False,
              dest=None, stat_before=None):
    """Swap `tmp` in for `src` when it is worth it. Always cleans up `tmp`."""
    try:
        after = os.path.getsize(tmp)
        result.after = after
        smaller_enough = after < result.before * (1 - min_savings) if min_savings else after < result.before
        if not (smaller_enough or force):
            result.reason = 'not smaller' if after >= result.before else 'savings below threshold'
            return result
        if dry_run:
            result.reason = 'dry-run'
            return result
        # The source may have been deleted/replaced while we worked (e.g. an
        # admin replaced a sermon mid-encode) — never resurrect or clobber it.
        if stat_before is not None:
            try:
                st = os.stat(src)
            except FileNotFoundError:
                result.reason = 'source removed meanwhile'
                return result
            if (st.st_size, st.st_mtime_ns) != stat_before:
                result.reason = 'source changed meanwhile'
                return result
        if backup:
            backup(src)
        target = dest or src
        os.replace(tmp, target)
        tmp = None
        if dest and os.path.abspath(dest) != os.path.abspath(src):
            _safe_unlink(src)
            result.new_path = dest
        result.replaced = True
        return result
    finally:
        _safe_unlink(tmp)


# ============ Images ============

def _looks_photographic(im):
    sample = im.convert('RGB')
    sample.thumbnail((256, 256))
    colours = sample.getcolors(maxcolors=PHOTO_MIN_COLOURS)
    return colours is None  # None = more distinct colours than the cap


def _has_private_metadata(im):
    try:
        exif = im.getexif()
        if len(exif) or exif.get_ifd(0x8825):
            return True
    except Exception:
        pass
    return any(k in im.info for k in ('exif', 'xmp', 'XML:com.adobe.xmp'))


def compress_image(path, *, max_px=None, min_savings=0.0, dry_run=False,
                   backup=None, allow_format_change=False):
    """Downscale (never upscale), apply EXIF orientation, strip metadata
    (EXIF/GPS/XMP — privacy for member photos) and re-encode in place.

    Keeps the format and filename. With allow_format_change=True (new
    uploads only, where we generated the filename) a large opaque
    photographic PNG is stored as .jpg instead; see result.new_path."""
    from PIL import Image, ImageOps

    result = MediaResult(path=path, kind='image')
    try:
        st = os.stat(path)
    except OSError as exc:
        result.reason = f'unreadable: {exc}'
        return result
    result.before = st.st_size
    max_px = max_px or _cfg('MEDIA_IMAGE_MAX_PX')

    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    tmp = None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            try:
                with Image.open(path) as src_im:
                    fmt = (src_im.format or '').upper()
                    if fmt == 'MPO':  # multi-picture JPEG from phones
                        fmt = 'JPEG'
                    if fmt not in ('JPEG', 'PNG', 'WEBP', 'GIF'):
                        result.reason = f'unsupported format {fmt or "?"}'
                        return result
                    if getattr(src_im, 'n_frames', 1) > 1:
                        result.reason = 'animated - left as is'
                        return result
                    src_im.load()
                    had_metadata = _has_private_metadata(src_im)
                    icc = src_im.info.get('icc_profile')
                    transparency = src_im.info.get('transparency')
                    was_cmyk = src_im.mode == 'CMYK'
                    im = ImageOps.exif_transpose(src_im)
            except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
                result.reason = f'rejected (decompression bomb): {exc}'
                log.warning('media: %s %s', path, result.reason)
                return result

        resized = False
        if max(im.size) > max_px:
            im.thumbnail((max_px, max_px), Image.Resampling.LANCZOS)
            resized = True

        # Rebuild without any ancillary info so nothing (EXIF, GPS, XMP,
        # PNG text chunks, comments) is carried into the output.
        im.info = {}
        ext = os.path.splitext(path)[1].lower()
        dest = None
        out_fmt = fmt

        if (allow_format_change and fmt == 'PNG' and result.before >= PNG_TO_JPEG_MIN_BYTES
                and transparency is None):
            opaque = im.mode in ('RGB', 'L') or (
                im.mode in ('RGBA', 'LA') and im.getchannel('A').getextrema()[0] == 255)
            if opaque and _looks_photographic(im):
                out_fmt = 'JPEG'
                dest = os.path.splitext(path)[0] + '.jpg'
                ext = '.jpg'

        save_kwargs = {}
        if out_fmt == 'JPEG':
            if im.mode not in ('RGB', 'L'):
                im = im.convert('RGB')
            save_kwargs = dict(quality=_cfg('MEDIA_JPEG_QUALITY'), optimize=True,
                               progressive=True, exif=b'')
        elif out_fmt == 'PNG':
            save_kwargs = dict(optimize=True)
        elif out_fmt == 'WEBP':
            save_kwargs = dict(quality=_cfg('MEDIA_WEBP_QUALITY'), method=6, exif=b'')
        elif out_fmt == 'GIF':
            save_kwargs = dict(optimize=True)
        if transparency is not None and out_fmt in ('PNG', 'GIF') and im.mode in ('P', 'L', 'RGB'):
            save_kwargs['transparency'] = transparency  # keep see-through palette PNG/GIFs
        if icc and not was_cmyk and out_fmt in ('JPEG', 'PNG', 'WEBP'):
            save_kwargs['icc_profile'] = icc  # colour accuracy; not personal data

        tmp = _same_dir_temp(path, ext)
        im.save(tmp, format=out_fmt, **save_kwargs)
        if resized:
            result.notes.append(f'resized to {im.size[0]}x{im.size[1]}')
        if had_metadata:
            result.notes.append('metadata stripped')
        # Privacy beats a few bytes: a photo carrying EXIF/GPS is replaced
        # even when the clean copy isn't smaller.
        out = _finalise(result, path, tmp, min_savings=min_savings, dry_run=dry_run,
                        backup=backup, force=had_metadata, dest=dest)
        tmp = None
        return out
    except Exception as exc:  # corrupt file etc. — leave the original alone
        result.reason = f'error: {exc}'
        log.warning('media: image %s skipped: %s', path, exc)
        return result
    finally:
        _safe_unlink(tmp)


# ============ ffmpeg helpers ============

_ffmpeg_cache = {}


def find_ffmpeg():
    """Path to an ffmpeg binary, or None. imageio-ffmpeg first, then PATH."""
    if 'exe' in _ffmpeg_cache:
        return _ffmpeg_cache['exe']
    exe = None
    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as exc:  # not installed / no binary for this platform
        log.info('media: imageio-ffmpeg unavailable (%s); trying PATH', exc)
    if not exe:
        exe = shutil.which('ffmpeg')
    if not exe:
        log.warning('media: no ffmpeg found - audio/video compression disabled')
    _ffmpeg_cache['exe'] = exe
    return exe


@dataclass
class Probe:
    duration: float = None
    bitrate_kbps: int = None
    has_video: bool = False
    has_audio: bool = False
    has_cover: bool = False
    mono: bool = False
    width: int = None
    height: int = None
    audio_kbps: int = None


_DUR_RE = re.compile(r'Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)')
_BR_RE = re.compile(r'bitrate:\s*(\d+)\s*kb/s')
_STREAM_RE = re.compile(r'Stream #\d+:\d+.*?:\s*(Audio|Video):\s*(.*)')


def parse_probe(stderr):
    p = Probe()
    m = _DUR_RE.search(stderr or '')
    if m:
        p.duration = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    m = _BR_RE.search(stderr or '')
    if m:
        p.bitrate_kbps = int(m.group(1))
    for kind, rest in _STREAM_RE.findall(stderr or ''):
        if kind == 'Video':
            if 'attached pic' in rest:
                p.has_cover = True
                continue
            p.has_video = True
            dm = re.search(r'\b(\d{2,5})x(\d{2,5})\b', rest)
            if dm and p.width is None:
                p.width, p.height = int(dm.group(1)), int(dm.group(2))
        else:
            if not p.has_audio:
                p.has_audio = True
                p.mono = bool(re.search(r',\s*mono\b', rest))
                am = re.search(r'(\d+)\s*kb/s', rest)
                if am:
                    p.audio_kbps = int(am.group(1))
    return p


def probe(path, ffmpeg=None):
    ffmpeg = ffmpeg or find_ffmpeg()
    if not ffmpeg:
        return None
    try:
        proc = subprocess.run([ffmpeg, '-nostdin', '-hide_banner', '-i', path],
                              capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning('media: probe failed for %s: %s', path, exc)
        return None
    return parse_probe(proc.stderr)


def _duration_ok(src_dur, out_dur):
    if not src_dur or not out_dur:
        return False
    # Within 1% (encoder padding on a very short clip gets a small floor).
    return abs(out_dur - src_dur) <= max(0.01 * src_dur, 0.15)


def _run_ffmpeg(argv, timeout):
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, f'timed out after {int(timeout)}s'
    except OSError as exc:
        return False, str(exc)
    if proc.returncode != 0:
        return False, _short(proc.stderr)
    return True, ''


def _bitrate_kbps(value):
    s = str(value).lower().strip()
    return int(float(s[:-1]) * 1000) // 1000 if s.endswith('k') else int(s) // 1000


def build_audio_argv(ffmpeg, src, dst, info, bitrate, keep_cover=False):
    argv = [ffmpeg, '-nostdin', '-hide_banner', '-loglevel', 'error', '-y',
            '-i', src, '-map', '0:a:0']
    if keep_cover:
        argv += ['-map', '0:v:0', '-c:v', 'copy', '-disposition:v:0', 'attached_pic']
    argv += ['-map_metadata', '0', '-c:a', 'libmp3lame', '-b:a', str(bitrate)]
    if info is not None and info.mono:
        argv += ['-ac', '1']
    argv += ['-id3v2_version', '3', '-f', 'mp3', dst]
    return argv


def compress_audio(path, *, min_savings=0.0, dry_run=False, backup=None, ffmpeg=None):
    """Re-encode an MP3 to a speech-friendly bitrate in place (same name)."""
    result = MediaResult(path=path, kind='audio')
    ffmpeg = ffmpeg or find_ffmpeg()
    if not ffmpeg:
        result.reason = 'ffmpeg not available'
        log.warning('media: skipping %s (no ffmpeg)', path)
        return result
    try:
        st = os.stat(path)
    except OSError as exc:
        result.reason = f'unreadable: {exc}'
        return result
    result.before = st.st_size
    info = probe(path, ffmpeg)
    if not info or not info.has_audio or not info.duration:
        result.reason = 'no audio stream / unknown duration'
        return result

    bitrate = _cfg('MEDIA_AUDIO_BITRATE')
    target_kbps = _bitrate_kbps(bitrate)
    src_kbps = info.audio_kbps or info.bitrate_kbps
    if src_kbps and src_kbps <= target_kbps * 1.1:
        result.reason = f'already {src_kbps} kb/s'
        return result

    # Keep embedded cover art only when it is small; a multi-MB scan is
    # dead weight on a sermon.
    keep_cover = False
    if info.has_cover and src_kbps:
        audio_bytes = src_kbps * 1000 / 8 * info.duration
        keep_cover = (result.before - audio_bytes) < 300 * 1024

    tmp = _same_dir_temp(path, '.mp3')
    try:
        argv = build_audio_argv(ffmpeg, path, tmp, info, bitrate, keep_cover)
        ok, err = _run_ffmpeg(argv, timeout=max(120, info.duration))
        if not ok:
            result.reason = f'ffmpeg failed: {err}'
            log.warning('media: audio %s: %s', path, result.reason)
            return result
        out_info = probe(tmp, ffmpeg)
        if not out_info or not _duration_ok(info.duration, out_info.duration):
            result.reason = 'duration check failed'
            log.warning('media: audio %s: duration %s -> %s', path, info.duration,
                        out_info.duration if out_info else None)
            return result
        out = _finalise(result, path, tmp, min_savings=min_savings, dry_run=dry_run,
                        backup=backup, stat_before=(st.st_size, st.st_mtime_ns))
        tmp = None
        return out
    finally:
        _safe_unlink(tmp)


def build_video_argv(ffmpeg, src, dst, info, crf, max_width, preset):
    argv = [ffmpeg, '-nostdin', '-hide_banner', '-loglevel', 'error', '-y', '-i', src]
    if info.has_video:
        argv += ['-map', '0:v:0']
        if info.has_audio:
            argv += ['-map', '0:a:0']
        argv += ['-c:v', 'libx264', '-preset', str(preset), '-crf', str(crf),
                 '-pix_fmt', 'yuv420p',
                 # Never upscale; keep aspect; both dimensions even (yuv420p).
                 '-vf', f'scale=trunc(min({int(max_width)}\\,iw)/2)*2:-2']
    else:  # an audio-only .mp4 (sermon uploads accept mp4)
        argv += ['-map', '0:a:0', '-vn']
    if info.has_audio:
        argv += ['-c:a', 'aac', '-b:a', '96k']
    else:
        argv += ['-an']
    # Phone videos carry GPS in container metadata — drop all of it.
    argv += ['-map_metadata', '-1', '-map_chapters', '-1',
             '-movflags', '+faststart', '-f', 'mp4', dst]
    return argv


def compress_video(path, *, min_savings=0.0, dry_run=False, backup=None, ffmpeg=None):
    """H.264/AAC re-encode in place (same name), max 1280px wide, faststart."""
    result = MediaResult(path=path, kind='video')
    ffmpeg = ffmpeg or find_ffmpeg()
    if not ffmpeg:
        result.reason = 'ffmpeg not available'
        log.warning('media: skipping %s (no ffmpeg)', path)
        return result
    try:
        st = os.stat(path)
    except OSError as exc:
        result.reason = f'unreadable: {exc}'
        return result
    result.before = st.st_size
    info = probe(path, ffmpeg)
    if not info or not info.duration or not (info.has_video or info.has_audio):
        result.reason = 'no streams / unknown duration'
        return result

    tmp = _same_dir_temp(path, os.path.splitext(path)[1] or '.mp4')
    try:
        argv = build_video_argv(ffmpeg, path, tmp, info, _cfg('MEDIA_VIDEO_CRF'),
                                _cfg('MEDIA_VIDEO_MAX_WIDTH'), _cfg('MEDIA_VIDEO_PRESET'))
        ok, err = _run_ffmpeg(argv, timeout=max(300, info.duration * 4))
        if not ok:
            result.reason = f'ffmpeg failed: {err}'
            log.warning('media: video %s: %s', path, result.reason)
            return result
        out_info = probe(tmp, ffmpeg)
        if not out_info or not _duration_ok(info.duration, out_info.duration):
            result.reason = 'duration check failed'
            log.warning('media: video %s: duration %s -> %s', path, info.duration,
                        out_info.duration if out_info else None)
            return result
        out = _finalise(result, path, tmp, min_savings=min_savings, dry_run=dry_run,
                        backup=backup, stat_before=(st.st_size, st.st_mtime_ns))
        tmp = None
        return out
    finally:
        _safe_unlink(tmp)


def compress_file(path, **kwargs):
    ext = os.path.splitext(path)[1].lower()
    if ext in IMAGE_EXTS:
        kwargs.pop('ffmpeg', None)
        return compress_image(path, **kwargs)
    kwargs.pop('max_px', None)
    kwargs.pop('allow_format_change', None)
    if ext in AUDIO_EXTS:
        return compress_audio(path, **kwargs)
    if ext in VIDEO_EXTS:
        return compress_video(path, **kwargs)
    return MediaResult(path=path, kind='other', reason='unsupported type')


# ============ Upload hooks ============

def optimise_new_image(abs_path, rel_path, max_px=None):
    """Compress a just-saved, already-validated image upload. Returns the
    static/-relative path to store (it changes only when a large opaque
    PNG photo was stored as .jpg). Never raises."""
    if not _cfg('MEDIA_COMPRESS_ENABLED'):
        return rel_path
    try:
        res = compress_image(abs_path, max_px=max_px, allow_format_change=True)
    except Exception:  # defensive: an upload must never fail on this
        log.exception('media: optimising %s failed', abs_path)
        return rel_path
    if res.replaced:
        log.info('media: %s %d -> %d bytes %s', rel_path, res.before, res.after,
                 ' '.join(res.notes))
    if res.new_path:
        return rel_path.rsplit('/', 1)[0] + '/' + os.path.basename(res.new_path)
    return rel_path


def process_uploaded_image(abs_path, kind='photo'):
    """Public API for new image upload paths (gallery, executive photos...).

    Call it AFTER the existing validation (magic bytes, size) and the
    save. `kind` is 'avatar' (512px long edge) or anything else (1920px).
    Returns the absolute path of the stored file — usually `abs_path`, but
    a large opaque photo PNG comes back as the same name with .jpg, so
    store the basename of the returned path. Never raises."""
    max_px = _cfg('MEDIA_AVATAR_MAX_PX') if kind == 'avatar' else None
    folder, name = os.path.split(abs_path)
    rel = optimise_new_image(abs_path, 'x/' + name, max_px=max_px)
    return os.path.join(folder, rel.rsplit('/', 1)[-1])


_executor = None
_executor_lock = threading.Lock()


def _get_executor():
    global _executor
    with _executor_lock:
        if _executor is None:
            _executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='media')
        return _executor


def _background_job(app, abs_path):
    with app.app_context():
        try:
            res = compress_file(abs_path)
            log.info('media: background %s %s: %d -> %d bytes (%s)', res.kind, abs_path,
                     res.before, res.after, 'replaced' if res.replaced else res.reason)
        except Exception:
            log.exception('media: background compression of %s failed', abs_path)


def schedule_compression(abs_path):
    """Queue audio/video compression of a just-saved upload on the single
    background worker. The original stays in place (and is served) until
    the smaller file atomically replaces it."""
    if not _cfg('MEDIA_COMPRESS_ENABLED'):
        return None
    ext = os.path.splitext(abs_path)[1].lower()
    if ext not in AUDIO_EXTS | VIDEO_EXTS:
        return None
    app = current_app._get_current_object()
    return _get_executor().submit(_background_job, app, abs_path)


# ============ CLI: flask media compress ============

media_cli = AppGroup('media', help='Compress images, audio and video under app/static/.')

DEFAULT_DIRS = ('img', 'uploads', 'audio', 'video')
SMALL_ICON_BYTES = 50 * 1024


def _sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def _kind_of(path):
    ext = os.path.splitext(path)[1].lower()
    if ext in IMAGE_EXTS:
        return 'images'
    if ext in AUDIO_EXTS:
        return 'audio'
    if ext in VIDEO_EXTS:
        return 'video'
    return None


def _skip_reason(path, rel, size):
    name = os.path.basename(path).lower()
    if name.startswith('.mediatmp-'):
        return 'leftover temp'
    if 'favicon' in name:
        return 'favicon'
    if _kind_of(path) == 'images' and size < SMALL_ICON_BYTES and (
            'logo' in name or 'icon' in name):
        return 'small logo/icon'
    return None


def _min_savings_for(rel):
    # The hero video is already tuned; touch it only for a big win.
    if rel.replace(os.sep, '/').endswith('video/hero.mp4'):
        return 0.10
    return 0.05


def _fmt(n):
    for unit in ('B', 'KB', 'MB', 'GB'):
        if abs(n) < 1024 or unit == 'GB':
            return f'{n:.0f} {unit}' if unit == 'B' else f'{n:.1f} {unit}'
        n /= 1024


class Manifest:
    def __init__(self, path):
        self.path = path
        self.data = {}
        if path and os.path.exists(path):
            try:
                with open(path, encoding='utf-8') as fh:
                    self.data = json.load(fh)
            except (OSError, ValueError):
                log.warning('media: manifest %s unreadable - starting fresh', path)

    def is_done(self, rel, path):
        entry = self.data.get(rel)
        if not entry:
            return False
        st = os.stat(path)
        return entry.get('size') == st.st_size and entry.get('mtime_ns') == st.st_mtime_ns

    def record(self, rel, path, outcome):
        st = os.stat(path)
        self.data[rel] = {'size': st.st_size, 'mtime_ns': st.st_mtime_ns,
                          'sha256': _sha256(path), 'result': outcome}
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as fh:
            json.dump(self.data, fh, indent=1, sort_keys=True)
        os.replace(tmp, self.path)


def iter_media_files(roots, only=None):
    for root in roots:
        if not os.path.isdir(root):
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames.sort()
            for name in sorted(filenames):
                path = os.path.join(dirpath, name)
                kind = _kind_of(path)
                if kind and (only is None or kind == only):
                    yield path


def run_compress(static_root, roots, *, dry_run=False, only=None, backup_dir=None,
                 echo=print):
    """Shared by the CLI and tests. Returns (rows, total_before, total_after)."""
    manifest = Manifest(os.path.join(backup_dir, 'manifest.json')) if backup_dir else Manifest(None)
    rows = []
    total_before = total_after = 0
    for path in iter_media_files(roots, only):
        rel = os.path.relpath(path, static_root)
        if rel.startswith('..'):
            rel = os.path.abspath(path).lstrip(os.sep)
        size = os.path.getsize(path)
        reason = _skip_reason(path, rel, size)
        if not reason and manifest.path and manifest.is_done(rel, path):
            reason = 'already processed'
        if reason:
            echo(f'  skip  {rel}  ({reason})')
            total_before += size
            total_after += size
            continue

        def backup(src, rel=rel):
            if not backup_dir:
                return
            dst = os.path.join(backup_dir, rel)
            if not os.path.exists(dst):  # first original wins
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copy2(src, dst)

        max_px = _cfg('MEDIA_AVATAR_MAX_PX') if '/avatars/' in '/' + rel.replace(os.sep, '/') else None
        res = compress_file(path, max_px=max_px, min_savings=_min_savings_for(rel),
                            dry_run=dry_run, backup=backup if backup_dir else None)
        would = res.replaced or res.reason == 'dry-run'
        after = res.after if would else size
        total_before += size
        total_after += after
        rows.append((rel, res.kind, size, after, would, res.reason))
        status = ('would shrink' if dry_run else 'shrunk') if would else 'kept'
        pct = f'-{(1 - after / size) * 100:.0f}%' if would and size else ''
        extra = '' if would else f' ({res.reason})'
        echo(f'  {status:<12} {rel}  {_fmt(size)} -> {_fmt(after)} {pct}{extra}')
        if not dry_run and manifest.path and os.path.exists(path):
            manifest.record(rel, path, 'replaced' if res.replaced else res.reason)
    return rows, total_before, total_after


@media_cli.command('compress')
@click.option('--dry-run', is_flag=True, help='Report projected savings without changing files.')
@click.option('--only', type=click.Choice(['images', 'audio', 'video']), default=None)
@click.option('--path', 'paths', multiple=True, type=click.Path(exists=True, file_okay=False),
              help='Directory to process instead of the default static folders (repeatable).')
@click.option('--backup-dir', default=None,
              help='Where replaced originals go (default: instance/media_originals/).')
@click.option('--no-backup', is_flag=True, help='Do not keep the originals.')
def compress_command(dry_run, only, paths, backup_dir, no_backup):
    """Compress existing media under app/static/ (img, uploads, audio, video)."""
    static_root = current_app.static_folder
    roots = [os.path.abspath(p) for p in paths] or [os.path.join(static_root, d) for d in DEFAULT_DIRS]
    if no_backup:
        backup_dir = None
    else:
        backup_dir = os.path.abspath(backup_dir or os.path.join(current_app.instance_path,
                                                                'media_originals'))
        if os.path.commonpath([backup_dir, os.path.abspath(static_root)]) == os.path.abspath(static_root):
            raise click.UsageError('--backup-dir must be outside app/static/ (it would be served publicly).')
    if only in ('audio', 'video', None) and not find_ffmpeg():
        click.echo('warning: no ffmpeg found - audio/video will be skipped', err=True)
    click.echo(f"{'DRY RUN - ' if dry_run else ''}compressing media in: " + ', '.join(
        os.path.relpath(r) for r in roots))
    rows, before, after = run_compress(static_root, roots, dry_run=dry_run, only=only,
                                       backup_dir=None if dry_run else backup_dir,
                                       echo=click.echo)
    by_kind = {}
    for _rel, kind, b, a, _w, _r in rows:
        k = by_kind.setdefault(kind, [0, 0])
        k[0] += b
        k[1] += a
    click.echo('')
    for kind, (b, a) in sorted(by_kind.items()):
        click.echo(f'  {kind:<6} {_fmt(b)} -> {_fmt(a)}  (saves {_fmt(b - a)})')
    saved = before - after
    pct = f' ({saved / before * 100:.0f}%)' if before else ''
    click.echo(f"TOTAL {_fmt(before)} -> {_fmt(after)}  {'would save' if dry_run else 'saved'} "
               f'{_fmt(saved)}{pct}')
    if backup_dir and not dry_run:
        click.echo(f'originals backed up under {backup_dir}')
