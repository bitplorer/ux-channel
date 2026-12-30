"""One action at a time for each key. The visitors in a line take turns, and the calls of one keep their order.

In one server process only.
"""

from __future__ import annotations

import asyncio
import threading
from concurrent.futures import Future
from contextvars import ContextVar, Token
from typing import Hashable, Optional


class TurnTimeout(TimeoutError):
    """The call did not get its turn, so its action has not started."""


class Turn:
    """The place of one call in the line for its key. The first one runs.

    A call from inside an action that has the key gets a Turn too, but no place: it runs at once under the
    place of that action, which is free only when both have ended.
    """

    def __init__(self, key: Hashable, action: str, who: Optional[str], under: Optional[Turn] = None) -> None:
        self.key, self.action, self.who = key, action, who
        self.place = self if under is None else under.place
        self.running = 1  # calls that end before the place is free
        self.round = 0
        self.granted: Future[None] = Future()
        self.over = False
        self.mark: Optional[Token] = None


# The turns of the actions around this code. A task that outlives its action still has the
# mark, so ``over`` counts as well.
_around: ContextVar[tuple[Turn, ...]] = ContextVar("ux_channel_turns", default=())


def held() -> list[Turn]:
    return [turn for turn in _around.get() if not turn.over]


class Turns:
    def __init__(self) -> None:
        self._lines: dict[Hashable, list[Turn]] = {}  # only keys with a call that runs or waits
        self._guard = threading.Lock()

    def join(self, key: Hashable, action: str, who: Optional[str] = None, most: Optional[int] = None) -> Turn:
        """A place at the end of the line, or under the action around this call if it has the key.

        Raises TurnTimeout if ``most`` calls of ``who`` wait already.
        """
        with self._guard:
            runs = self._lines.get(key, [None])[0]  # in this line: another Channel can have the same key
            around = next((turn for turn in held() if turn.place is runs), None)
            turn = Turn(key, action, who, around)
            if around is not None:
                turn.place.running += 1
                first = True
            else:
                line = self._lines.setdefault(key, [])
                if most is not None and sum(other.who == who for other in line[1:]) >= most:
                    raise TurnTimeout
                # One call of each visitor in a round, so nobody uses up the waiting time of the others.
                # Nobody joins the round that runs, so every round ends.
                before = [other.round for other in line if other is line[0] or other.who == who]
                turn.round = max(before, default=0) + 1
                line.insert(sum(other.round <= turn.round for other in line), turn)
                first = len(line) == 1
        if first:
            turn.granted.set_result(None)
        return turn

    def wait(self, turn: Turn, limit_s: float) -> None:
        """Block until it is this call's turn. Every way out of here but the return gives the place back."""
        try:
            turn.granted.result(max(0.0, limit_s))
        except TimeoutError:
            self.leave(turn)
            raise TurnTimeout from None
        except BaseException:
            self.leave(turn)
            raise
        turn.mark = _around.set((*held(), turn))

    async def wait_async(self, turn: Turn, limit_s: float) -> None:
        """``wait`` that holds no thread."""
        try:
            if not turn.granted.done():
                # Shielded: a cancel must not end the future that ``leave`` sets.
                await asyncio.wait_for(asyncio.shield(asyncio.wrap_future(turn.granted)), max(0.0, limit_s))
        except TimeoutError:
            self.leave(turn)
            raise TurnTimeout from None
        except BaseException:
            self.leave(turn)
            raise
        turn.mark = _around.set((*held(), turn))

    def leave(self, turn: Optional[Turn]) -> None:
        """End the turn, or give up the place. If it is free now, the next one runs. A second call does nothing."""
        if turn is None or turn.over:
            return
        following = None
        with self._guard:
            turn.over = True
            place = turn.place
            place.running -= 1
            if not place.running:
                line = self._lines[place.key]
                was_first = line[0] is place
                line.remove(place)
                if not line:
                    del self._lines[place.key]
                elif was_first:
                    following = line[0]
        if turn.mark is not None:
            _around.reset(turn.mark)
        if following is not None:
            following.granted.set_result(None)

    def runs(self, key: Hashable) -> str:
        """The action that has the key now, for the log."""
        with self._guard:
            line = self._lines.get(key)
            return line[0].action if line else ""