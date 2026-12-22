"""Public sermons page: audio archive cards + client-side pager markup."""
import re
from datetime import date

from app.models import AudioSermon


def _add_audio(db, n):
    for i in range(n):
        db.session.add(AudioSermon(
            title='Salvation by Faith' if i == 0 else ('grace for today' if i == 1 else f'Sermon {i}'),
            preacher='Rev. John McArthur' if i == 0 else 'pastor ama',
            audio_path=f'uploads/audio/s{i}.mp3',
            message='Pastor Kofi on Romans.' if i == 0 else None,
            sermon_date=date(2026, 1, 1 + i),
        ))
    db.session.commit()


def _audio_section(html):
    start = html.index('id="audio-archive"')
    return html[start:html.index('<!-- Subscribe CTA -->')]


def test_audio_cards_render_all_with_pager_hidden_without_js(client, db):
    _add_audio(db, 10)
    html = client.get('/sermons').get_data(as_text=True)
    section = _audio_section(html)
    assert section.count('data-audio-card') == 10
    # Every card visible server-side; pager only revealed by JS.
    assert 'data-audio-card hidden' not in section
    assert re.search(r'<nav class="audio-pager"[^>]*\bhidden\b', section)
    assert 'aria-live="polite"' in section
    assert 'js/sermons_audio.js' in html and 'css/sermons_audio.css' in html
    # Must not collide with main.js's video search selectors.
    assert 'col-lg-6 mb-4' not in section and 'class="pagination' not in section
    assert '\u2014' not in section


def test_audio_titles_shown_as_stored(client, db):
    _add_audio(db, 2)
    section = _audio_section(client.get('/sermons').get_data(as_text=True))
    assert 'Salvation by Faith' in section
    assert 'Rev. John McArthur' in section
    assert 'Pastor Kofi on Romans.' in section
    # All-lowercase input still gets tidied up.
    assert 'Grace For Today' in section and 'Pastor Ama' in section


def test_audio_empty_state(client, db):
    section = _audio_section(client.get('/sermons').get_data(as_text=True))
    assert 'No audio sermons have been uploaded yet.' in section
    assert 'data-audio-pager' not in section
