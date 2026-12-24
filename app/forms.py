from datetime import date, timedelta

from flask_wtf import FlaskForm
from flask_wtf.file import FileField, FileAllowed, FileRequired, FileSize
from wtforms import (
    StringField, PasswordField, TextAreaField, DecimalField,
    DateField, BooleanField, SelectField, RadioField, HiddenField
)
from wtforms.validators import DataRequired, Email, Length, EqualTo, Optional, NumberRange, ValidationError

from app.site_settings import normalize_phone
from app.utils import is_youtube_url, is_facebook_url


def phone_number_validator(form, field):
    """Required, valid-looking phone number: same normalizer used to send
    SMS (app.site_settings.normalize_phone), so a number that fails here
    could never be texted anyway. Shared by any form collecting a phone
    number to send an SMS to (e.g. MarriedCoupleForm)."""
    if not field.data or not normalize_phone(field.data):
        raise ValidationError('Enter a valid phone number, e.g. 050 111 6130 or +233 50 111 6130.')


def wedding_date_validator(form, field):
    """Required wedding date: not in the future, not absurdly old (>120
    years ago), same bounds as date_of_birth_validator, just phrased for
    a wedding."""
    if not field.data:
        return
    today = date.today()
    if field.data > today:
        raise ValidationError('Wedding date cannot be in the future.')
    if field.data < today - timedelta(days=120 * 365):
        raise ValidationError('Please enter a realistic wedding date.')


def youtube_url_validator(form, field):
    """Only allow youtube.com/youtu.be URLs: this value is embedded
    directly in an <iframe src> on the public site."""
    if field.data and not is_youtube_url(field.data):
        raise ValidationError('Must be a valid YouTube URL (youtube.com or youtu.be).')


def date_of_birth_validator(form, field):
    """Optional date of birth: not in the future, not absurdly old
    (>120 years ago). Shared by the public registration form, the member
    profile-edit form and the admin member form."""
    if not field.data:
        return
    today = date.today()
    if field.data > today:
        raise ValidationError('Date of birth cannot be in the future.')
    if field.data < today - timedelta(days=120 * 365):
        raise ValidationError('Please enter a realistic date of birth.')


def facebook_url_validator(form, field):
    """Only allow facebook.com/fb.watch URLs: this value is embedded in
    Facebook's keyless video-plugin iframe on the public site."""
    if field.data and not is_facebook_url(field.data):
        raise ValidationError('Must be a valid Facebook URL (facebook.com).')


class AdminLoginForm(FlaskForm):
    email = StringField('Email', validators=[DataRequired(), Email()])
    password = PasswordField('Password', validators=[DataRequired()])


class AdminForgotPasswordForm(FlaskForm):
    email = StringField('Email', validators=[DataRequired(), Email()])


class AdminResetPasswordForm(FlaskForm):
    password = PasswordField('New Password', validators=[DataRequired(), Length(min=8)])
    confirm_password = PasswordField(
        'Confirm Password',
        validators=[DataRequired(), EqualTo('password', message='Passwords must match')]
    )


class AdminProfileForm(FlaskForm):
    avatar = FileField('Profile Photo', validators=[
        Optional(),
        FileAllowed(['jpg', 'jpeg', 'png', 'gif'], 'Images only (jpg, png, gif).'),
        FileSize(max_size=2 * 1024 * 1024, message='Image must be 2MB or smaller.')
    ])
    new_password = PasswordField(
        'New Password', validators=[Optional(), Length(min=8)],
        description='Leave blank to keep your current password.'
    )
    confirm_password = PasswordField(
        'Confirm New Password',
        validators=[Optional(), EqualTo('new_password', message='Passwords must match')]
    )


class AdminAccountManageForm(FlaskForm):
    """Developer-only: edit any admin/developer account (including
    resetting its password), not just your own."""
    username = StringField('Username', validators=[DataRequired(), Length(max=100)])
    email = StringField('Email', validators=[DataRequired(), Email()])
    avatar = FileField('Profile Photo', validators=[
        Optional(),
        FileAllowed(['jpg', 'jpeg', 'png', 'gif'], 'Images only (jpg, png, gif).'),
        FileSize(max_size=2 * 1024 * 1024, message='Image must be 2MB or smaller.')
    ])
    new_password = PasswordField(
        'New Password', validators=[Optional(), Length(min=8)],
        description='Leave blank to keep the current password.'
    )
    confirm_password = PasswordField(
        'Confirm New Password',
        validators=[Optional(), EqualTo('new_password', message='Passwords must match')]
    )


class MemberRegisterForm(FlaskForm):
    full_name = StringField('Full Name', validators=[DataRequired(), Length(max=255)])
    email = StringField('Email', validators=[DataRequired(), Email(check_deliverability=True)])
    phone = StringField('Phone', validators=[DataRequired(), phone_number_validator, Length(max=50)])
    # Optional for now; the full registration-field redesign is still
    # pending from the owner. Used later for the birthday SMS.
    date_of_birth = DateField('Date of Birth', validators=[Optional(), date_of_birth_validator])
    # Choices populated at request time from the published ministries list
    # (auth.py::register); value is the Ministry's slug, same convention
    # as the /volunteer form's 'ministry' field (api_bp.volunteer_form);
    # '' means "no preference yet" and maps to Member.ministry_id = NULL.
    ministry = SelectField('Ministry you would like to join', choices=[], default='', validators=[Optional()])
    password = PasswordField('Password', validators=[DataRequired(), Length(min=8)])
    confirm_password = PasswordField(
        'Confirm Password',
        validators=[DataRequired(), EqualTo('password', message='Passwords must match')]
    )


class MemberLoginForm(FlaskForm):
    email = StringField('Email', validators=[DataRequired(), Email()])
    password = PasswordField('Password', validators=[DataRequired()])


class MemberForgotPasswordForm(FlaskForm):
    email = StringField('Email', validators=[DataRequired(), Email()])


class MemberResetPasswordForm(FlaskForm):
    password = PasswordField('New Password', validators=[DataRequired(), Length(min=8)])
    confirm_password = PasswordField(
        'Confirm Password',
        validators=[DataRequired(), EqualTo('password', message='Passwords must match')]
    )


class MemberAvatarForm(FlaskForm):
    avatar = FileField('Profile Photo', validators=[
        Optional(),
        FileAllowed(['jpg', 'jpeg', 'png', 'gif'], 'Images only (jpg, png, gif).'),
        FileSize(max_size=2 * 1024 * 1024, message='Image must be 2MB or smaller.')
    ])


class MemberProfileForm(FlaskForm):
    """Lets an existing member add/update their own date of birth from
    their profile page (a separate form/submit from the avatar upload)."""
    date_of_birth = DateField('Date of Birth', validators=[Optional(), date_of_birth_validator])


class AdminMemberForm(FlaskForm):
    """Used by the admin dashboard to add/edit a member."""
    full_name = StringField('Full Name', validators=[DataRequired(), Length(max=255)])
    email = StringField('Email', validators=[DataRequired(), Email(check_deliverability=True)])
    phone = StringField('Phone', validators=[Optional(), Length(max=50)])
    date_of_birth = DateField('Date of Birth', validators=[Optional(), date_of_birth_validator])
    password = PasswordField(
        'Password',
        validators=[Optional(), Length(min=8)],
        description='Leave blank to keep the existing password when editing.'
    )
    is_active_member = BooleanField('Active', default=True)


class VideoSermonForm(FlaskForm):
    title = StringField('Title', validators=[DataRequired(), Length(max=255)])
    preacher = StringField('Preacher / Writer', validators=[DataRequired(), Length(max=255)])
    youtube_url = StringField('YouTube URL', validators=[DataRequired(), Length(max=500), youtube_url_validator])
    sermon_date = DateField('Date', validators=[DataRequired()])
    message = TextAreaField('Short Message', validators=[Optional()])


class AudioSermonForm(FlaskForm):
    title = StringField('Title', validators=[DataRequired(), Length(max=255)])
    preacher = StringField('Preacher / Writer', validators=[DataRequired(), Length(max=255)])
    sermon_date = DateField('Date', validators=[DataRequired()])
    message = TextAreaField('Short Message', validators=[Optional()])
    audio_file = FileField('Audio File', validators=[
        FileRequired(message='Please choose an audio file.'),
        FileAllowed(['mp3', 'mp4'], 'Audio files only (mp3).')
    ])


class AudioSermonEditForm(FlaskForm):
    """Same as AudioSermonForm, but the audio file is optional. Leave it
    blank to keep the existing upload and only change the other fields."""
    title = StringField('Title', validators=[DataRequired(), Length(max=255)])
    preacher = StringField('Preacher / Writer', validators=[DataRequired(), Length(max=255)])
    sermon_date = DateField('Date', validators=[DataRequired()])
    message = TextAreaField('Short Message', validators=[Optional()])
    audio_file = FileField('Replace Audio File', validators=[
        Optional(),
        FileAllowed(['mp3', 'mp4'], 'Audio files only (mp3).')
    ])


class DevotionForm(FlaskForm):
    title = StringField('Title', validators=[DataRequired(), Length(max=255)])
    quote = StringField('Quote', validators=[DataRequired(), Length(max=500)])
    quote_theme = StringField('Theme', validators=[DataRequired(), Length(max=500)])
    writer_name = StringField("Writer's Name", validators=[DataRequired(), Length(max=255)])
    reflection = TextAreaField('Reflection', validators=[DataRequired()])
    prayer_points = TextAreaField(
        'Prayer Points', validators=[Optional()],
        description='One prayer point per line. Each line becomes a bullet.'
    )
    declaration = TextAreaField('Declaration', validators=[DataRequired()])


class LiveStreamForm(FlaskForm):
    is_live = BooleanField('Go Live')
    platform = RadioField('Platform', choices=[('youtube', 'YouTube'), ('facebook', 'Facebook')],
                           validators=[DataRequired()], default='youtube')
    youtube_url = StringField('YouTube Live URL', validators=[Optional(), Length(max=500), youtube_url_validator])
    facebook_url = StringField('Facebook Live URL', validators=[Optional(), Length(max=500), facebook_url_validator])


class EbookForm(FlaskForm):
    title = StringField('Title', validators=[DataRequired(), Length(max=255)])
    author = StringField('Author', validators=[DataRequired(), Length(max=255)])
    # Choices are populated per-request in the route from the live
    # EbookCategory table (app/admin.py::ebook_add / ebook_edit), never
    # hardcoded, so an admin-added category shows up immediately.
    category_id = SelectField('Category', coerce=int, choices=[], validators=[DataRequired(message='Choose a category.')])
    summary = TextAreaField('Summary', validators=[Optional()])
    file = FileField(
        'PDF File', validators=[
            Optional(),
            FileAllowed(['pdf'], 'PDF files only.'),
            FileSize(max_size=10 * 1024 * 1024, message='PDF must be 10MB or smaller.')
        ],
        description='Only upload a file you have the rights to distribute. Leave blank to keep listing this title without a download.'
    )
    thumbnail = FileField(
        'Cover Thumbnail', validators=[
            Optional(),
            FileAllowed(['jpg', 'jpeg', 'png'], 'Images only (jpg, png).'),
            FileSize(max_size=2 * 1024 * 1024, message='Image must be 2MB or smaller.')
        ],
        description='A small cover image shown on the public reading list. Leave blank to show a plain placeholder.'
    )
    # Pricing: free by default (unchanged behavior for every existing
    # ebook). Unchecking is_free and leaving price blank is caught in the
    # route (same manual-validation convention as MinistryForm's
    # name/short_description check) rather than a WTForms cross-field rule.
    is_free = BooleanField('Free to download', default=True)
    price_ghs = DecimalField('Price (GHS)', validators=[Optional(), NumberRange(min=0.01, max=100000)],
                             description='Only used when "Free to download" is unchecked.')


class GivingInitForm(FlaskForm):
    """CSRF-protected JSON-friendly form used by /api/giving/init."""
    amount = DecimalField('Amount', validators=[DataRequired(), NumberRange(min=0.01)])
    giving_type = SelectField('Giving Type', choices=[
        ('tithe', 'Tithe'), ('offering', 'Offering'), ('missions', 'Missions'),
        ('building_fund', 'Building Fund'), ('other', 'Other')
    ], validators=[DataRequired()])
    donor_name = StringField('Full Name', validators=[DataRequired(), Length(max=255)])
    donor_email = StringField('Email', validators=[DataRequired(), Email()])
