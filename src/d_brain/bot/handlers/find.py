"""Handler for /find - keyword search over vault notes (G6).

No model is called: the search is ``qmd search`` (BM25) and the answer lists
pages of five hits with a path, a snippet and a button that sends the file.
Modeled on ``bot/handlers/why.py`` (wait state, text-only input).
"""

import asyncio
import hashlib
import logging
import re
import secrets
from contextlib import suppress
from dataclasses import replace
from pathlib import Path
from typing import cast

from aiogram import Bot, F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from d_brain.bot.replies import answer_callback_once, answer_text, edit_text
from d_brain.bot.states import (
    FindCommandState,
    wait_cancel_button,
    wait_deadline,
    wait_expired,
    wait_started_at,
)
from d_brain.bot.voice_input import pick_voice_media
from d_brain.config import get_settings
from d_brain.services.file_browser import TELEGRAM_MAX_DOCUMENT_BYTES
from d_brain.services.vault_find import (
    FIND_QUERY_MAX_CHARS,
    FindHit,
    FindUnavailable,
    normalize_query,
    resolve_findable_file,
    search_in_vault,
)

router = Router(name="find")
logger = logging.getLogger(__name__)

_UNAVAILABLE_TEXT = "❌ Поиск сейчас недоступен (qmd не отвечает)."
# Characters that would turn a note's text into Markdown structure in a title.
_TITLE_MARKUP_RE = re.compile(r"[*_\[\]()~|#!]")


async def start_find_flow(message: Message, state: FSMContext) -> None:
    """Prompt the user for the next /find query."""
    entered_at = wait_started_at()
    token, keyboard = wait_cancel_button()
    await state.update_data(find_entered_at=entered_at, wait_cancel_token=token)
    await state.set_state(FindCommandState.waiting_for_input)
    await answer_text(
        message,
        "🔍 **Что искать в заметках?**\n\n"
        "Отправь текстом или голосом слова для поиска.\n"
        f"Жду до {wait_deadline(entered_at)} по твоему времени.\n"
        "Повтори `/find` или отправь `-`, чтобы отменить.",
        reply_markup=keyboard,
    )


@router.message(Command("find"))
async def cmd_find(message: Message, command: CommandObject, state: FSMContext) -> None:
    """Handle /find command."""
    current_state = await state.get_state()
    data = await state.get_data()

    # An expired wait counts as absent (same rule as /why).
    if (
        not command.args
        and current_state == FindCommandState.waiting_for_input.state
        and not wait_expired(data.get("find_entered_at"))
    ):
        await state.clear()
        await answer_text(message, "❌ **/find отменён**")
        return

    if command.args:
        await state.clear()
        await process_find_request(message, command.args, state)
        return

    await start_find_flow(message, state)


@router.message(FindCommandState.waiting_for_input)
async def handle_find_input(message: Message, state: FSMContext) -> None:
    """Handle the query after a bare /find (text or voice)."""
    data = await state.get_data()
    expired = wait_expired(data.get("find_entered_at"))
    text = (message.text or "").strip()

    # Non-forwarded voice while the wait is live is handed off to voice.py
    # with the FSM state intact so the transcript runs as the /find query.
    if (
        pick_voice_media(message) is not None
        and message.forward_origin is None
        and not expired
    ):
        raise SkipHandler

    # Anything else (photo, document, forward), late input and another command
    # leave the wait and go on to the next routers, so they are handled or
    # saved as usual instead of being used as a search query.
    if message.text is None or message.forward_origin is not None:
        await state.clear()
        raise SkipHandler
    if expired and text != "-":
        await state.clear()
        raise SkipHandler
    if text.startswith("/"):
        await state.clear()
        raise SkipHandler

    if text == "-":
        await state.clear()
        await answer_text(message, "❌ **/find отменён**")
        return

    await state.clear()
    await process_find_request(message, text, state)


def _results_token(rel_paths: list[str]) -> str:
    """Short fingerprint of one result list for ``callback_data``.

    FSM data holds a single result list; the token makes a button from an
    older answer fail as "stale" instead of opening a file of the newer one.
    """
    return hashlib.sha256("\n".join(rel_paths).encode("utf-8")).hexdigest()[:8]


def _safe_text(value: str) -> str:
    """Neutralize untrusted vault text before it goes into a reply.

    ``<``/``>`` would make ``answer_text`` read the whole reply as HTML, and
    backticks or backslashes would break the code spans around the value, and
    ``![x](attachments/...)`` would turn the reply into an HTML document with
    the image inlined.
    """
    cleaned = (
        value.replace("<", "‹")
        .replace(">", "›")
        .replace("`", "'")
        .replace("\\", "")
        .replace("![", "[")
    )
    return " ".join(cleaned.split())


def build_find_text(
    query: str, hits: list[FindHit], *, offset: int = 0, total: int | None = None
) -> str:
    count = len(hits) if total is None else total
    lines = [f"🔍 **Нашёл по запросу** `{_safe_text(query)}`: {count}"]
    for number, hit in enumerate(hits, start=offset + 1):
        title = " ".join(_TITLE_MARKUP_RE.sub("", _safe_text(hit.title)).split())
        lines.append("")
        lines.append(f"**{number}. {title or 'Без названия'}**")
        lines.append(f"`{_safe_text(hit.rel_path)}`")
        snippet = _safe_text(hit.snippet)
        if snippet:
            lines.append(f"```\n{snippet}\n```")
    return "\n".join(lines)


def build_find_keyboard(
    hits: list[FindHit], token: str, *, page: int = 0, total: int | None = None
) -> InlineKeyboardMarkup:
    """Build file buttons and navigation for one page."""
    offset = page * 5
    rows = [
        [InlineKeyboardButton(
            text=f"📄 {index + 1}. " + (
                " ".join(_TITLE_MARKUP_RE.sub("", _safe_text(hit.title)).split())
                or "Без названия"
            )[:40],
            callback_data=f"find:open:{token}:{index}",
        )]
        for index, hit in enumerate(hits, start=offset)
    ]
    navigation = []
    if page:
        navigation.append(InlineKeyboardButton(
            text="← Назад", callback_data=f"find:page:{token}:{page - 1}"
        ))
    if total is not None and offset + len(hits) < total:
        navigation.append(InlineKeyboardButton(
            text="Вперёд →", callback_data=f"find:page:{token}:{page + 1}"
        ))
    if navigation:
        rows.append(navigation)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _search_results(state: FSMContext) -> FSMContext:
    """Keep the last search separate from temporary input waits for this user."""
    return FSMContext(state.storage, replace(state.key, destiny="find_results"))


async def process_find_request(
    message: Message, raw_query: str, state: FSMContext
) -> None:
    """Validate one query, search, and reply."""
    query = normalize_query(raw_query)
    if not query:
        await answer_text(message, "Напиши, что искать: `/find слова для поиска`.")
        return
    if len(query) > FIND_QUERY_MAX_CHARS:
        await answer_text(
            message,
            f"Запрос слишком длинный (макс. {FIND_QUERY_MAX_CHARS} символов).",
        )
        return

    vault_path = Path(get_settings().vault_path)
    try:
        # qmd runs as a blocking subprocess; keep the event loop free.
        result = await asyncio.to_thread(search_in_vault, vault_path, query, limit=50)
        hits = list(result.hits)
    except FindUnavailable as error:
        logger.warning("/find unavailable for %r: %s", query, error)
        await answer_text(message, _UNAVAILABLE_TEXT)
        return
    except Exception:
        # The owner always gets an answer, as in the other command flows.
        logger.exception("/find failed for %r", query)
        await answer_text(message, _UNAVAILABLE_TEXT)
        return

    if not hits:
        await _search_results(state).clear()
        await answer_text(
            message, f"🤷 По запросу «{_safe_text(query)}» ничего не нашёл."
        )
        return

    rel_paths = [hit.rel_path for hit in hits]
    token = _results_token([*rel_paths, secrets.token_hex(8)])
    await _search_results(state).update_data(
        find_results=rel_paths, find_token=token, find_query=query,
        find_hits=[
            {"rel_path": h.rel_path, "title": h.title, "snippet": h.snippet}
            for h in hits
        ],
        find_partial=result.partial, find_limited=result.limited,
    )
    await answer_text(
        message,
        build_find_text(query, hits[:5], total=len(hits))
        + ("\n\nПоиск доступен только за сегодня и вчера." if result.partial else "")
        + ("\nПоказаны не все совпадения." if result.limited else ""),
        reply_markup=build_find_keyboard(hits[:5], token, total=len(hits)),
    )


@router.callback_query(F.data.startswith("find:page:"))
async def handle_find_page(query: CallbackQuery, state: FSMContext) -> None:
    """Show another page from the same search."""
    parts = (query.data or "").split(":", 3)
    data = await _search_results(state).get_data()
    try:
        token, page = parts[2], int(parts[3])
        raw_hits = data["find_hits"]
        if token != data.get("find_token") or page < 0 or page * 5 >= len(raw_hits):
            raise ValueError
        hits = [FindHit(**item) for item in raw_hits[page * 5 : page * 5 + 5]]
    except (IndexError, KeyError, TypeError, ValueError):
        await answer_callback_once(
            query, "Список устарел, повтори /find.", show_alert=True
        )
        return
    if query.message is None:
        await answer_callback_once(query)
        return
    text = build_find_text(
        data["find_query"], hits, offset=page * 5, total=len(raw_hits)
    )
    if data.get("find_partial"):
        text += "\n\nПоиск доступен только за сегодня и вчера."
    if data.get("find_limited"):
        text += "\nПоказаны не все совпадения."
    await edit_text(
        cast(Message, query.message), text,
        reply_markup=build_find_keyboard(
            hits, token, page=page, total=len(raw_hits)
        ),
    )
    await answer_callback_once(query)


@router.callback_query(F.data.startswith("find:open:"))
async def handle_find_open(query: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    """Send the file behind one numbered /find button."""
    message = query.message
    if message is None:
        await answer_callback_once(query)
        return

    parts = (query.data or "").split(":", 3)
    if len(parts) != 4:
        await answer_callback_once(
            query, "Список устарел, повтори /find.", show_alert=True
        )
        return
    _, _, token, raw_index = parts
    data = await _search_results(state).get_data()
    rel_paths = data.get("find_results")
    try:
        index = int(raw_index)
    except ValueError:
        index = -1
    if (
        not isinstance(rel_paths, list)
        or token != data.get("find_token")
        or not 0 <= index < len(rel_paths)
    ):
        await answer_callback_once(
            query, "Список устарел, повтори /find.", show_alert=True
        )
        return

    # Re-checked at open time: the file may be gone or swapped for a symlink
    # since the search.
    path = resolve_findable_file(get_settings().vault_path, str(rel_paths[index]))
    if path is None:
        await answer_callback_once(query, "Файл больше не доступен.", show_alert=True)
        return
    try:
        too_large = path.stat().st_size > TELEGRAM_MAX_DOCUMENT_BYTES
    except OSError:
        await answer_callback_once(query, "Файл больше не доступен.", show_alert=True)
        return
    if too_large:
        await answer_callback_once(
            query, "Файл слишком большой для отправки через Telegram.", show_alert=True
        )
        return

    with suppress(Exception):
        await bot.send_chat_action(message.chat.id, "upload_document")
    try:
        await bot.send_document(
            chat_id=message.chat.id,
            document=FSInputFile(path, filename=path.name),
        )
    except Exception:
        # Telegram errors are not OSError; the button must not hang.
        logger.exception("Failed to send /find file")
        await answer_callback_once(
            query, "Не удалось отправить файл.", show_alert=True
        )
        return
    await answer_callback_once(query)
