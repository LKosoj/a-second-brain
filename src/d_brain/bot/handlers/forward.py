"""Forwarded message handler."""

import asyncio
import logging

from aiogram import Router
from aiogram.types import Message

from d_brain.bot.handlers.fallback import (
    capture_confirmation,
    contact_entry,
    location_entry,
    video_metadata,
)
from d_brain.bot.replies import answer_text
from d_brain.clock import to_owner
from d_brain.config import get_settings
from d_brain.services.link_summary import (
    LinkSummaryService,
    format_link_summary_message,
)
from d_brain.services.qmd import QmdService
from d_brain.services.secrets import scrub_secrets
from d_brain.services.session import SessionStore
from d_brain.services.source_links import (
    build_telegram_source_info,
    forward_source_name,
)
from d_brain.services.storage import VaultStorage

router = Router(name="forward")
logger = logging.getLogger(__name__)
_background_tasks: set[asyncio.Task[None]] = set()


def _track_background_task(task: asyncio.Task[None]) -> None:
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


async def _refresh_qmd_in_background(vault_path) -> None:  # type: ignore[no-untyped-def]
    try:
        await asyncio.to_thread(QmdService(vault_path).refresh_after_searchable_write)
    except Exception as exc:
        logger.warning("Forward qmd refresh skipped: %s", exc)


@router.message(lambda m: m.forward_origin is not None)
async def handle_forward(message: Message) -> None:
    """Handle forwarded messages."""
    if not message.from_user:
        return

    settings = get_settings()
    storage = VaultStorage(settings.vault_path, settings.content_language)

    # Wrapped like photo/voice/document (code review): this handler used to
    # catch nothing at all, so a failed download, enrichment or daily write
    # escaped into aiogram's dispatcher, which logs and returns. The owner
    # forwarded a message and got back silence -- no confirmation and no
    # error -- with no way to tell a saved forward from a lost one.
    try:
        source = build_telegram_source_info(
            message, language=settings.content_language
        )
        timestamp = to_owner(message.date)

        # Determine and sanitize source name (shared with photo/voice/document
        # so this class of injection is fixed in one place, see
        # forward_source_name's docstring).
        source_name = forward_source_name(message)

        raw_text = message.text or message.caption or ""
        if getattr(message, "contact", None) is not None:
            raw_content = contact_entry(message)
        elif getattr(message, "location", None) or getattr(message, "venue", None):
            raw_content = location_entry(message)
        elif raw_text.strip():
            raw_content = raw_text
        elif getattr(message, "video", None) is not None:
            raw_content = video_metadata(message)
        else:
            media_kind = next(
                (
                    kind
                    for kind, present in (
                        ("animation", message.animation),
                        ("video_note", message.video_note),
                        ("voice", message.voice),
                        ("audio", message.audio),
                        ("photo", message.photo),
                        ("sticker", message.sticker),
                        ("document", message.document),
                    )
                    if present
                ),
                "media",
            )
            raw_content = f"[{media_kind}]"
        link_summary = LinkSummaryService(
            str(settings.vault_path),
            settings.ai_cli,
            settings.content_language,
            tavily_api_key=getattr(settings, "tavily_api_key", ""),
            jina_api_key=getattr(settings, "jina_api_key", ""),
            zai_api_key=getattr(settings, "zai_api_key", ""),
            proxy_url=getattr(settings, "proxy_url", ""),
        )
        if raw_text.strip():
            result = await asyncio.to_thread(
                link_summary.enrich_text,
                raw_content,
                timestamp=timestamp,
                source=source,
                refresh_qmd=False,
            )
        else:
            from d_brain.services.link_summary import LinkEnrichmentResult

            result = LinkEnrichmentResult(
                content=raw_content,
                transcripts=[],
                summaries=[],
                youtube_summaries=[],
            )
        enriched_content = result.content
        if getattr(message, "video", None) is not None and raw_text.strip():
            enriched_content += "\n\n" + video_metadata(message)
        content, scrub_count = scrub_secrets(enriched_content)
        if scrub_count:
            logger.info(
                "scrub_secrets: %d replacement(s) in %s",
                scrub_count,
                f"forward:{source_name}",
            )
        msg_type = f"[forward from: {source_name}]"
        await asyncio.to_thread(
            storage.append_to_daily,
            content,
            timestamp,
            msg_type,
            source=source,
            refresh_qmd=False,
        )

        try:
            # Log to session
            session = SessionStore(settings.vault_path)
            session.append(
                message.from_user.id,
                "forward",
                text=content,
                youtube_urls=[item.url for item in result.transcripts],
                source=source_name,
                msg_id=message.message_id,
                source_ref=source.ref,
                source_url=source.url,
            )

        except Exception:
            logger.exception("Failed to log forward to session")

        reply = f"{capture_confirmation(message)} (от {source_name})"
        if not raw_text.strip() and raw_content.startswith("["):
            reply = f"Сохранены только сведения об источнике (от {source_name})."
            if getattr(message, "poll", None) is not None:
                reply += " Вопрос и ответы опроса не сохранены."
            else:
                reply += " Само вложение не сохранено."
        try:
            link_summary_message = format_link_summary_message(
                result.summaries,
                language=settings.content_language,
                youtube_urls={item.url for item in result.youtube_summaries},
            )
            if link_summary_message:
                reply += "\n\n" + link_summary_message
        except Exception:
            logger.exception("Failed to format capture link summary")

        # Guarded separately from the handler above it (code review): the
        # daily entry and the link summaries are already on disk, so a
        # failure to *show* the confirmation is not a failure to save the
        # forward and must not be reported as one.
        try:
            await answer_text(message, reply, parse_mode=None)
        except Exception:
            logger.exception("Failed to deliver forward confirmation")
        try:
            _track_background_task(
                asyncio.create_task(_refresh_qmd_in_background(settings.vault_path))
            )
        except Exception:
            logger.exception("Failed to schedule forward index refresh")
        logger.info("Forwarded message saved from: %s", source_name)

    except Exception:
        logger.exception("Error processing forwarded message")
        try:
            await answer_text(
                message,
                "Не удалось сохранить пересланное сообщение, подробности в логе.",
                parse_mode=None,
            )
        except Exception:
            logger.exception("Failed to deliver forward failure report")
