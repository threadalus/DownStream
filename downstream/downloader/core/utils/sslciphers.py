import ssl
from typing import Any

from requests.adapters import HTTPAdapter


class SSLCiphers(HTTPAdapter):
    """HTTP Adapter that sets the TLS cipher list and OpenSSL security level."""

    __attrs__ = [*HTTPAdapter.__attrs__, "_ssl_context"]

    def __init__(self, cipher_list: str | None = None, security_level: int = 0, *args: Any, **kwargs: Any) -> None:
        if cipher_list:
            if not isinstance(cipher_list, str):
                raise TypeError(f"Expected cipher_list to be a str, not {cipher_list!r}")
            if "@SECLEVEL" in cipher_list:
                raise ValueError("You must not specify the Security Level manually in the cipher list.")
        if not isinstance(security_level, int):
            raise TypeError(f"Expected security_level to be an int, not {security_level!r}")
        if security_level not in range(6):
            raise ValueError(f"The security_level must be a value between 0 and 5, not {security_level}")

        if not cipher_list:
            # cpython's default cipher list differs to Python-requests cipher list
            cipher_list = "DEFAULT"

        cipher_list += f":@SECLEVEL={security_level}"

        ctx = ssl.create_default_context()
        ctx.check_hostname = False  # For some reason this is needed to avoid a verification error
        ctx.set_ciphers(cipher_list)

        self._ssl_context = ctx
        super().__init__(*args, **kwargs)

    def init_poolmanager(self, *args: Any, **kwargs: Any) -> None:
        kwargs["ssl_context"] = self._ssl_context
        return super().init_poolmanager(*args, **kwargs)

    def proxy_manager_for(self, *args: Any, **kwargs: Any) -> Any:
        kwargs["ssl_context"] = self._ssl_context
        return super().proxy_manager_for(*args, **kwargs)
