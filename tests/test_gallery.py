"""
Gallery: admin photo/video management (section 'gallery', always granted to
every admin account) and the public /gallery page. Self-contained: a
throwaway SQLite file and upload folder in pytest's tmp_path.
"""
import io
import json
import os

import pytest

import config as config_module
from app import create_app, db as _db, cache
from app.models import Admin, GalleryPhoto, GalleryVideo

PNG = b'\x89PNG\r\n\x1a\n' + b'\x00' * 64
JPEG = b'\xff\xd8\xff\xe0' + b'\x00' * 64
MP4 = b'\x00\x00\x00\x18ftypmp42' + b'\x00' * 64
WEBM = b'\x1a\x45\xdf\xa3' + b'\x00' * 64
PASSWORD = 'Secret123!'

ACCOUNTS = {
    'admin': ('admin', None),                      # legacy admin, NULL = role default
    'limited': ('admin', json.dumps(['dashboard'])),
    'none': ('admin', json.dumps([])),
    'pastor': ('pastor', None),
    'developer': ('developer', None),
}


@pytest.fixture
def gapp(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module.TestingConfig, 'SQLALCHEMY_DATABASE_URI',
                        f"sqlite:///{tmp_path / 'gallery.db'}")
    monkeypatch.setattr(config_module.TestingConfig, 'CACHE_TYPE', 'SimpleCache')
    monkeypatch.setattr(config_module.TestingConfig, 'WTF_CSRF_ENABLED', False)
    monkeypatch.setattr(config_module.TestingConfig, 'RATELIMIT_ENABLED', False, raising=False)
    app = create_app('testing')
    app.config['UPLOAD_FOLDER'] = str(tmp_path / 'uploads')
    app.config['RATELIMIT_ENABLED'] = False
    with app.app_context():
        _db.create_all()
        cache.clear()
        for name, (role, perms) in ACCOUNTS.items():
            a = Admin(username=name, email=f'{name}@church.example.org', role=role, permissions=perms)
            a.set_password(PASSWORD)
            _db.session.add(a)
        _db.session.commit()
        yield app
        _db.session.remove()


def _login(app, name):
    c = app.test_client()
    r = c.post('/admin/login', data={'email': f'{name}@church.example.org', 'password': PASSWORD})
    assert r.status_code == 302 and '/admin/login' not in r.headers['Location']
    return c


def _upload_photos(client, files, **extra):
    data = {'caption': 'Harvest service', 'album': 'Sunday service', 'is_published': 'y'}
    data.update(extra)
    data['photos'] = [(io.BytesIO(body), name) for body, name in files]
    return client.post('/admin/gallery/photos', data=data, content_type='multipart/form-data')


def _photo_path(app, photo):
    return os.path.join(app.config['UPLOAD_FOLDER'], photo.image_filename[len('uploads/'):])


@pytest.mark.parametrize('name', ['admin', 'limited', 'none', 'pastor', 'developer'])
def test_every_role_can_add_and_delete_photos_and_videos(gapp, name):
    c = _login(gapp, name)
    assert c.get('/admin/gallery/photos').status_code == 200
    page = c.get('/admin/dashboard').get_data(as_text=True)
    assert '/admin/gallery/photos' in page  # sidebar link for every account

    r = _upload_photos(c, [(PNG, 'a.png'), (JPEG, 'b.jpg')])
    assert r.status_code == 302
    photos = GalleryPhoto.query.all()
    assert len(photos) == 2
    assert {p.album for p in photos} == {'Sunday service'}
    for p in photos:
        assert p.image_filename.startswith('uploads/gallery/photos/')
        assert os.path.exists(_photo_path(gapp, p))

    r = c.post('/admin/gallery/videos/add', data={
        'title': 'Easter choir', 'source': 'youtube',
        'youtube_url': 'https://www.youtube.com/watch?v=dQw4w9WgXcQ', 'is_published': 'y',
    })
    assert r.status_code == 302
    v = GalleryVideo.query.one()
    assert v.source == 'youtube'

    for p in photos:
        path = _photo_path(gapp, p)
        assert c.post(f'/admin/gallery/photos/{p.id}/delete').status_code == 302
        assert not os.path.exists(path)
    assert c.post(f'/admin/gallery/videos/{v.id}/delete').status_code == 302
    assert GalleryPhoto.query.count() == 0 and GalleryVideo.query.count() == 0


def test_gallery_always_in_permission_list(gapp):
    limited = Admin.query.filter_by(username='limited').one()
    assert limited.can('gallery') and not limited.can('members')
    assert limited.permission_list == ['dashboard', 'gallery']
    limited.set_permissions([])  # saving access never removes it
    assert limited.can('gallery')


def test_anonymous_blocked(gapp):
    c = gapp.test_client()
    for url in ('/admin/gallery/photos', '/admin/gallery/videos', '/admin/gallery/videos/add'):
        r = c.get(url)
        assert r.status_code == 302 and '/admin/login' in r.headers['Location']
    r = _upload_photos(c, [(PNG, 'a.png')])
    assert r.status_code == 302 and '/admin/login' in r.headers['Location']
    r = c.post('/admin/gallery/videos/add', data={
        'title': 'x', 'source': 'youtube', 'youtube_url': 'https://youtu.be/dQw4w9WgXcQ'})
    assert '/admin/login' in r.headers['Location']
    assert GalleryPhoto.query.count() == 0 and GalleryVideo.query.count() == 0


def test_bad_files_rejected(gapp):
    c = _login(gapp, 'limited')
    r = _upload_photos(c, [(b'%PDF-1.4 not a photo', 'evil.png'), (b'GIF89a' + b'\x00' * 20, 'x.gif')])
    assert r.status_code == 200
    assert 'Not uploaded' in r.get_data(as_text=True)
    assert GalleryPhoto.query.count() == 0
    folder = os.path.join(gapp.config['UPLOAD_FOLDER'], 'gallery', 'photos')
    assert not os.path.isdir(folder) or os.listdir(folder) == []

    # Mixed batch: the good one is kept, the bad one reported.
    r = _upload_photos(c, [(PNG, 'ok.png'), (b'MZ\x90\x00', 'bad.png')])
    assert r.status_code == 302 and GalleryPhoto.query.count() == 1

    # Oversized photo (over 8 MB) refused.
    big = b'\xff\xd8\xff\xe0' + b'\x00' * (8 * 1024 * 1024 + 10)
    _upload_photos(c, [(big, 'big.jpg')])
    assert GalleryPhoto.query.count() == 1

    # Video: not MP4/WebM by content.
    r = c.post('/admin/gallery/videos/add', data={
        'title': 'Bad', 'source': 'upload', 'video': (io.BytesIO(b'not a video at all'), 'x.mp4')},
        content_type='multipart/form-data')
    assert r.status_code == 200 and 'Only MP4 or WebM' in r.get_data(as_text=True)
    assert GalleryVideo.query.count() == 0


def test_video_upload_with_poster_and_delete_removes_files(gapp):
    c = _login(gapp, 'pastor')
    r = c.post('/admin/gallery/videos/add', data={
        'title': 'Youth night', 'source': 'upload', 'is_published': 'y',
        'video': (io.BytesIO(MP4), 'clip.mp4'), 'poster': (io.BytesIO(PNG), 'cover.png'),
    }, content_type='multipart/form-data')
    assert r.status_code == 302
    v = GalleryVideo.query.one()
    assert v.video_filename.endswith('.mp4') and v.poster_filename.endswith('.png')
    files = [os.path.join(gapp.config['UPLOAD_FOLDER'], f[len('uploads/'):]) for f in (v.video_filename, v.poster_filename)]
    assert all(os.path.exists(f) for f in files)

    r = c.post('/admin/gallery/videos/add', data={
        'title': 'WebM clip', 'source': 'upload', 'video': (io.BytesIO(WEBM), 'clip.webm')},
        content_type='multipart/form-data')
    assert r.status_code == 302
    assert GalleryVideo.query.filter_by(title='WebM clip').one().video_filename.endswith('.webm')

    c.post(f'/admin/gallery/videos/{v.id}/delete')
    assert not any(os.path.exists(f) for f in files)


@pytest.mark.parametrize('url,ok', [
    ('https://www.youtube.com/watch?v=dQw4w9WgXcQ', True),
    ('https://youtu.be/dQw4w9WgXcQ', True),
    ('https://www.youtube.com/shorts/dQw4w9WgXcQ', True),
    ('https://www.youtube.com/watch?v=short', False),
    ('https://evil.example.com/watch?v=dQw4w9WgXcQ', False),
    ('javascript:alert(1)', False),
    ('https://youtube.com.evil.example/watch?v=dQw4w9WgXcQ', False),
])
def test_youtube_url_validation(gapp, url, ok):
    c = _login(gapp, 'developer')
    r = c.post('/admin/gallery/videos/add', data={'title': 'Clip', 'source': 'youtube', 'youtube_url': url})
    assert (GalleryVideo.query.count() == 1) is ok
    if not ok:
        assert 'Enter a YouTube video link' in r.get_data(as_text=True)


def test_edit_photo_and_public_page_lists_only_published(gapp):
    c = _login(gapp, 'admin')
    _upload_photos(c, [(PNG, 'pub.png')], caption='Choir on Easter Sunday', album='Choir')
    _upload_photos(c, [(PNG, 'hidden.png')], caption='Secret rehearsal', album='Youth', is_published='')
    c.post('/admin/gallery/videos/add', data={
        'title': 'Public video', 'source': 'youtube', 'youtube_url': 'https://youtu.be/dQw4w9WgXcQ', 'is_published': 'y'})
    c.post('/admin/gallery/videos/add', data={
        'title': 'Hidden video', 'source': 'youtube', 'youtube_url': 'https://youtu.be/aaaaaaaaaaa'})

    public = gapp.test_client()
    page = public.get('/gallery').get_data(as_text=True)
    assert 'Choir on Easter Sunday' in page and 'Public video' in page
    assert 'Secret rehearsal' not in page and 'Hidden video' not in page
    assert '>Youth<' not in page  # albums only from published photos
    assert 'https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg' in page
    assert '<iframe' not in page  # click-to-load facade

    # Album filter
    assert 'Choir on Easter Sunday' in public.get('/gallery?album=Choir').get_data(as_text=True)

    # Edit: publish the hidden photo, change its caption.
    hidden = GalleryPhoto.query.filter_by(caption='Secret rehearsal').one()
    r = c.post(f'/admin/gallery/photos/{hidden.id}/edit', data={
        'caption': 'Youth rehearsal', 'album': 'Youth', 'is_published': 'y'})
    assert r.status_code == 302
    page = public.get('/gallery').get_data(as_text=True)
    assert 'Youth rehearsal' in page


def test_public_empty_states_nav_and_sitemap(gapp):
    c = gapp.test_client()
    page = c.get('/gallery').get_data(as_text=True)
    assert 'Photos from our services and events will appear here soon' in page
    assert 'Videos from our services and events will appear here soon' in page
    assert 'href="/gallery"' in c.get('/').get_data(as_text=True)
    assert '/gallery</loc>' in c.get('/sitemap.xml').get_data(as_text=True)
