"""Exercise the downloader settings handlers' file write and asynchronous reload."""

from pathlib import Path


async def save_downloader_yaml(path: Path, old: str, new: str, *, engine) -> dict:
    from downstream.web import web

    write_path, broken_before = web._write_downloader_yaml_file(path, old, new)
    outcome = await web._reload_config_async(engine, write_path)
    return web._build_yaml_save_response(write_path, new, outcome, broken_before=broken_before)
