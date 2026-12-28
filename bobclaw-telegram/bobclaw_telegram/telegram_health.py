"""Observe the existing PTB requests, including the actual long poll."""
import asyncio
from datetime import timedelta

from telegram.error import InvalidToken, TelegramError
from telegram.ext import ExtBot
from telegram.request import HTTPXRequest

from .messenger import CALL_SECONDS, failure, retry


def request():
    # PTB adds the getUpdates server wait to this request's read timeout.
    return HTTPXRequest(
        connect_timeout=CALL_SECONDS, read_timeout=CALL_SECONDS,
        write_timeout=CALL_SECONDS, pool_timeout=CALL_SECONDS, media_write_timeout=CALL_SECONDS,
    )


class ContactBot(ExtBot):
    __slots__ = ('contact',)

    def __init__(self, token, contact):
        super().__init__(token, request=request(), get_updates_request=request())
        object.__setattr__(self, 'contact', contact)

    async def _do_post(self, endpoint, *args, **kwargs):
        async def post():
            return await super(ContactBot, self)._do_post(endpoint, *args, **kwargs)

        try:
            if endpoint in {'getMe', 'deleteWebhook'} and not self.contact.ever_online:
                return await retry('Telegram startup ' + endpoint, post, window=None)
            return await post()
        except InvalidToken:
            self.contact.set('token_rejected')
            raise

    async def get_updates(self, *args, **kwargs):
        if self.contact.rejected:
            # PTB's final acknowledgement call during shutdown must not retry.
            raise InvalidToken('The bot token was rejected.')
        async def poll():
            try:
                return await super(ContactBot, self).get_updates(*args, **kwargs)
            except TelegramError:
                if not self.contact.rejected:
                    self.contact.set('connecting')
                raise

        try:
            if kwargs.get('timeout') in (0, timedelta(0)):
                updates = await poll()
            else:
                updates = await retry('Telegram polling', poll, window=None)
        except InvalidToken:
            self.contact.set('token_rejected')
            if kwargs.get('timeout') in (0, timedelta(0)):
                # The SDK's shutdown acknowledgement is awaited directly,
                # outside the cancellable polling loop. Let its cleanup catch
                # this refusal; main still exits 78 from the latched record.
                raise
            # PTB's retry loop otherwise dies in a background task and its
            # stop() re-raises before application shutdown can clean up. Park
            # this one action until the rejection watcher stops the updater;
            # no further request or retry can occur. Cancellation is owned by
            # the SDK's existing polling stop_event.
            await asyncio.Event().wait()
            raise
        except TelegramError as exc:
            if kwargs.get('timeout') in (0, timedelta(0)):
                failure('Telegram polling acknowledgement', exc)
            raise
        else:
            self.contact.set('online')
            return updates
