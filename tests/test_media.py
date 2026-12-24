"""
Media compression (app/media.py): images via Pillow, audio/video via
ffmpeg (mocked, plus one real round-trip when imageio-ffmpeg is present),
the upload hooks and the `flask media compress` CLI. Self-contained: a
throwaway SQLite file and upload folder in pytest's tmp_path.
"""
import io
import os
import random
import subprocess
from unittest import mock

import pytest
from PIL import Image

import config as config_module
from app import create_app, db as _db, cache
from app import media
from app.models import Admin, Member, Testimony, AudioSermon


# ============ fixtures / helpers ============

def _noise_image(w, h, seed=1):
    """A photographic-ish image (random noise compresses poorly, so a
    re-encode at quality 82 reliably beats a quality-100 original)."""
    rnd = random.Random(seed)
    small = Image.new('RGB', (max(1, w // 8), max(1, h // 8)))
    small.putdata([(rnd.randrange(256), rnd.randrange(256), rnd.randrange(256))
                   for _ in range(small.size[0] * small.size[1])])
    return small.resize((w, h), Image.Resampling.BICUBIC)


def _exif_with_gps():
    exif = Image.Exif()
    exif[0x010F] = 'PhoneMaker'   # Make
    exif[0x0112] = 1              # Orientation
    exif[0x8825] = {1: 'N', 2: (5.0, 33.0, 12.0), 3: 'W', 4: (0.0, 14.0, 30.0)}  # GPS IFD
    return exif


def _write_jpeg(path, w, h, quality=100, exif=None):
    im = _noise_image(w, h)
    kwargs = {'quality': quality}
    if exif is not None:
        kwargs['exif'] = exif
    im.save(path, 'JPEG', **kwargs)
    return path


def _has_gps(path):
    with Image.open(path) as im:
        exif = im.getexif()
        return bool(exif.get_ifd(0x8825)) or 0x8825 in exif


def _make_app(tmp_path, monkeypatch, compress=True):
    monkeypatch.setattr(config_module.TestingConfig, 'SQLALCHEMY_DATABASE_URI',
                        f"sqlite:///{tmp_path / 'media.db'}")
    monkeypatch.setattr(config_module.TestingConfig, 'CACHE_TYPE', 'SimpleCache')
    monkeypatch.setattr(config_module.TestingConfig, 'WTF_CSRF_ENABLED', False)
    monkeypatch.setattr(config_module.TestingConfig, 'RATELIMIT_ENABLED', False, raising=False)
    app = create_app('testing')
    app.config['UPLOAD_FOLDER'] = str(tmp_path / 'uploads')
    app.config['RATELIMIT_ENABLED'] = False
    app.config['MEDIA_COMPRESS_ENABLED'] = compress
    return app


@pytest.fixture
def media_app(tmp_path, monkeypatch):
    app = _make_app(tmp_path, monkeypatch)
    with app.app_context():
        _db.create_all()
        cache.clear()
        admin = Admin(username='pastor', email='pastor@church.example.org', role='pastor')
        admin.set_password('Secret123!')
        member = Member(full_name='Ama Mensah', email='ama@example.com')
        member.set_password('MemberPass123!')
        _db.session.add_all([admin, member])
        _db.session.commit()
        yield app
        _db.session.remove()


# ============ images ============

def test_image_downscaled_and_gps_stripped(tmp_path):
    p = _write_jpeg(str(tmp_path / 'photo.jpg'), 3000, 2000, exif=_exif_with_gps())
    assert _has_gps(p)
    before = os.path.getsize(p)

    res = media.compress_image(p, max_px=1920)

    assert res.replaced and res.after < before
    with Image.open(p) as im:
        assert im.size == (1920, 1280)
        assert im.format == 'JPEG'
        assert len(im.getexif()) == 0
    assert not _has_gps(p)
    assert not [f for f in os.listdir(tmp_path) if f.startswith('.mediatmp-')]


def test_exif_orientation_applied(tmp_path):
    exif = Image.Exif()
    exif[0x0112] = 6  # rotate 90 CW on display
    p = _write_jpeg(str(tmp_path / 'rot.jpg'), 400, 200, exif=exif)
    media.compress_image(p, max_px=1920)
    with Image.open(p) as im:
        assert im.size == (200, 400)
        assert im.getexif().get(0x0112) is None


def test_small_image_not_upscaled(tmp_path):
    p = _write_jpeg(str(tmp_path / 'small.jpg'), 120, 80)
    media.compress_image(p, max_px=1920)
    with Image.open(p) as im:
        assert im.size == (120, 80)


def test_not_replaced_when_result_is_bigger(tmp_path):
    p = str(tmp_path / 'tiny.jpg')
    _noise_image(300, 200).save(p, 'JPEG', quality=20)  # already tiny, no metadata
    original = open(p, 'rb').read()

    res = media.compress_image(p, max_px=1920)

    assert not res.replaced
    assert res.reason in ('not smaller', 'savings below threshold')
    assert open(p, 'rb').read() == original
    assert not [f for f in os.listdir(tmp_path) if f.startswith('.mediatmp-')]


def test_decompression_bomb_rejected(tmp_path, monkeypatch):
    p = str(tmp_path / 'bomb.png')
    Image.new('RGB', (200, 200)).save(p)  # 40,000 px
    original = open(p, 'rb').read()
    monkeypatch.setattr(media, 'MAX_IMAGE_PIXELS', 10_000)  # > 2x -> Error
    res = media.compress_image(p)
    assert 'decompression bomb' in res.reason and not res.replaced
    monkeypatch.setattr(media, 'MAX_IMAGE_PIXELS', 30_000)  # 1x-2x -> warning band
    res = media.compress_image(p)
    assert 'decompression bomb' in res.reason
    assert open(p, 'rb').read() == original


def test_png_keeps_transparency_and_name(tmp_path):
    p = str(tmp_path / 'logo.png')
    im = Image.new('RGBA', (2400, 1200), (0, 0, 0, 0))
    im.paste((200, 150, 60, 255), (100, 100, 900, 900))
    im.save(p, optimize=False, compress_level=0)
    res = media.compress_image(p, max_px=1920)
    assert res.replaced and os.path.exists(p)
    with Image.open(p) as out:
        assert out.format == 'PNG' and out.mode == 'RGBA'
        assert out.size == (1920, 960)
        assert out.getpixel((0, 0))[3] == 0


def test_new_upload_png_and_jpeg_become_webp(tmp_path):
    p = str(tmp_path / 'abc_upload.png')
    _noise_image(1600, 1200).save(p, compress_level=0)
    res = media.compress_image(p, allow_format_change=True)
    assert res.replaced and res.new_path == str(tmp_path / 'abc_upload.webp')
    assert not os.path.exists(p) and os.path.exists(res.new_path)
    with Image.open(res.new_path) as im:
        assert im.format == 'WEBP'

    j = _write_jpeg(str(tmp_path / 'xyz_upload.jpg'), 1600, 1200)
    res = media.compress_image(j, allow_format_change=True)
    assert res.replaced and res.new_path == str(tmp_path / 'xyz_upload.webp')
    assert not os.path.exists(j) and os.path.exists(res.new_path)

    # Existing files (CLI) never change name/format.
    q = str(tmp_path / 'site.png')
    _noise_image(1600, 1200).save(q, compress_level=0)
    res = media.compress_image(q)
    assert res.new_path is None and os.path.exists(q)


def test_corrupt_image_left_alone(tmp_path):
    p = str(tmp_path / 'bad.jpg')
    open(p, 'wb').write(b'\xff\xd8\xff' + b'garbage' * 10)
    res = media.compress_image(p)
    assert not res.replaced and res.reason.startswith(('error', 'unsupported'))


# ============ audio / video (subprocess mocked) ============

PROBE_MP3 = """Input #0, mp3, from 'x.mp3':
  Duration: 00:10:00.00, start: 0.025057, bitrate: 192 kb/s
  Stream #0:0: Audio: mp3 (mp3float), 44100 Hz, mono, fltp, 192 kb/s
"""
PROBE_MP3_OUT = PROBE_MP3.replace('192 kb/s', '96 kb/s').replace('00:10:00.00', '00:10:00.03')

PROBE_MP4 = """Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'x.mp4':
  Duration: 00:00:30.00, start: 0.000000, bitrate: 6000 kb/s
  Stream #0:0[0x1](und): Video: h264 (High) (avc1 / 0x31637661), yuv420p, 1920x1080, 5800 kb/s, 25 fps
  Stream #0:1[0x2](und): Audio: aac (LC) (mp4a / 0x6134706D), 48000 Hz, stereo, fltp, 192 kb/s
"""


def _fake_run_factory(src_probe, out_probe, out_bytes=1000, calls=None, rc=0):
    def fake_run(argv, capture_output=True, text=True, timeout=None):
        assert isinstance(argv, list) and timeout  # list argv, explicit timeout
        if calls is not None:
            calls.append(argv)
        if '-f' in argv and argv[-1].endswith(('.mp3', '.mp4')) and '.mediatmp-' in argv[-1]:
            with open(argv[-1], 'wb') as fh:
                fh.write(b'\x00' * out_bytes)
            return subprocess.CompletedProcess(argv, rc, '', 'boom ' * 200 if rc else '')
        probed = argv[-1]
        stderr = out_probe if '.mediatmp-' in probed else src_probe
        return subprocess.CompletedProcess(argv, 1, '', stderr)
    return fake_run


def test_parse_probe():
    p = media.parse_probe(PROBE_MP4)
    assert p.duration == 30.0 and p.has_video and p.has_audio
    assert (p.width, p.height) == (1920, 1080) and not p.mono
    a = media.parse_probe(PROBE_MP3)
    assert a.mono and a.audio_kbps == 192 and not a.has_video


def test_compress_audio_argv_and_replace(tmp_path, monkeypatch):
    src = tmp_path / 'sermon.mp3'
    src.write_bytes(b'ID3' + b'\x00' * 50_000)
    calls = []
    monkeypatch.setattr(media.subprocess, 'run', _fake_run_factory(PROBE_MP3, PROBE_MP3_OUT, calls=calls))

    res = media.compress_audio(str(src), ffmpeg='/fake/ffmpeg')

    assert res.replaced and os.path.getsize(src) == 1000
    enc = [c for c in calls if '-c:a' in c][0]
    assert enc[0] == '/fake/ffmpeg' and '-nostdin' in enc and '-y' in enc
    assert enc[enc.index('-b:a') + 1] == '96k'
    assert enc[enc.index('-c:a') + 1] == 'libmp3lame'
    assert enc[enc.index('-ac') + 1] == '1'  # mono source stays mono
    assert enc[enc.index('-map_metadata') + 1] == '0'


def test_compress_audio_duration_mismatch_keeps_original(tmp_path, monkeypatch):
    src = tmp_path / 'sermon.mp3'
    src.write_bytes(b'ID3' + b'\x00' * 50_000)
    bad = PROBE_MP3_OUT.replace('00:10:00.03', '00:09:00.00')
    monkeypatch.setattr(media.subprocess, 'run', _fake_run_factory(PROBE_MP3, bad))
    res = media.compress_audio(str(src), ffmpeg='/fake/ffmpeg')
    assert not res.replaced and res.reason == 'duration check failed'
    assert os.path.getsize(src) == 50_003
    assert not [f for f in os.listdir(tmp_path) if f.startswith('.mediatmp-')]


def test_compress_audio_ffmpeg_failure_logged_shortened(tmp_path, monkeypatch):
    src = tmp_path / 'sermon.mp3'
    src.write_bytes(b'ID3' + b'\x00' * 50_000)
    monkeypatch.setattr(media.subprocess, 'run', _fake_run_factory(PROBE_MP3, PROBE_MP3_OUT, rc=1))
    res = media.compress_audio(str(src), ffmpeg='/fake/ffmpeg')
    assert not res.replaced and res.reason.startswith('ffmpeg failed')
    assert len(res.reason) < media.STDERR_KEEP + 60


def test_low_bitrate_audio_skipped(tmp_path, monkeypatch):
    src = tmp_path / 'a.mp3'
    src.write_bytes(b'ID3' + b'\x00' * 100)
    monkeypatch.setattr(media.subprocess, 'run', _fake_run_factory(PROBE_MP3_OUT, PROBE_MP3_OUT))
    res = media.compress_audio(str(src), ffmpeg='/fake/ffmpeg')
    assert not res.replaced and res.reason.startswith('already')


def test_missing_ffmpeg_degrades(tmp_path, monkeypatch):
    monkeypatch.setattr(media, '_ffmpeg_cache', {})
    monkeypatch.setitem(__import__('sys').modules, 'imageio_ffmpeg', None)  # import fails
    monkeypatch.setattr(media.shutil, 'which', lambda name: None)
    assert media.find_ffmpeg() is None
    src = tmp_path / 'a.mp3'
    src.write_bytes(b'ID3' + b'\x00' * 100)
    v = tmp_path / 'v.mp4'
    v.write_bytes(b'\x00' * 100)
    assert media.compress_audio(str(src)).reason == 'ffmpeg not available'
    assert media.compress_video(str(v)).reason == 'ffmpeg not available'
    monkeypatch.setattr(media, '_ffmpeg_cache', {})


def test_video_argv():
    info = media.parse_probe(PROBE_MP4)
    argv = media.build_video_argv('/ff', 'in.mp4', 'out.mp4', info, 28, 1280, 'slow')
    assert argv[argv.index('-c:v') + 1] == 'libx264'
    assert argv[argv.index('-crf') + 1] == '28'
    assert argv[argv.index('-pix_fmt') + 1] == 'yuv420p'
    assert '1280' in argv[argv.index('-vf') + 1]
    assert argv[argv.index('-movflags') + 1] == '+faststart'
    assert argv[argv.index('-b:a') + 1] == '96k' and '-an' not in argv
    assert argv[argv.index('-map_metadata') + 1] == '-1'  # no GPS from phones

    silent = media.parse_probe(PROBE_MP4.split('  Stream #0:1')[0])
    argv = media.build_video_argv('/ff', 'in.mp4', 'out.mp4', silent, 28, 1280, 'slow')
    assert '-an' in argv and '-c:a' not in argv


def test_compress_video_mocked(tmp_path, monkeypatch):
    src = tmp_path / 'clip.mp4'
    src.write_bytes(b'\x00' * 80_000)
    monkeypatch.setattr(media.subprocess, 'run', _fake_run_factory(PROBE_MP4, PROBE_MP4))
    res = media.compress_video(str(src), ffmpeg='/fake/ffmpeg')
    assert res.replaced and os.path.getsize(src) == 1000


# ============ upload hooks ============

def _admin_client(app):
    c = app.test_client()
    assert c.post('/admin/login', data={'email': 'pastor@church.example.org',
                                        'password': 'Secret123!'}).status_code == 302
    return c


def _member_client(app):
    c = app.test_client()
    assert c.post('/members/login', data={'email': 'ama@example.com',
                                          'password': 'MemberPass123!'}).status_code == 302
    return c


def _jpeg_bytes(w, h, exif=None, quality=95):
    buf = io.BytesIO()
    kwargs = {'quality': quality}
    if exif is not None:
        kwargs['exif'] = exif
    _noise_image(w, h).save(buf, 'JPEG', **kwargs)
    return buf.getvalue()


def test_testimony_photo_upload_is_compressed(media_app):
    c = _member_client(media_app)
    data = {'testimony': 'God provided for my family when we had nothing left, and I want '
                         'everyone to know His faithfulness.',
            'consent': 'y',
            'photo': (io.BytesIO(_jpeg_bytes(2600, 1600, _exif_with_gps())), 'me.jpg')}
    r = c.post('/blog/testimonies/share', data=data, content_type='multipart/form-data')
    assert r.status_code == 302
    t = Testimony.query.one()
    path = os.path.join(media_app.config['UPLOAD_FOLDER'], 'testimonies',
                        os.path.basename(t.image_filename))
    with Image.open(path) as im:
        assert max(im.size) == 1920
    assert not _has_gps(path)


def test_member_avatar_upload_is_compressed(media_app):
    c = _member_client(media_app)
    r = c.post('/members/profile', data={'avatar': (io.BytesIO(_jpeg_bytes(1200, 900)), 'a.jpg')},
               content_type='multipart/form-data')
    assert r.status_code == 302
    m = Member.query.filter_by(email='ama@example.com').one()
    assert m.avatar_filename.startswith('uploads/avatars/')
    path = os.path.join(media_app.config['UPLOAD_FOLDER'], 'avatars',
                        os.path.basename(m.avatar_filename))
    with Image.open(path) as im:
        assert max(im.size) == 512


def test_upload_hook_disabled_leaves_file(media_app):
    media_app.config['MEDIA_COMPRESS_ENABLED'] = False
    with mock.patch.object(media, 'compress_image') as ci:
        c = _member_client(media_app)
        c.post('/members/profile', data={'avatar': (io.BytesIO(_jpeg_bytes(800, 600)), 'a.jpg')},
               content_type='multipart/form-data')
        ci.assert_not_called()


def test_invalid_upload_rejected_before_compression(media_app):
    with mock.patch.object(media, 'compress_image') as ci:
        c = _member_client(media_app)
        c.post('/members/profile', data={'avatar': (io.BytesIO(b'not an image at all'), 'a.jpg')},
               content_type='multipart/form-data')
        ci.assert_not_called()


def test_audio_upload_schedules_background_compression(media_app):
    c = _admin_client(media_app)
    with mock.patch('app.admin.schedule_compression') as sched:
        r = c.post('/admin/sermons/audio/add', data={
            'title': 'Grace', 'preacher': 'Pastor', 'message': 'Word',
            'sermon_date': '2026-11-01',
            'audio_file': (io.BytesIO(b'ID3' + b'\x00' * 2000), 'grace.mp3'),
        }, content_type='multipart/form-data')
    assert r.status_code == 302, r.get_data(as_text=True)[:500]
    s = AudioSermon.query.one()
    sched.assert_called_once()
    called_path = sched.call_args[0][0]
    assert called_path.endswith(os.path.basename(s.audio_path)) and os.path.exists(called_path)


def test_schedule_compression_runs_in_background(media_app, tmp_path):
    p = tmp_path / 'x.mp3'
    p.write_bytes(b'ID3')
    with mock.patch.object(media, 'compress_file') as cf:
        cf.return_value = media.MediaResult(path=str(p), kind='audio', reason='mocked')
        fut = media.schedule_compression(str(p))
        fut.result(timeout=10)
        cf.assert_called_once_with(str(p))
    assert media.schedule_compression(str(tmp_path / 'doc.pdf')) is None  # never PDFs


# ============ CLI ============

def test_cli_dry_run_reports_without_changing_files(media_app, tmp_path):
    d = tmp_path / 'site'
    d.mkdir()
    big = _write_jpeg(str(d / 'big.jpg'), 3000, 2000)
    original = open(big, 'rb').read()
    backup = tmp_path / 'backups'

    out = media_app.test_cli_runner().invoke(args=[
        'media', 'compress', '--dry-run', '--only', 'images', '--path', str(d),
        '--backup-dir', str(backup)])

    assert out.exit_code == 0, out.output
    assert 'would shrink' in out.output and 'TOTAL' in out.output and 'would save' in out.output
    assert open(big, 'rb').read() == original
    assert not backup.exists()


def test_cli_real_run_backs_up_and_is_idempotent(media_app, tmp_path):
    d = tmp_path / 'site'
    d.mkdir()
    big = _write_jpeg(str(d / 'big.jpg'), 3000, 2000)
    original = open(big, 'rb').read()
    (d / 'favicon.png').write_bytes(b'\x89PNG')
    backup = tmp_path / 'backups'
    runner = media_app.test_cli_runner()

    out = runner.invoke(args=['media', 'compress', '--path', str(d), '--backup-dir', str(backup)])
    assert out.exit_code == 0, out.output
    assert 'shrunk' in out.output and 'favicon' in out.output
    assert os.path.getsize(big) < len(original)
    backups = [os.path.join(r, f) for r, _, fs in os.walk(backup) for f in fs if f == 'big.jpg']
    assert len(backups) == 1 and open(backups[0], 'rb').read() == original
    assert (backup / 'manifest.json').exists()

    out2 = runner.invoke(args=['media', 'compress', '--path', str(d), '--backup-dir', str(backup)])
    assert 'already processed' in out2.output


def test_cli_refuses_backup_dir_inside_static(media_app, tmp_path):
    out = media_app.test_cli_runner().invoke(args=[
        'media', 'compress', '--path', str(tmp_path),
        '--backup-dir', os.path.join(media_app.static_folder, 'orig')])
    assert out.exit_code != 0


# ============ real ffmpeg round-trip (only when a binary is available) ============

def _real_ffmpeg():
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


@pytest.mark.skipif(_real_ffmpeg() is None, reason='imageio-ffmpeg binary not available')
def test_real_ffmpeg_audio_and_video(tmp_path, monkeypatch):
    ff = _real_ffmpeg()
    monkeypatch.setattr(media, '_ffmpeg_cache', {'exe': ff})
    mp3 = str(tmp_path / 'tone.mp3')
    subprocess.run([ff, '-nostdin', '-y', '-loglevel', 'error', '-f', 'lavfi',
                    '-i', 'sine=frequency=440:duration=2', '-ac', '2',
                    '-c:a', 'libmp3lame', '-b:a', '320k', mp3], check=True, timeout=60)
    mp4 = str(tmp_path / 'pattern.mp4')
    subprocess.run([ff, '-nostdin', '-y', '-loglevel', 'error',
                    '-f', 'lavfi', '-i', 'testsrc2=duration=2:size=1920x1080:rate=25',
                    '-f', 'lavfi', '-i', 'sine=frequency=330:duration=2',
                    '-c:v', 'libx264', '-crf', '8', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p',
                    '-c:a', 'aac', '-b:a', '256k', '-shortest', mp4], check=True, timeout=120)
    a_before, v_before = os.path.getsize(mp3), os.path.getsize(mp4)

    ra = media.compress_audio(mp3)
    rv = media.compress_video(mp4)

    assert ra.replaced, ra.reason
    assert os.path.getsize(mp3) < a_before
    assert rv.replaced, rv.reason
    assert os.path.getsize(mp4) < v_before
    info = media.probe(mp4)
    assert info.width == 1280 and info.height == 720 and info.has_audio
    assert abs(info.duration - 2.0) < 0.2


def test_public_process_uploaded_image_api(media_app, tmp_path):
    p = str(tmp_path / 'u_photo.png')
    _noise_image(1600, 1200).save(p, compress_level=0)
    out = media.process_uploaded_image(p, kind='avatar')
    assert out == str(tmp_path / 'u_photo.webp') and os.path.exists(out)
    with Image.open(out) as im:
        assert max(im.size) == 512
    q = _write_jpeg(str(tmp_path / 'g.jpg'), 2500, 1000)
    assert media.process_uploaded_image(q, kind='gallery') == str(tmp_path / 'g.webp')
    media_app.config['MEDIA_COMPRESS_ENABLED'] = False
    r = _write_jpeg(str(tmp_path / 'h.jpg'), 2500, 1000)
    assert media.process_uploaded_image(r) == r
    with Image.open(r) as im:
        assert im.size == (2500, 1000)
