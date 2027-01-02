from __future__ import annotations

import hashlib
import re
from typing import Any


class Credential:
    """Username (or Email) and Password Credential."""

    def __init__(self, username: str, password: str, extra: str | None = None) -> None:
        self.username = username
        self.password = password
        self.extra = extra
        self.sha1 = hashlib.sha1(self.dumps().encode()).hexdigest()

    def __bool__(self) -> bool:
        return bool(self.username) and bool(self.password)

    def __str__(self) -> str:
        return self.dumps()

    def __repr__(self) -> str:
        return "{name}({items})".format(
            name=self.__class__.__name__, items=", ".join([f"{k}={repr(v)}" for k, v in self.__dict__.items()])
        )

    def dumps(self) -> str:
        """Return credential data as a string."""
        return f"{self.username}:{self.password}" + (f":{self.extra}" if self.extra else "")

    @classmethod
    def from_config(cls, value: Any) -> Credential:
        """Load a credential from its config form: a ``username:password`` text or a list."""
        return cls(*value) if isinstance(value, list) else cls.loads(value)

    @classmethod
    def loads(cls, text: str) -> Credential:
        """Load a credential from ``username:password`` or ``username:password:extra`` text."""
        text = "".join([x.strip() for x in text.splitlines(keepends=False)]).strip()
        credential = re.fullmatch(r"^([^:]+?):([^:]+?)(?::(.+))?$", text)
        if credential:
            return cls(*credential.groups())
        raise ValueError("No credentials in text string, expected `username:password`")
