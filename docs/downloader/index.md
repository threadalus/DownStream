# downstream

**downstream** is a modular archival tool for **movies, TV, and music**. It fetches
media from streaming manifests, handles the DRM, and muxes everything into clean,
well-tagged files, all driven from a single command-line tool, or served over a
REST API for automation.

It is a fork of [Devine](https://github.com/devine-dl/devine) with DASH, HLS, and
Smooth Streaming (ISM) parsing, both **Widevine** and **PlayReady** DRM, and a
built-in HTTP server.

!!! warning "Use responsibly"
    The [GPL-3.0](https://github.com/threadalus/DownStream/blob/main/LICENSE) licence covers downstream.
    Do not use it for content you do not have the rights to. Keep the core free and
    open, keep your own services private, and be kind.

## What it does

DownStream ships 14 service adapters under `downstream/services`. You can also
write a service module ([Creating a Service](dev/creating-a-service.md)). Point downstream
at a title and it will:

- Fetch the title metadata (movies, full series, seasons, episodes, albums, tracks).
- Parse the streaming manifest: **DASH**, **HLS**, or **Smooth Streaming (ISM)**.
- Select the tracks you asked for by resolution, codec, bitrate, range, language,
  and channel layout.
- Get the content keys through a **Widevine** or **PlayReady** CDM, with optional
  **key vaults** that let downstream reuse a content key instead of licensing it again.
- Decrypt, extract closed captions, repack, and **mux** the result into a Matroska
  (`.mkv`) file with correct language, forced, and default flags.
- Tag and name the output using configurable filename templates.

## Feature highlights

| Area | What you get |
|---|---|
| Media types | Movies, TV series/seasons/episodes, and music albums/tracks |
| Manifests | DASH, HLS, and Smooth Streaming (ISM) |
| DRM | Widevine and PlayReady, with ClearKey support |
| Video | AVC, HEVC, VC-1, VP8, VP9, AV1; SDR, HLG, HDR10, HDR10+, HDR Vivid, Dolby Vision, and Dolby Vision **hybrid** merging |
| Audio | AAC, AC-3, E-AC-3, AC-4, Opus, Vorbis, DTS, DTS-X, ALAC, FLAC, MP3; Dolby Atmos handling; per-channel-layout selection |
| Subtitles | SRT, WebVTT, ASS/SSA, TTML and more, with optional SDH stripping and format conversion |
| Key vaults | SQLite, MySQL, and HTTP/API vaults to store and share content keys |
| Proxies | Basic proxies plus Control D, NordVPN, ProtonVPN, Surfshark, Windscribe, ExpressVPN, Gluetun, and Hola providers |
| Services | 14 built-in adapters under `downstream/services`, plus a plugin API for extra modules |
| Automation | A REST API with a job queue, live progress, history, and [remote sessions](guide/remote-sessions.md) |

## Installation at a glance

A git clone with `uv` is the recommended way to install downstream.

=== "Linux (recommended)"

    ```shell
    git clone https://github.com/threadalus/DownStream.git
    cd DownStream
    uv sync --locked --python 3.13 --group dev --group test
    uv run downstream-dl setup
    uv run downstream-dl env check
    ```

=== "Advanced: uv tool"

    ```shell
    uv tool install git+https://github.com/threadalus/DownStream.git
    downstream-dl setup
    ```

    This installs downstream into the tool folder of `uv`, not a folder that you
    choose. `downstream-dl setup` then puts the tools, config, and data in your user
    data and config directories.

In a clone, run every command as `uv run downstream-dl ...`. The examples on this site use
the bare `downstream-dl` command.

!!! note "External tools"
    downstream shells out to FFmpeg, MKVToolNix, shaka-packager, Bento4, and
    `dovi_tool` for decryption, repacking, muxing, and Dolby Vision work.
    `downstream-dl setup` downloads them when a portable build exists for your system. See
    [Installation](getting-started/installation.md) for the full list and recommended versions.

## A first download

Every download is three parts: the `dl` command, a **service tag**, and the
service's title argument (a URL, ID, or slug).

```shell title="Download a 1080p title with English audio"
downstream-dl dl -q 1080 -l en EXAMPLE 81234567
```

The `dl` command carries all the quality, language, and output flags. The service
tag (`EXAMPLE` above) selects which streaming service to talk to, and downstream passes
the value after it to that service. See the [Quick Start](getting-started/quickstart.md)
to go from a fresh install to your first file.

## Where to go next

- **[Installation](getting-started/installation.md)**. Install downstream and the external tools it depends on.
- **[Quick Start](getting-started/quickstart.md)**. Configure `downstream.yaml` and do your first download.
- **[Downloading](guide/downloading.md)**. The full `dl` command guide: quality, codecs, languages, track selection, and output.
- **[Configuration](getting-started/configuration-file.md)**. Where `downstream.yaml` lives, the directory layout, and how to edit values. Full config key list in the [Configuration Reference](reference/configuration/index.md).
- **[Server Overview](dev/rest-api/index.md)**. Operate the `serve` HTTP server and drive downloads programmatically.

!!! tip "Getting help"
    Operate `downstream-dl --help` or `downstream-dl dl --help` at any time. The community
    [Discord](https://discord.gg/mHYyPaCbFK) is the fastest place to ask questions.
