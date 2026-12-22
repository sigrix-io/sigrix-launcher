<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/sigrix-io/sigrix-launcher/main/.github/assets/logo-on-dark.svg">
    <img src="https://raw.githubusercontent.com/sigrix-io/sigrix-launcher/main/.github/assets/logo.svg" alt="sigrix-launcher" width="120">
  </picture>
</p>

# sigrix-launcher

[![PyPI](https://img.shields.io/pypi/v/sigrix-launcher)](https://pypi.org/project/sigrix-launcher/)
[![Python](https://img.shields.io/pypi/pyversions/sigrix-launcher)](https://pypi.org/project/sigrix-launcher/)
[![CI](https://github.com/sigrix-io/sigrix-launcher/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/sigrix-io/sigrix-launcher/actions/workflows/ci.yml)
[![Licence](https://img.shields.io/github/license/sigrix-io/sigrix-launcher)](https://github.com/sigrix-io/sigrix-launcher/blob/main/LICENSE)

Use what you bought on [Sigrix](https://sigrix.io) from the client you already use — Claude Code, Claude Desktop, Cursor, or any MCP client that starts a server over stdio. It has two commands:

- `run` starts one MCP server you bought;
- [`skills`](#your-skills) serves every skill you hold, as one MCP server.

Some Sigrix listings are delivered by Sigrix rather than installed from a public registry: the seller's server is a package only its buyers can download. `run` is what your client starts for one. On every start it:

1. asks Sigrix whether your token owns the listing;
2. downloads the seller's package and verifies it before anything is written;
3. installs it into an environment of its own, once per version;
4. starts the seller's server on its own stdio, so your client talks to the server directly.

It speaks [Postern](https://github.com/sigrix-io/postern), the open protocol for checking a purchase and fetching what was bought, through the client code of the runner every Sigrix bundle carries, [`sigrix-runtime`](https://github.com/sigrix-io/sigrix-runtime).

## Configure your client

The listing's page shows this with its identifier filled in, once you own it — copy it from there. `<seller>/<listing-id>` below is that identifier, and `YOUR_SIGRIX_TOKEN` is where your token goes.

**Claude Code**

```sh
claude mcp add modelwatch -e SIGRIX_TOKEN=YOUR_SIGRIX_TOKEN -- uvx sigrix-launcher run <seller>/<listing-id>
```

**Claude Desktop** (`claude_desktop_config.json`) and **Cursor** (`.cursor/mcp.json`)

```json
{
  "mcpServers": {
    "modelwatch": {
      "command": "uvx",
      "args": [
        "sigrix-launcher",
        "run",
        "<seller>/<listing-id>"
      ],
      "env": {
        "SIGRIX_TOKEN": "YOUR_SIGRIX_TOKEN"
      }
    }
  }
}
```

`uvx` comes with [uv](https://pypi.org/project/uv/). `pipx run sigrix-launcher run <seller>/<listing-id>` works as well. Python 3.11 or newer.

Arguments after the identifier are passed to the seller's server: `... run <seller>/<listing-id> -- --verbose`. Any other variable in the `env` block (an API key the listing asks for, say) reaches the server as it is.

## Your skills

`sigrix-launcher skills` is one MCP server for all the skills you got on Sigrix, bought or free. Your client starts it with your account's token, and there is nothing to add for the next skill you get.

**Claude Code**

```sh
claude mcp add sigrix-skills -e SIGRIX_TOKEN=YOUR_SIGRIX_TOKEN -- uvx sigrix-launcher skills
```

**Claude Desktop** (`claude_desktop_config.json`) and **Cursor** (`.cursor/mcp.json`)

```json
{
  "mcpServers": {
    "sigrix-skills": {
      "command": "uvx",
      "args": [
        "sigrix-launcher",
        "skills"
      ],
      "env": {
        "SIGRIX_TOKEN": "YOUR_SIGRIX_TOKEN"
      }
    }
  }
}
```

What your client is offered:

| | |
| --- | --- |
| a tool for each skill | Named and described as the skill is. It answers with the skill's instructions. |
| `read_skill_file` | Reads a file the instructions name. A long one comes in parts. |
| a prompt for each skill | The same instructions, for using a skill by hand. Most clients list prompts in their slash menu. |

With more than 20 skills, `find_skill` and `use_skill` take the place of a tool for each, so that your library does not fill the model's context. Two skills of the same name are each offered with a short code after it, and so is a skill whose own name ends in what looks like one.

**A skill is read from Sigrix each time it is used, and is not written to disk.** So it needs a connection, a seller's correction reaches you at the next use, and a refund ends the skill at the next use. If Sigrix cannot be reached, the answer says so and to try again, and never that a purchase ended. What your client keeps of a conversation is up to the client. A skill you get while the server runs appears within about five minutes.

## Your token

**For `skills`**, `SIGRIX_TOKEN` is the token on your Sigrix account's plugins page, <https://sigrix.io/account/plugins>. A runner token does not work here, because it covers one listing.

**For `run`**, `SIGRIX_TOKEN` is a runner token for this listing: create one under **Runner tokens** on your Sigrix account's plugins page, <https://sigrix.io/account/plugins>, one for each machine. It covers this one listing, and revoking it there stops this configuration and nothing else. The plugin feed token on the same page works too and covers everything you bought, but regenerating it replaces it everywhere at once.

The launcher sends it only in the `Authorization` header of its requests to Sigrix, never writes it to disk, and starts the seller's server without it — nor any other `SIGRIX_` or `POSTERN_` variable.

## When it does not start

This section and the next are about `run`. `skills` stops at the start only when `SIGRIX_TOKEN` is missing or Sigrix does not accept it, and keeps nothing on your machine.

It prints one sentence on stderr saying why and exits; your client shows it in the server's log.

- **Not owned.** The token has not bought this listing, the purchase was refunded, or the token has since been regenerated. Sigrix answers all three the same way on purpose, so the message names all three. Nothing is downloaded.
- **Offline.** If Sigrix confirmed your purchase within its grace period (a day, for Sigrix) and a version is already installed here, that version starts. Otherwise the launcher asks you to reconnect.
- **Nothing to install yet.** The seller's newest version may still be waiting for Sigrix's review, or a version may have been withdrawn. A withdrawn version is not started from the cache either.
- **Withdrawn listing.** Buyers of a listing its seller withdrew keep access for a year; after that, the message gives the date it ended.

A refund takes effect at the next start: the purchase is checked when the server starts, not while it runs.

## What it keeps on your machine

Everything is under one folder: `~/.cache/sigrix-launcher` on Linux, `~/Library/Caches/sigrix-launcher` on macOS, `%LOCALAPPDATA%\sigrix-launcher` on Windows. `SIGRIX_LAUNCHER_HOME` moves it. For each listing: every version you have started, each in its own environment, and Sigrix's last answer about your purchase, stored with a fingerprint of the token rather than the token. Delete the folder whenever you like; the next start downloads again.

## Variables

| Variable | |
| --- | --- |
| `SIGRIX_TOKEN` | Required. From the plugins page: your account's token for `skills`, or a runner token for the listing for `run`. |
| `SIGRIX_LAUNCHER_HOME` | Optional. Where `run` keeps installed versions. |
| `POSTERN_DISTRIBUTOR` | Optional; defaults to `https://sigrix.io`. For testing against another distributor. Plain `http://` is accepted only to a loopback address. |

## Where it fits

sigrix-launcher is one of the open-source projects [Sigrix](https://sigrix.io) publishes, and the buyer's end of an MCP server or a skill sold there. Its neighbours:

- **[sigrix-runtime](https://github.com/sigrix-io/sigrix-runtime)**, the runner inside every bundle Sigrix delivers. The purchase check and the verified download here are its client code, so a buyer who bought a whole agent rather than an MCP server meets the same check through it.
- **[Postern](https://github.com/sigrix-io/postern)**, the open protocol both speak to Sigrix: four HTTP verbs, and a per-agent check that whoever is running an agent is allowed to.

Every project Sigrix publishes, and a map of how they connect: [sigrix.io/open-source](https://sigrix.io/open-source).

## Development

```sh
pip install -e ".[dev]"
ruff check . && ruff format --check . && mypy && pytest
```

The tests run a distributor on loopback and, for one of them, install a real wheel and talk to the started server over a real pipe. The purchase check and the verified download are [`sigrix-runtime`](https://github.com/sigrix-io/sigrix-runtime)'s, pinned exactly in `pyproject.toml`: a change to either is made there, and reaches buyers when a release here moves the pin.

## Licence

Apache-2.0. The Sigrix name and logo are not covered by the licence — see `NOTICE`.
