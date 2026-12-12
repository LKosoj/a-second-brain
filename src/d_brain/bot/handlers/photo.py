"""Photo message handler."""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import cast

from aiogram import Bot, Router
from aiogram.types import Message, PhotoSize

from d_brain.bot.replies import answer_text
from d_brain.clock import to_owner
from d_brain.config import Settings, get_settings
from d_brain.services.image_analysis import ImageAnalysisService
from d_brain.services.link_summary import (
    LinkSummary,
    LinkSummaryService,
    format_link_summary_message,
)
from d_brain.services.localization import translate
from d_brain.services.secrets import scrub_secrets
from d_brain.services.session import SessionStore
from d_brain.services.source_links import (
    SourceInfo,
    build_telegram_source_info,
    format_source_markdown,
    forward_source_name,
)
from d_brain.services.storage import VaultStorage

router = Router(name="photo")
logger = logging.getLogger(__name__)
ALBUM_SETTLE_SECONDS = 1.0
# Upper bound on how long _flush_album waits for a media group's still-saving
# photos (code review): the AI analysis step in _save_photo has no timeout of
# its own, so a hung analysis call previously left _album_pending above zero
# forever, and the already-saved sibling photos in the same album were never
# flushed. Past this many seconds, flush whatever is already collected.
ALBUM_MAX_WAIT_SECONDS = 120.0
_album_lock = asyncio.Lock()
_album_items: dict[str, list[PhotoEntry]] = {}
_album_tasks: dict[str, asyncio.Task[None]] = {}
# Photos still being downloaded/analyzed for a media group, keyed by
# media_group_id -- see _flush_album for why this exists.
_album_pending: dict[str, int] = {}
# Albums sent to /do: run once with every saved photo after the grouped
# daily entry is written.
_album_requests: dict[str, Callable[[list[PhotoEntry]], Awaitable[None]]] = {}


@dataclass(slots=True)
class PhotoEntry:
    """Persisted photo payload ready for daily/session writes."""

    message_id: int
    timestamp: datetime
    relative_path: str
    caption: str | None
    analysis: dict[str, str] | None
    source: SourceInfo
    content_language: str
    youtube_urls: tuple[str, ...] = ()
    link_summaries: tuple[LinkSummary, ...] = ()
    entry_type: str = "[photo]"
    forwarded: bool = False
    # The caption as sent, before link enrichment: /do runs it as the request.
    raw_caption: str | None = None


def _build_photo_daily_content(
    relative_path: str,
    caption: str | None,
    analysis: Mapping[str, str] | None = None,
    source: SourceInfo | None = None,
    content_language: str = "ru",
) -> str:
    """Build daily note content for a saved photo."""
    parts = [f"![[{relative_path}]]"]

    source_block = format_source_markdown(source, language=content_language)
    if source_block:
        parts.extend(["", source_block])

    caption_text = (caption or "").strip()
    if caption_text:
        parts.extend(["", caption_text])

    description = ""
    ocr_text = ""
    if analysis:
        description = (analysis.get("description") or "").strip()
        ocr_text = (analysis.get("ocr_text") or "").strip()

    if description:
        parts.extend(
            ["", f"{translate(content_language, 'ai_description')}:", description]
        )

    if ocr_text:
        parts.extend(
            ["", f"{translate(content_language, 'ocr')}:", "```text", ocr_text, "```"]
        )

    return "\n".join(parts)


def _build_album_daily_content(items: list[PhotoEntry]) -> str:
    """Build one grouped daily entry for a Telegram photo album."""
    parts: list[str] = []
    captions = {(item.caption or "").strip() for item in items} - {""}
    group_caption = next(iter(captions)) if len(captions) == 1 else ""
    if group_caption:
        parts.append(group_caption)

    for index, item in enumerate(items, start=1):
        if parts:
            parts.append("")
        parts.append(f"### Фото {index}")
        parts.append(
            _build_photo_daily_content(
                item.relative_path,
                item.caption if len(captions) > 1 else None,
                item.analysis,
                item.source,
                item.content_language,
            )
        )

    return "\n".join(parts)


async def _analyze_photo(
    settings: Settings,
    relative_path: str,
) -> dict[str, str] | None:
    analyzer = ImageAnalysisService(
        settings.vault_path,
        settings.ai_cli,
        settings.content_language,
    )
    analysis = await asyncio.to_thread(analyzer.analyze, relative_path)
    if not analysis:
        return analysis
    # OCR text is whatever was visible on the picture -- a screenshot with a
    # token in it would otherwise land in daily/ and .session/ verbatim.
    for key in ("description", "ocr_text"):
        scrubbed, scrub_count = scrub_secrets(analysis.get(key) or "")
        if scrub_count:
            analysis[key] = scrubbed
            logger.info(
                "scrub_secrets: %d replacement(s) in %s",
                scrub_count,
                f"photo-analysis:{relative_path}:{key}",
            )
    return analysis


async def _save_photo(
    message: Message,
    bot: Bot,
) -> PhotoEntry:
    """Download, save, and analyze one Telegram photo."""
    settings = get_settings()
    storage = VaultStorage(settings.vault_path, settings.content_language)

    photo = cast(list[PhotoSize], message.photo)[-1]
    # Timeouts mirror do.py's voice download (code review): without them, a
    # hung Telegram API call left this photo's _album_pending slot open
    # forever, so _flush_album never saw the group settle.
    file = await asyncio.wait_for(bot.get_file(photo.file_id), timeout=60)
    if not file.file_path:
        raise ValueError("Не удалось скачать фото.")

    file_bytes = await asyncio.wait_for(bot.download_file(file.file_path), timeout=120)
    if not file_bytes:
        raise ValueError("Не удалось скачать фото.")

    timestamp = to_owner(message.date)
    photo_bytes = file_bytes.read()

    extension = "jpg"
    if file.file_path and "." in file.file_path:
        extension = file.file_path.rsplit(".", 1)[-1]

    relative_path = await asyncio.to_thread(
        storage.save_attachment,
        photo_bytes,
        timestamp.date(),
        timestamp,
        extension,
        name_hint=str(message.message_id),
    )
    source = build_telegram_source_info(message, language=settings.content_language)

    analysis: dict[str, str] | None = None
    try:
        analysis = await _analyze_photo(settings, relative_path)
    except Exception:
        logger.exception("Photo analysis failed for %s", relative_path)

    caption = message.caption
    youtube_urls: tuple[str, ...] = ()
    link_summaries: tuple[LinkSummary, ...] = ()
    if caption:
        link_summary = LinkSummaryService(
            str(settings.vault_path),
            settings.ai_cli,
            settings.content_language,
            tavily_api_key=getattr(settings, "tavily_api_key", ""),
            jina_api_key=getattr(settings, "jina_api_key", ""),
            zai_api_key=getattr(settings, "zai_api_key", ""),
            proxy_url=getattr(settings, "proxy_url", ""),
        )
        result = await asyncio.to_thread(
            link_summary.enrich_text,
            caption,
            timestamp=timestamp,
            source=source,
            refresh_qmd=False,
        )
        caption, scrub_count = scrub_secrets(result.content)
        if scrub_count:
            logger.info(
                "scrub_secrets: %d replacement(s) in %s",
                scrub_count,
                f"photo:{message.message_id}",
            )
        youtube_urls = tuple(item.url for item in result.transcripts)
        link_summaries = tuple(result.summaries)

    # A forwarded photo is someone else's picture, not the owner's own
    # capture -- see TRUST_RANK / CONSEQUENTIAL_ACTION_TRUST_LEVELS in
    # compiled_briefings.py. photo.router is registered before
    # forward.router (bot/main.py), so it must make this check itself or a
    # forwarded photo would inherit the "[photo]" marker and be rated "own"
    # trust by _source_trust_level. Same fix already applied to document.py;
    # see forward_source_name for the shared helper.
    forwarded = message.forward_origin is not None
    entry_type = (
        f"[forward from: {forward_source_name(message)}]" if forwarded else "[photo]"
    )

    return PhotoEntry(
        message_id=message.message_id,
        timestamp=timestamp,
        relative_path=relative_path,
        caption=caption,
        analysis=analysis,
        source=source,
        content_language=settings.content_language,
        youtube_urls=youtube_urls,
        link_summaries=link_summaries,
        entry_type=entry_type,
        forwarded=forwarded,
        raw_caption=message.caption,
    )


def _log_photo_session(message: Message, entry: PhotoEntry) -> None:
    """Append photo metadata to session storage."""
    settings = get_settings()
    user_id = message.from_user.id if message.from_user else 0
    try:
        session = SessionStore(settings.vault_path)
        session.append(
            user_id,
            "photo",
            path=entry.relative_path,
            caption=entry.caption,
            description=(entry.analysis or {}).get("description", ""),
            ocr_text=(entry.analysis or {}).get("ocr_text", ""),
            youtube_urls=list(entry.youtube_urls),
            msg_id=entry.message_id,
            media_group_id=message.media_group_id or "",
            source_ref=entry.source.ref,
            source_url=entry.source.url,
            forwarded=entry.forwarded,
        )
    except Exception:
        logger.exception("Failed to log photo to session")


async def _flush_album(
    media_group_id: str,
    reply_message: Message,
    storage: VaultStorage,
) -> None:
    """Flush one collected album into daily as a grouped entry.

    A new photo registers itself in ``_album_pending`` on arrival, before its
    slow AI analysis runs (see handle_photo) -- membership in the album no
    longer waits on that analysis. This settle wait is therefore restarted
    only by a genuinely new arrival (handle_photo cancels and recreates this
    task each time). If it wakes up and a sibling photo from the same group
    is still being analyzed, that is not a new arrival, so it keeps waiting
    for _album_pending to drain instead of flushing a partial album -- but
    only up to ALBUM_MAX_WAIT_SECONDS (code review): the AI analysis step has
    no timeout of its own, so a hung analysis must not block the
    already-saved photos in this group from ever being flushed.
    """
    deadline = time.monotonic() + ALBUM_MAX_WAIT_SECONDS
    try:
        while True:
            await asyncio.sleep(ALBUM_SETTLE_SECONDS)
            async with _album_lock:
                pending = _album_pending.get(media_group_id, 0)
                if pending > 0 and time.monotonic() < deadline:
                    continue
                if pending > 0:
                    logger.warning(
                        "Album %s: %d photo(s) still saving after %.0fs, "
                        "flushing the %d already-saved photo(s) without them",
                        media_group_id,
                        pending,
                        ALBUM_MAX_WAIT_SECONDS,
                        len(_album_items.get(media_group_id, [])),
                    )
                items = sorted(
                    _album_items.pop(media_group_id, []),
                    key=lambda item: item.message_id,
                )
                _album_pending.pop(media_group_id, None)
                _album_tasks.pop(media_group_id, None)
                break
    except asyncio.CancelledError:
        return

    if not items:
        _album_requests.pop(media_group_id, None)
        return

    on_saved = None
    async with _album_lock:
        try:
            content = _build_album_daily_content(items)
            # Fail closed: if any photo in the album was forwarded, mark
            # the whole grouped entry forwarded rather than letting one
            # owned photo's marker vouch for the rest (see the "own"
            # trust-bypass comment in _save_photo).
            entry_type = next(
                (item.entry_type for item in items if item.forwarded),
                items[0].entry_type,
            )
            await asyncio.to_thread(
                storage.append_to_daily,
                content,
                items[0].timestamp,
                entry_type,
            )
            captions = [(item.caption or "").strip() for item in items]
            nonempty_captions = [caption for caption in captions if caption]
            caption_count = (
                1 if len(set(nonempty_captions)) == 1 else len(nonempty_captions)
            )
            reply = f"📷 ✓ Сохранено {len(items)} фото, подписей: {caption_count}"
            link_summaries = [
                summary
                for item in items
                for summary in item.link_summaries
            ]
            link_summary_message = format_link_summary_message(
                link_summaries,
                language=items[0].content_language,
                youtube_urls={url for item in items for url in item.youtube_urls},
            )
            if link_summary_message:
                reply += "\n\n" + link_summary_message
            on_saved = _album_requests.pop(media_group_id, None)
            # Guarded like the single-photo path (code review): the grouped
            # daily entry is already written, so a failure to *show* the
            # confirmation is not a failure to save the album -- reported as
            # "❌ Ошибка сохранения альбома", it told the owner an album that
            # is on disk had been lost.
            try:
                await answer_text(reply_message, reply, parse_mode=None)
            except Exception:
                logger.exception(
                    "Failed to deliver album confirmation for %s", media_group_id
                )
        except Exception:
            logger.exception(
                "Failed to flush album %s (%d photos)",
                media_group_id,
                len(items),
            )
            # The owner is told below; this album's /do request is dropped.
            # Only here: after a successful flush the request is already taken,
            # and a pop would hit a newer registration for a late photo.
            _album_requests.pop(media_group_id, None)
            try:
                await answer_text(
                    reply_message,
                    f"❌ Ошибка сохранения альбома ({len(items)} фото)",
                    parse_mode=None,
                )
            except Exception:
                # Logged like the confirmation above and like the other
                # capture handlers' last-resort sends (code review): there is
                # nothing left to tell the owner with, but a bare ``pass``
                # also erased the only trace that the failure report itself
                # never arrived.
                logger.exception(
                    "Failed to deliver album failure report for %s", media_group_id
                )
        finally:
            _album_tasks.pop(media_group_id, None)

    # Outside the lock: a /do request runs for minutes, and other albums must
    # keep flushing meanwhile.
    if on_saved is not None:
        try:
            await on_saved(items)
        except Exception:
            logger.exception("/do request for album %s failed", media_group_id)


async def _append_photo_daily(storage: VaultStorage, entry: PhotoEntry) -> None:
    content = _build_photo_daily_content(
        entry.relative_path,
        entry.caption,
        entry.analysis,
        entry.source,
        entry.content_language,
    )
    await asyncio.to_thread(
        storage.append_to_daily,
        content,
        entry.timestamp,
        entry.entry_type,
    )


async def save_single_photo(message: Message, bot: Bot) -> PhotoEntry:
    """Save one photo like a plain capture (attachment, session, daily).

    Used by /do, which then runs the caption as a request on the saved file.
    An album is not grouped here: only this photo is saved.
    """
    settings = get_settings()
    storage = VaultStorage(settings.vault_path, settings.content_language)
    entry = await _save_photo(message, bot)
    _log_photo_session(message, entry)
    await _append_photo_daily(storage, entry)
    return entry


async def save_album_for_request(
    message: Message,
    bot: Bot,
    on_saved: Callable[[list[PhotoEntry]], Awaitable[None]],
) -> None:
    """Save one album photo for /do; ``on_saved`` gets the whole album.

    The rest of the album may arrive here or through handle_photo: both join
    the same media group, and the first registered request wins.
    """
    _album_requests.setdefault(cast(str, message.media_group_id), on_saved)
    await handle_photo(message, bot)


@router.message(lambda m: m.photo is not None)
async def handle_photo(message: Message, bot: Bot) -> None:
    """Handle photo messages."""
    if not message.photo or not message.from_user:
        return

    settings = get_settings()
    storage = VaultStorage(settings.vault_path, settings.content_language)
    media_group_id = message.media_group_id

    pending = None
    if not media_group_id:
        from d_brain.bot.handlers.text import PendingCapture, pending_captures

        key = (message.chat.id, message.message_id)
        pending = PendingCapture(done=asyncio.Event())
        pending_captures[key] = pending

    if media_group_id:
        # Register this photo's arrival -- and (re)start the settle timer --
        # before the slow _save_photo() analysis runs below, not after. AI
        # analysis alone can take anywhere from 0.05s to 30s per photo, so
        # gating album membership on when it *finishes* let photos in the
        # same media_group_id miss each other's settle window and each get
        # flushed as their own single-photo entry. _album_pending tracks
        # photos that have arrived but not yet finished saving; _flush_album
        # waits for it to drain before writing the grouped entry.
        async with _album_lock:
            _album_pending[media_group_id] = _album_pending.get(media_group_id, 0) + 1
            existing_task = _album_tasks.get(media_group_id)
            if existing_task is not None:
                existing_task.cancel()
            _album_tasks[media_group_id] = asyncio.create_task(
                _flush_album(media_group_id, message, storage)
            )

    entry = None
    try:
        entry = await _save_photo(message, bot)
        _log_photo_session(message, entry)

        if media_group_id:
            async with _album_lock:
                _album_items.setdefault(media_group_id, []).append(entry)
                if media_group_id not in _album_tasks:
                    # The group's flush task already fired and cleared
                    # _album_items/_album_pending/_album_tasks for it before
                    # this photo's _save_photo finished (code review): past
                    # ALBUM_MAX_WAIT_SECONDS, _flush_album flushes and forgets
                    # the group entirely, so a late arrival landing after that
                    # had no task left to ever drain it. Start a fresh one so
                    # this photo still reaches daily, as its own belated entry.
                    logger.warning(
                        "Photo %s arrived in album %s after it was already "
                        "flushed; flushing it separately",
                        entry.relative_path,
                        media_group_id,
                    )
                    _album_tasks[media_group_id] = asyncio.create_task(
                        _flush_album(media_group_id, message, storage)
                    )
            logger.info(
                "Photo queued in album %s: %s",
                media_group_id,
                entry.relative_path,
            )
            return

        await _append_photo_daily(storage, entry)

        reply = (
            "📷 ✓ Фото с подписью сохранено в дневник" if entry.caption
            else "📷 ✓ Фото без подписи сохранено в дневник"
        )
        try:
            link_summary_message = format_link_summary_message(
                list(entry.link_summaries),
                language=entry.content_language,
                youtube_urls=set(entry.youtube_urls),
            )
            if link_summary_message:
                reply += "\n\n" + link_summary_message
        except Exception:
            logger.exception("Failed to format photo link summary")

        # Guarded on its own so it cannot reach the handler below (code
        # review): the attachment and the daily entry are already written, so
        # a failure to *show* the confirmation is not a failure to save the
        # photo -- reported as "Ошибка: ...", it told the owner an already
        # archived photo had been lost.
        try:
            await answer_text(message, reply, parse_mode=None)
        except Exception:
            logger.exception("Failed to deliver photo confirmation")
        logger.info("Photo saved: %s", entry.relative_path)

    except Exception:
        logger.exception("Error processing photo")
        await answer_text(
            message,
            ("Фото сохранено, но не удалось записать его в дневник."
             if entry is not None and not media_group_id
             else "Не удалось подтвердить сохранение фото, подробности в логе."),
            parse_mode=None,
        )
    finally:
        if pending is not None:
            pending.done.set()
            pending_captures.pop(key, None)
        # Release this photo's slot in _album_pending exactly once, whether
        # the save succeeded or failed (code review): decrementing in both
        # the success branch above and the except branch double-counted it
        # whenever something after the success decrement still raised (e.g.
        # the logger.info call below it), under-flushing _album_pending and
        # risking a premature flush of a still-incomplete album. A failed
        # save must still release its slot -- otherwise the sibling photos
        # that did save wait for it forever and the album is never flushed.
        if media_group_id:
            async with _album_lock:
                if media_group_id in _album_pending:
                    _album_pending[media_group_id] -= 1
