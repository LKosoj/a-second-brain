from datetime import datetime
from types import SimpleNamespace

from conftest import _write_vault_manifest

from d_brain.bot.handlers.fallback import capture_confirmation
from d_brain.bot.handlers.photo import PhotoEntry, _build_album_daily_content
from d_brain.services.source_links import SourceInfo
from d_brain.services.storage import VaultStorage


def test_album_keeps_distinct_captions_next_to_photos():
    def photo(number, caption):
        return PhotoEntry(
            number, datetime(2026, 12, 12), f"{number}.jpg", caption, None,
            SourceInfo(kind="telegram", ref=f"telegram:1:{number}"), "ru",
        )

    content = _build_album_daily_content(
        [photo(1, None), photo(2, "вторая"), photo(3, "третья")]
    )
    assert content.index("2.jpg") < content.index("вторая") < content.index("3.jpg")
    assert content.index("3.jpg") < content.index("третья")
    content = _build_album_daily_content([photo(1, "общая"), photo(2, "общая")])
    assert content.count("общая") == 1


def test_contact_confirmation_masks_short_and_long_numbers():
    contact = SimpleNamespace(first_name="Анна", last_name="", phone_number="123")
    message = SimpleNamespace(contact=contact, video=None)
    assert "123" not in capture_confirmation(message)
    contact.phone_number = "123456789"
    assert "6789" in capture_confirmation(message)
    assert "123456789" not in capture_confirmation(message)


def test_undo_album_preview_excludes_sources_and_ocr(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    _write_vault_manifest(vault)
    storage = VaultStorage(vault)
    stamp = datetime(2026, 12, 12, 12, 0)
    items = [
        PhotoEntry(
            1, stamp, "a.jpg", None,
            {"description": "Описание картинки", "ocr_text": "OCR текст"},
            SourceInfo(kind="telegram", ref="telegram:1:1"), "ru",
        ),
        PhotoEntry(
            2, stamp, "b.jpg", "Описание подписи", None,
            SourceInfo(kind="telegram", ref="telegram:1:2"), "ru",
        ),
        PhotoEntry(
            3, stamp, "c.jpg", "Другая подпись", None,
            SourceInfo(kind="telegram", ref="telegram:1:3"), "ru",
        ),
    ]
    storage.append_to_daily(
        _build_album_daily_content(items), stamp, "[photo]", refresh_qmd=False
    )
    summary = storage.last_undoable_entry(stamp.date())
    assert summary is not None
    assert summary.preview == "Фото: 3 — Описание подписи"
