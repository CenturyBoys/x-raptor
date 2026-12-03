from abc import ABC, abstractmethod
from collections.abc import AsyncIterator


class Antenna(ABC):
    @abstractmethod
    def subscribe(self, antenna_id: str) -> AsyncIterator[str]:
        """
        async generator that will yield message from the key's channel
        :param antenna_id: pubsub channel
        :return: str message async generator
        """

    @abstractmethod
    async def stop_listening(self) -> None:
        """
        stop listening messages
        :param antenna_id: pubsub channel
        :return:
        """

    @abstractmethod
    async def post(self, antenna_id: str, message: str) -> None:
        """
        async function that will publish a message to a key's channel
        :param antenna_id: pubsub channel
        :param message: message
        :return:
        """

    @abstractmethod
    async def is_alive(self, antenna_id: str) -> bool:
        """
        verify that antenna_id still alive
        :param antenna_id:
        :return:
        """

    @classmethod
    @abstractmethod
    def set_config(cls, config: dict) -> None:
        """
        set config map for this antenna
        :param config:
        :return:
        """


class ResumableAntenna(Antenna):
    """An Antenna that assigns an id to each message and can replay history.

    This enables client *resume*: a (re)subscriber passes the id of the last
    message it saw as ``since`` and receives every message produced after it,
    then continues live. Each yielded message is a ``(message_id, message)``
    pair; the server forwards ``message_id`` to the client as the response
    ``header["cursor"]`` so the client can resume from it later.
    """

    @abstractmethod
    def subscribe_resumable(
        self, antenna_id: str, since: str | None = None
    ) -> AsyncIterator[tuple[str, str]]:
        """Async generator yielding ``(message_id, message)`` for the channel.

        :param antenna_id: pubsub channel (stable across reconnects)
        :param since: last message id the client already received; when given,
            replay the messages produced after it before tailing live. ``None``
            delivers only messages produced after this subscription starts.
        """

    async def subscribe(self, antenna_id: str) -> AsyncIterator[str]:
        """Plain (id-less) subscription, for code that treats this as an Antenna.

        Delivers only messages produced after the subscription starts; use
        :meth:`subscribe_resumable` to get ids and replay.
        """
        async for _message_id, message in self.subscribe_resumable(antenna_id, None):
            yield message
