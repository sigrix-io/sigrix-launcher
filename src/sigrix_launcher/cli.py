"""What an MCP client's configuration starts.

``sigrix-launcher run OWNER/LISTING-ID`` starts one MCP server the buyer bought, and
``sigrix-launcher skills`` serves every skill they hold.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import sys
from collections.abc import Sequence

from sigrix_launcher import __version__
from sigrix_launcher.launcher import (
    LaunchError,
    account_from_environment,
    prepare,
    say,
    settings_from_environment,
    start_server,
)
from sigrix_launcher.skills import Library, NoAnswer, SkillSource, TokenRefused
from sigrix_launcher.skills_server import serve


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sigrix-launcher",
        description="Start what you bought on Sigrix, on this process's stdio, from the MCP client you already use.",
    )
    parser.add_argument("--version", action="version", version=f"sigrix-launcher {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser(
        "run",
        help="check the purchase, fetch and install the package, and start the server",
        description=(
            "Check SIGRIX_TOKEN's purchase of the listing, fetch and verify its package, install it into an "
            "environment of its own and start it. Arguments after the identifier go to the server."
        ),
    )
    run.add_argument("agent_id", metavar="OWNER/LISTING-ID", help="the identifier on the listing's page")
    run.add_argument("server_args", nargs=argparse.REMAINDER, help="passed to the seller's server as they are")
    commands.add_parser(
        "skills",
        help="serve every skill the token's account holds, as one MCP server",
        description=(
            "Serve the skills SIGRIX_TOKEN's account holds. Each is read from Sigrix when it is used, and nothing is "
            "written to disk."
        ),
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "skills":
        return serve_skills()
    server_args = list(args.server_args)
    if server_args[:1] == ["--"]:
        server_args = server_args[1:]
    try:
        settings = settings_from_environment(args.agent_id)
        installed = prepare(settings)
    except LaunchError as exc:
        say(str(exc))
        return 1
    return start_server(installed, server_args, os.environ)


def serve_skills() -> int:
    """Serve the account's skills until the client closes the connection."""
    connection = sys.stdout.buffer
    # Anything that prints from here on reaches the client's log and not the connection.
    with contextlib.redirect_stdout(sys.stderr):
        try:
            library = Library(SkillSource(account_from_environment()))
            library.refresh()
        except (LaunchError, TokenRefused) as exc:
            say(str(exc))
            return 1
        except NoAnswer as exc:
            # Not a reason to stop: each use asks again, and the client is told when the list arrives.
            say(str(exc))
        else:
            held = len(library.offered or {})
            say(f"Serving the {held} skill{'' if held == 1 else 's'} in your Sigrix library.")
        try:
            return serve(library, sys.stdin.buffer, connection)
        except KeyboardInterrupt:  # how some clients stop a server
            return 0


__all__ = ["build_parser", "main", "serve_skills"]
