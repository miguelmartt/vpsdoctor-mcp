"""One-time codes, for the clients that can't ask the person themselves.

The first call to an action changes nothing and gets a code; only a second call with that code goes
ahead. A code works once, for a few minutes, and only for the action it was given for: the same
server, the same service or address. It makes the two steps real. It does not prove that a person
read the question: for that, use a client that supports elicitation and set VPS_CONFIRM=person.
"""

import secrets
import threading
import time

LIFETIME = 300  # seconds

Action = tuple[str, ...]


class CodeError(ValueError):
    """The code can't be used. The message says why."""


class Codes:
    def __init__(self) -> None:
        self._given: dict[str, tuple[Action, float]] = {}
        self._lock = threading.Lock()

    def give(self, action: Action) -> str:
        code = secrets.token_hex(4)
        now = time.monotonic()
        with self._lock:
            self._given = {c: g for c, g in self._given.items() if g[1] > now}
            self._given[code] = (action, now + LIFETIME)
        return code

    def use(self, code: str, action: Action) -> None:
        with self._lock:
            given = self._given.pop(code.strip().lower(), None)
            if given is None:
                # Guessing has a price: the codes waiting for this action are gone too.
                self._given = {c: g for c, g in self._given.items() if g[0] != action}
                raise CodeError("That confirmation code is wrong, or it has already been used.")
        if given[0] != action:
            raise CodeError("That confirmation code was given for a different action.")
        if given[1] <= time.monotonic():
            raise CodeError("That confirmation code has expired.")
