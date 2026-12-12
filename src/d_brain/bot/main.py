"""Telegram bot initialization and polling."""

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand, TelegramObject

from d_brain.config import Settings

logger = logging.getLogger(__name__)


def create_bot(settings: Settings) -> Bot:
    """Create and configure the Telegram bot."""
    return Bot(
        token=settings.telegram_bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.MARKDOWN_V2),
    )


def create_dispatcher() -> Dispatcher:
    """Create and configure the dispatcher with routers."""
    from aiogram.dispatcher.event.bases import UNHANDLED
    from aiogram.fsm.context import FSMContext
    from aiogram.types import CallbackQuery, Message

    from d_brain import config
    from d_brain.bot import dashboard
    from d_brain.bot.handlers import (
        brief,
        commands,
        do,
        document,
        edit,
        fallback,
        find,
        forward,
        menu,
        photo,
        process,
        reminders,
        tasks,
        text,
        voice,
        why,
    )
    from d_brain.bot.states import (
        WAIT_STATE_TTL_SECONDS,
        BriefCommandState,
        DoCommandState,
        FindCommandState,
        WhyCommandState,
        do_wait_expired,
        wait_deadline,
    )

    # Use memory storage for FSM (required for /do command state)
    dp = Dispatcher(storage=MemoryStorage())
    command_filter = Command(*do._KNOWN_COMMANDS)
    wait_commands = {
        DoCommandState.waiting_for_input.state: "do",
        FindCommandState.waiting_for_input.state: "find",
        WhyCommandState.waiting_for_input.state: "why",
    }

    wait_modes = {
        DoCommandState.waiting_for_input.state: (
            "do_entered_at",
            "do_input",
            "Жду поручение: текст, голос, фото или файл.",
        ),
        FindCommandState.waiting_for_input.state: (
            "find_entered_at",
            "do_input",
            "Жду слова для поиска.",
        ),
        WhyCommandState.waiting_for_input.state: (
            "why_entered_at",
            "do_input",
            "Жду название или вопрос для /why.",
        ),
        BriefCommandState.waiting_for_query.state: (
            "brief_entered_at",
            "brief_input",
            "",
        ),
        menu.GoalEditState.waiting_for_text.state: (
            "goal_entered_at",
            "goal_input",
            "",
        ),
    }

    async def sync_waiting_menu(
        handler: MiddlewareHandler, event: TelegramObject, data: dict[str, Any]
    ) -> Any:
        state: FSMContext = data["state"]
        message = event.message if isinstance(event, CallbackQuery) else event
        if not isinstance(message, Message):
            return await handler(event, data)

        before = await state.get_state()
        prior = await state.get_data() if before else {}
        forwarded = isinstance(event, Message) and event.forward_origin is not None
        changing_command = False
        if before and isinstance(event, Message) and not forwarded:
            command = await command_filter(event, data["bot"])
            if isinstance(command, dict):
                changing_command = (
                    command["command"].command != wait_commands.get(before)
                )
        if before and (
            forwarded or changing_command
            or (
                before == DoCommandState.waiting_for_input.state
                and do_wait_expired(prior.get("do_entered_at"))
            )
        ):
            await state.clear()
            data["raw_state"] = None

        if forwarded:
            # Command filters also match captions. Keep forwarded content on
            # the normal media/capture routes, even during an active wait.
            for module in (voice, photo, document, forward):
                result = await module.router.propagate_event("message", message, **data)
                if result is not UNHANDLED:
                    break
        else:
            result = await handler(event, data)

        waiting = await state.get_state()
        if waiting not in wait_modes and before not in wait_modes:
            return result
        chat_id = message.chat.id
        user = (
            event.from_user if isinstance(event, CallbackQuery) else message.from_user
        )
        user_id = user.id if user else chat_id
        bot: Bot = data["bot"]
        vault_path = config.get_settings().vault_path
        session = dashboard.get_dashboard_session(chat_id, vault_path=vault_path)
        menu_id = session.dashboard_message_id
        if menu_id is None:
            return result

        async def home() -> None:
            await dashboard.render_home(
                bot,
                chat_id=chat_id,
                vault_path=vault_path,
                user_id=user_id,
                preferred_message_id=menu_id,
            )

        if waiting not in wait_modes:
            if session.current_screen in {"do_input", "brief_input", "goal_input"}:
                await home()
            return result

        key, screen, prompt = wait_modes[waiting]
        entered_at = (await state.get_data()).get(key)
        if not isinstance(entered_at, int | float) or (
            before == waiting and prior.get(key) == entered_at
        ):
            return result
        # Button handlers already draw their own prompt.
        if prompt and isinstance(event, Message):
            await dashboard.render_input(
                bot,
                chat_id=chat_id,
                message_id=menu_id,
                screen="do_input",
                back=f"wait:cancel:{(await state.get_data()).get('wait_cancel_token')}",
                text=f"{prompt} Для отмены нажми «Отменить» или отправь `-`.\n"
                f"Жду до {wait_deadline(entered_at)} по твоему времени.",
                vault_path=vault_path,
            )

        async def restore_when_expired() -> None:
            await asyncio.sleep(
                max(0, entered_at + WAIT_STATE_TTL_SECONDS - time.time())
            )
            if await state.get_state() != waiting:
                return
            if (await state.get_data()).get(key) != entered_at:
                return
            current = dashboard.get_dashboard_session(chat_id, vault_path=vault_path)
            if (
                current.dashboard_message_id != menu_id
                or current.current_screen != screen
            ):
                return
            await state.clear()
            try:
                await home()
            except Exception:
                logger.exception("Failed to restore expired dashboard menu")

        asyncio.create_task(restore_when_expired())
        return result

    dp.message.outer_middleware(sync_waiting_menu)
    dp.callback_query.outer_middleware(sync_waiting_menu)

    # Register routers - ORDER MATTERS
    dp.include_router(commands.router)
    dp.include_router(edit.router)  # /undo and edited_message; before text's catch-all
    dp.include_router(reminders.create_wait_router())
    dp.include_router(find.router)  # /find and its wait state; before do/why/brief
    dp.include_router(menu.router)
    dp.include_router(tasks.router)
    dp.include_router(process.router)
    dp.include_router(do.router)  # Before voice/text to catch FSM state
    dp.include_router(why.router)  # Before voice/text to catch FSM state
    dp.include_router(brief.router)  # Before voice/text to catch FSM state
    dp.include_router(voice.router)
    dp.include_router(photo.router)
    dp.include_router(document.router)
    dp.include_router(forward.router)
    dp.include_router(reminders.router)  # Before text.router (catch-all for text)
    dp.include_router(text.router)  # Before fallback.router
    dp.include_router(fallback.router)  # Must be last (unsupported-type stub)
    return dp


MiddlewareHandler = Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]]
MiddlewareType = Callable[
    [MiddlewareHandler, TelegramObject, dict[str, Any]],
    Awaitable[Any],
]


_USER_BEARING_UPDATE_FIELDS = (
    "message",
    "edited_message",
    "channel_post",
    "edited_channel_post",
    "callback_query",
    "inline_query",
    "chosen_inline_result",
    "shipping_query",
    "pre_checkout_query",
    "poll_answer",
    "my_chat_member",
    "chat_member",
    "chat_join_request",
)


def create_auth_middleware(settings: Settings) -> MiddlewareType:
    """Create middleware to check user authorization."""

    async def auth_middleware(
        handler: MiddlewareHandler,
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = None
        for field in _USER_BEARING_UPDATE_FIELDS:
            sub_event = getattr(event, field, None)
            if sub_event is None:
                continue
            user = getattr(sub_event, "from_user", None)
            if user is not None:
                break

        if user is None:
            logger.warning("Access denied: update has no user context")
            return None

        if user.id != settings.owner_telegram_id:
            logger.warning("Unauthorized access attempt from user %s", user.id)
            return None

        # The owner may also sit in groups with the bot; the bot is personal,
        # so only private chats are served. A callback carries its chat on
        # the message the button is attached to.
        chat = getattr(sub_event, "chat", None) or getattr(
            getattr(sub_event, "message", None), "chat", None
        )
        chat_type = getattr(chat, "type", None)
        chat_type = getattr(chat_type, "value", chat_type)
        if chat_type is not None and chat_type != "private":
            logger.info(
                "Ignoring update from non-private chat %s (type=%s)",
                getattr(chat, "id", None),
                chat_type,
            )
            return None

        return await handler(event, data)

    return auth_middleware


async def configure_bot_commands(bot: Bot) -> None:
    """Register the visible Telegram command menu."""
    await bot.set_my_commands(
        [
            BotCommand(command="start", description="показать справку"),
            BotCommand(command="menu", description="открыть меню"),
            BotCommand(command="do", description="произвольный запрос"),
            BotCommand(command="undo", description="отменить последнюю запись"),
            BotCommand(command="reminders", description="список напоминаний"),
            BotCommand(command="why", description="почему страница так говорит"),
            BotCommand(command="find", description="поиск по заметкам"),
            BotCommand(command="help", description="справка"),
            BotCommand(command="stats", description="статистика"),
            BotCommand(command="files", description="файлы vault"),
            BotCommand(command="process", description="быстрый preview"),
            BotCommand(command="process_full", description="полная обработка"),
        ]
    )


async def run_bot(settings: Settings) -> None:
    """Run the bot with polling."""
    from d_brain.bot.handlers.reminders import run_reminder_ticker
    from d_brain.services import claude_tmux

    bot = create_bot(settings)
    dp = create_dispatcher()

    # Single-user bot: every update must come from the configured owner.
    dp.update.middleware(create_auth_middleware(settings))
    await configure_bot_commands(bot)
    # A crashed or SIGKILLed predecessor leaves its detached tmux servers running.
    # Housekeeping only: a failure here must not keep the bot from starting.
    try:
        await asyncio.to_thread(claude_tmux.cleanup_orphan_sessions)
    except Exception:
        logger.exception("Orphan tmux session cleanup failed")

    reminder_ticker_task = asyncio.create_task(
        run_reminder_ticker(bot, settings.vault_path)
    )

    logger.info("Starting bot polling...")
    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        await asyncio.to_thread(claude_tmux.shutdown_tmux_sessions)
        reminder_ticker_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await reminder_ticker_task
        await bot.session.close()
