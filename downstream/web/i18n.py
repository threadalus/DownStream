"""Notification texts the server sends. The page is English only, so these return the input."""


def languages() -> list[str]:
    return ["en"]


def tr(text: str, lang: str) -> str:
    return text


def tr_lines(text: str, lang: str) -> str:
    return text
