"""Text message handler."""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from aiogram import Router
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message

from d_brain.bot.conversations import is_reply_to_bot, save_answer
from d_brain.bot.formatters import format_process_report, inline_artifact_image_paths
from d_brain.bot.handlers.do import process_request
from d_brain.bot.replies import answer_files, answer_rich_text, answer_text, edit_text
from d_brain.clock import to_owner
from d_brain.config import get_settings
from d_brain.services.entry_status import parse_daily_entry_statuses
from d_brain.services.link_summary import (
    LinkSummaryService,
    format_link_summary_message,
)
from d_brain.services.processor import (
    TEXT_INTENT_ACTION,
    TEXT_INTENT_QUESTION,
    CliProcessor,
)
from d_brain.services.secrets import scrub_secrets
from d_brain.services.session import SessionStore
from d_brain.services.source_links import build_telegram_source_info
from d_brain.services.storage import VaultStorage

router = Router(name="text")
logger = logging.getLogger(__name__)


def _text_status(step: str) -> str:
    """One compact status payload for text handling."""
    return f"⏳ {step}"


async def _safe_delete_status(status_message: Message | None) -> None:
    """Best-effort status deletion before the final reply."""
    if status_message is None:
        return
    try:
        await status_message.delete()
    except Exception:
        logger.warning("Failed to delete text status", exc_info=True)


async def _upsert_status_message(
    source_message: Message,
    status_message: Message | None,
    *,
    step: str,
) -> Message | None:
    """Edit the current status message or replace it if edit fails."""
    payload = _text_status(step)
    if status_message is not None:
        try:
            await edit_text(status_message, payload)
            return status_message
        except Exception:
            logger.warning("Failed to edit text status", exc_info=True)
            await _safe_delete_status(status_message)

    try:
        return await answer_text(source_message, payload)
    except Exception:
        logger.warning("Failed to send text status", exc_info=True)
        return None


async def _run_to_thread_with_status(
    source_message: Message,
    status_message: Message | None,
    func: Callable[..., Any],
    *,
    step: str,
    args: tuple[Any, ...] = (),
    kwargs: dict[str, Any] | None = None,
) -> tuple[Any, Message | None]:
    """Run one blocking step in a worker thread while keeping status updated."""
    runner_kwargs = kwargs or {}
    task = asyncio.create_task(asyncio.to_thread(func, *args, **runner_kwargs))
    elapsed = 0
    status_message = await _upsert_status_message(
        source_message,
        status_message,
        step=step,
    )
    while True:
        try:
            return (
                await asyncio.wait_for(asyncio.shield(task), timeout=30),
                status_message,
            )
        except TimeoutError:
            if task.done():
                break
        elapsed += 30
        status_message = await _upsert_status_message(
            source_message,
            status_message,
            step=f"{step} ({elapsed // 60}m {elapsed % 60}s)",
        )
    return await task, status_message


# Captures awaiting classification or link loading, keyed by Telegram message.
@dataclass
class PendingCapture:
    done: asyncio.Event
    latest: Message | None = None


pending_captures: dict[tuple[int, int], PendingCapture] = {}


@router.message(lambda m: m.text is not None and not m.text.startswith("/"))
async def handle_text(message: Message) -> None:
    if not message.from_user or is_reply_to_bot(message):
        await _handle_text(message)
        return
    key = (message.chat.id, message.message_id)
    pending = PendingCapture(done=asyncio.Event())
    pending_captures[key] = pending
    try:
        await _handle_text(message)
    finally:
        pending.done.set()
        pending_captures.pop(key, None)


async def _handle_text(message: Message) -> None:
    """Handle text messages (excluding commands)."""
    if not message.text or not message.from_user:
        return

    if is_reply_to_bot(message):
        await process_request(message, message.text, message.from_user.id)
        return

    settings = get_settings()
    processor = CliProcessor.from_settings(settings, owner_telegram_id=0)
    status_message = await _upsert_status_message(
        message,
        None,
        step="Читаю сообщение…",
    )

    # Wrapped like photo/voice/document (code review): this handler used to
    # catch nothing at all, so a failed routing call, enrichment or daily
    # write escaped into aiogram's dispatcher, which logs and returns. The
    # "⏳" status put up above is never taken down in that case, so the owner
    # was left watching a progress indicator for work that had already died,
    # with no error and no way to tell it apart from a slow run.
    try:
        intent, status_message = await _run_to_thread_with_status(
            message,
            status_message,
            processor.classify_text_intent,
            step="Читаю сообщение…",
            args=(message.text,),
        )
        if intent["intent"] == TEXT_INTENT_ACTION:
            await _safe_delete_status(status_message)
            await process_request(message, message.text, message.from_user.id)
            return
        if intent["intent"] == TEXT_INTENT_QUESTION:
            report, status_message = await _run_to_thread_with_status(
                message,
                status_message,
                processor.answer_question,
                step="Ищу ответ…",
                args=(message.text, message.from_user.id),
            )
            try:
                SessionStore(settings.vault_path).append(
                    message.from_user.id,
                    "question",
                    text=message.text,
                    intent_confidence=intent.get("confidence", ""),
                    intent_reason=intent.get("reason", ""),
                    workflow_name=intent.get("workflow", ""),
                    workflow_kind=intent.get("workflow_kind", ""),
                    msg_id=message.message_id,
                )
            except Exception:
                logger.exception("Failed to log question to session")
            formatted = (
                "Ответ на вопрос · Без записи в дневник\n\n"
                + format_process_report(report)
            )
            status_message = await _upsert_status_message(
                message,
                status_message,
                step="Отправляю ответ…",
            )
            await _safe_delete_status(status_message)
            final_sender = answer_text if "error" in report else answer_rich_text
            try:
                sent = await final_sender(message, formatted)
                if "error" not in report:
                    save_answer(
                        message,
                        sent,
                        settings.vault_path,
                        message.from_user.id,
                        message.text,
                        formatted,
                    )
            except Exception:
                logger.exception("Failed to send direct answer")
            artifact_paths = report.get("artifact_paths")
            if isinstance(artifact_paths, list):
                paths = [str(path) for path in artifact_paths]
                inline_paths = inline_artifact_image_paths(formatted, paths)
                try:
                    files = await answer_files(
                        message, [path for path in paths if path not in inline_paths]
                    )
                    if "error" not in report:
                        for sent_file in files:
                            save_answer(
                                message,
                                sent_file,
                                settings.vault_path,
                                message.from_user.id,
                                message.text,
                                formatted,
                            )
                except Exception:
                    logger.exception("Failed to send direct-answer artifacts")
            logger.info("Text message routed to direct answer")
            return

        storage = VaultStorage(settings.vault_path, settings.content_language)
        link_summary = LinkSummaryService(
            str(settings.vault_path),
            settings.ai_cli,
            settings.content_language,
            tavily_api_key=getattr(settings, "tavily_api_key", ""),
            jina_api_key=getattr(settings, "jina_api_key", ""),
            zai_api_key=getattr(settings, "zai_api_key", ""),
            proxy_url=getattr(settings, "proxy_url", ""),
        )
        timestamp = to_owner(message.date)
        source = build_telegram_source_info(
            message, language=settings.content_language
        )
        result, status_message = await _run_to_thread_with_status(
            message,
            status_message,
            link_summary.enrich_text,
            step="Сохраняю заметку…",
            args=(message.text,),
            kwargs={
                "timestamp": timestamp,
                "source": source,
                "refresh_qmd": False,
            },
        )
        content, scrub_count = scrub_secrets(result.content)
        if scrub_count:
            logger.info(
                "scrub_secrets: %d replacement(s) in %s",
                scrub_count,
                f"text:{message.from_user.id}",
            )
        _, status_message = await _run_to_thread_with_status(
            message,
            status_message,
            storage.append_to_daily,
            step="Сохраняю заметку…",
            args=(content, timestamp, "[text]"),
            kwargs={"source": source},
        )

        try:
            SessionStore(settings.vault_path).append(
                message.from_user.id,
                "text",
                text=content,
                youtube_urls=[item.url for item in result.transcripts],
                msg_id=message.message_id,
                source_ref=source.ref,
                source_url=source.url,
            )
        except Exception:
            logger.exception("Failed to log text capture to session")

        keyboard = None
        try:
            summary = await asyncio.to_thread(
                storage.last_undoable_entry, timestamp.date(), source_ref=source.ref
            )
            if summary is not None:
                keyboard = InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(
                        text="Отменить",
                        callback_data=f"undo:o:{timestamp:%Y%m%d}:{summary.digest}",
                    ),
                    InlineKeyboardButton(
                        text="Открыть дневник",
                        callback_data=f"menu:daily:{timestamp:%Y-%m-%d}",
                    ),
                ]])
        except Exception:
            logger.exception("Failed to prepare text capture actions")
        reply = f"✓ Текст сохранён в дневник в {timestamp:%H:%M}"
        try:
            daily = await asyncio.to_thread(
                storage.get_daily_file(timestamp.date()).read_text, encoding="utf-8"
            )
            count = sum(
                entry.entry_type != "d-brain"
                for entry in parse_daily_entry_statuses(daily)
            )
            reply += f"\nЗаписей за день: {count}"
        except Exception:
            logger.exception("Failed to count daily entries")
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

        await _safe_delete_status(status_message)
        # Guarded separately from the handler below (code review): the status
        # message has just been deleted and the entry is already saved, so an
        # unguarded failure here would be reported as a failed capture, and
        # told the owner an entry that is on disk had been lost.
        try:
            sent = await answer_text(
                message, reply, parse_mode=None, reply_markup=keyboard
            )
            save_answer(
                message, sent, settings.vault_path, message.from_user.id, content, reply
            )
        except Exception:
            logger.exception("Failed to deliver text capture confirmation")
        logger.info("Text message saved: %d chars", len(result.content))

    except Exception:
        logger.exception("Error processing text message")
        await _safe_delete_status(status_message)
        try:
            await answer_text(
                message,
                "Не удалось сохранить сообщение, подробности в логе.",
                parse_mode=None,
            )
        except Exception:
            logger.exception("Failed to deliver text failure report")


# Known commands are claimed by their own routers earlier in bot/main.py, so
# whatever starts with "/" and reaches this router is not a registered command.
# No intent classifier here: it could read "/srv тормозит" as an instruction
# and start a processing run, so the text is simply kept.
@router.message(lambda m: m.text is not None and m.text.startswith("/"))
async def handle_unknown_command(message: Message) -> None:
    """Save an unrecognized "/..." message to daily as plain text."""
    if not message.text or not message.from_user:
        return

    settings = get_settings()
    try:
        content, _ = scrub_secrets(message.text)
        source = build_telegram_source_info(
            message, language=settings.content_language
        )
        storage = VaultStorage(settings.vault_path, settings.content_language)
        await asyncio.to_thread(
            storage.append_to_daily,
            content,
            to_owner(message.date),
            "[text]",
            source=source,
        )
        try:
            SessionStore(settings.vault_path).append(
                message.from_user.id,
                "text",
                text=content,
                msg_id=message.message_id,
                source_ref=source.ref,
                source_url=source.url,
                unknown_command=True,
            )
        except Exception:
            logger.exception("Failed to log unknown command to session")
        try:
            await answer_text(
                message,
                "✓ Сохранено (команда не распознана, записано как текст)",
                parse_mode=None,
            )
        except Exception:
            logger.exception("Failed to deliver unknown command confirmation")
    except Exception:
        logger.exception("Error processing unknown command")
        try:
            await answer_text(
                message,
                "Не удалось сохранить сообщение, подробности в логе.",
                parse_mode=None,
            )
        except Exception:
            logger.exception("Failed to deliver unknown command failure report")
