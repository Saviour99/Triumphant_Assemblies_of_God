"""
Admin dashboard: e-book categories manager (owner request: "let the admin
add more categories"). Lives under the same 'ebooks' permission section as
the rest of e-book management (Admin > E-books already has its own
sidebar entry; this is reached from a "Manage categories" button on that
list rather than adding a second sidebar item for one small sub-table).

Routes register onto `admin_bp`; imported at the bottom of app/admin.py,
same convention as app/admin_ministries.py. Categories are hard-deleted
one row at a time (nothing else references an EbookCategory by a NOT NULL
foreign key — Ebook.category_id is nullable, so deleting a category used
by a book just clears that book's category rather than deleting the book).
"""

from flask import render_template, redirect, url_for, flash
from flask_wtf import FlaskForm
from wtforms import StringField, TextAreaField, BooleanField, IntegerField
from wtforms.validators import DataRequired, Length, Optional, NumberRange

from app import db
from app.admin import admin_bp
from app.decorators import permission_required
from app.models import EbookCategory
from app.utils import sanitize_text
from app.ebook_categories import unique_category_slug, clear_ebook_categories_cache

DESCRIPTION_MAX = 500


class EbookCategoryForm(FlaskForm):
    name = StringField('Name', validators=[DataRequired(), Length(max=100)])
    slug = StringField('URL slug', validators=[Optional(), Length(max=100)])
    description = TextAreaField('Description', validators=[Optional(), Length(max=DESCRIPTION_MAX)])
    display_order = IntegerField('Display order', default=0,
                                 validators=[Optional(), NumberRange(min=0, max=9999)])
    is_active = BooleanField('Show on the public website', default=True)


def _ordered():
    return (EbookCategory.query
            .order_by(EbookCategory.display_order.asc(), EbookCategory.id.asc())
            .all())


def _apply_form(category, form, exclude_id=None):
    category.name = sanitize_text(form.name.data, single_line=True, max_length=100)
    category.slug = unique_category_slug(category.name, form.slug.data, exclude_id=exclude_id)
    category.description = sanitize_text(form.description.data, max_length=DESCRIPTION_MAX) or None
    category.display_order = form.display_order.data or 0
    category.is_active = bool(form.is_active.data)


def _render_form(form, category):
    return render_template('admin/ebook_category_form.html', form=form, category=category)


@admin_bp.route('/ebooks/categories')
@permission_required('ebooks')
def ebook_categories_list():
    return render_template('admin/ebook_categories_list.html', categories=_ordered())


@admin_bp.route('/ebooks/categories/add', methods=['GET', 'POST'])
@permission_required('ebooks')
def ebook_category_add():
    form = EbookCategoryForm()
    if not form.is_submitted():
        last = EbookCategory.query.order_by(EbookCategory.display_order.desc()).first()
        form.display_order.data = (last.display_order + 1) if last else 1
    if form.validate_on_submit():
        category = EbookCategory()
        _apply_form(category, form)
        if not category.name:
            flash('Enter a category name.', 'danger')
            return _render_form(form, None)
        db.session.add(category)
        db.session.commit()
        clear_ebook_categories_cache()
        flash(f'{category.name} added.', 'success')
        return redirect(url_for('admin.ebook_categories_list'))
    return _render_form(form, None)


@admin_bp.route('/ebooks/categories/<int:category_id>/edit', methods=['GET', 'POST'])
@permission_required('ebooks')
def ebook_category_edit(category_id):
    category = EbookCategory.query.get_or_404(category_id)
    form = EbookCategoryForm(obj=category)
    if form.validate_on_submit():
        _apply_form(category, form, exclude_id=category.id)
        if not category.name:
            db.session.rollback()
            flash('Enter a category name.', 'danger')
            return _render_form(form, category)
        db.session.commit()
        clear_ebook_categories_cache()
        from app.utils import get_ebooks_by_category
        from app import cache
        cache.delete_memoized(get_ebooks_by_category, category.slug)
        flash('Changes saved.', 'success')
        return redirect(url_for('admin.ebook_categories_list'))
    return _render_form(form, category)


@admin_bp.route('/ebooks/categories/<int:category_id>/delete', methods=['POST'])
@permission_required('ebooks')
def ebook_category_delete(category_id):
    category = EbookCategory.query.get_or_404(category_id)
    name = category.slug
    label = category.name
    # Ebook.category_id is nullable (ON DELETE is RESTRICT, not SET NULL, at
    # the DB level — see init_db.py's fk_ebooks_category), so every linked
    # book is explicitly uncategorized first; without this the delete below
    # would be rejected by the foreign key instead of clearing it.
    linked_books = category.ebooks.all()
    for book in linked_books:
        book.category_id = None
    db.session.delete(category)  # single row
    db.session.commit()
    book_count = len(linked_books)
    clear_ebook_categories_cache()
    from app.utils import get_ebooks_by_category
    from app import cache
    cache.delete_memoized(get_ebooks_by_category, name)
    if book_count:
        flash(f'{label} removed. {book_count} e-book(s) are now uncategorized — edit them to pick a new category.', 'warning')
    else:
        flash(f'{label} removed.', 'success')
    return redirect(url_for('admin.ebook_categories_list'))
