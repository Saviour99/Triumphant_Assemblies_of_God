"""
One-off migration: seed EbookCategory rows ('Worship', 'Leadership',
'Books') and backfill Ebook.category_id from the old fixed `category`
string column. Run once after `python init_db.py` has created the new
columns/tables:

    triumphant/bin/python scripts/migrate_ebook_categories.py

Entirely additive/updates (per this project's data-safety rule: never a
destructive, whole-table rewrite) and idempotent via
app/ebook_categories.py::migrate_legacy_categories() — safe to run again
if it's ever unclear whether it already ran.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# config.py also calls this, but only once `create_app()` actually imports
# it — too late to read FLASK_ENV below. Load .env here first (same as
# init_db.py does at its own top) so this script picks the same
# environment (and MYSQL_DB) the running app uses.
from dotenv import load_dotenv  # noqa: E402
load_dotenv()

from app import create_app  # noqa: E402
from app.ebook_categories import migrate_legacy_categories  # noqa: E402


def main():
    app = create_app(os.getenv('FLASK_ENV', 'production'))
    with app.app_context():
        summary = migrate_legacy_categories()
    print(f"Categories created: {summary['categories_created']}")
    print(f"Ebooks linked to a category: {summary['ebooks_linked']}")


if __name__ == '__main__':
    main()
