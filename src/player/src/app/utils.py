import getpass
import json
import re
import warnings
import os
import sys
import typer
from rich.text import Text
from rich.panel import Panel
from rich.console import Console
from rich.table import Table

ROOT_DIR = os.path.join(os.path.dirname(__file__), "..", "..")
CONFIG_PATH = os.path.join(ROOT_DIR, "cosound.json")

the_love_life_you_wish_you_had = r"""
               ____
             _(____)_
    _____ooO_(_U__U_)_Ooo_____
   ____                     ____
   ____ C O  S   O   U  N D ____
"""

app = typer.Typer()
console = Console()


def print_cosound_state(cosound: dict):
    table = Table(
        title="Current CoSound State", show_header=True, header_style="bold magenta"
    )
    table.add_column("Sound ID", style="dim", width=12)
    table.add_column("Gain", justify="right")
    for sound_id, gain in cosound.items():
        table.add_row(sound_id, f"{gain:.2f}")
    console.print(table)


def print_ascii_banner() -> None:
    console.clear()
    try:
        typer.echo(the_love_life_you_wish_you_had.rstrip("\n"))
    except OSError:
        pass


def delete_last_lines(n: int = 1):
    CURSOR_UP = "\033[F"
    ERASE_LINE = "\033[K"
    for _ in range(n):
        sys.stdout.write(CURSOR_UP)
        sys.stdout.write(ERASE_LINE)


def print_header():
    panel = Panel(
        style="bold cyan",
        padding=(1, 6),
        title="[bold]  CLI Player ",
        subtitle=" v1.0.0 ",
        expand=False,
    )
    console.print(panel)
    console.print()


def read_saved_api_key() -> str | None:
    """The key a previous run saved in cosound.json, if any."""
    try:
        with open(CONFIG_PATH, "r") as f:
            return json.load(f)["API_KEY"] or None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def prompt_receiver_key() -> str:
    """Read a provisioned device key without echoing it or using shell history."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            key = getpass.getpass("Enter Receiver API Key: ").strip()
    except (getpass.GetPassWarning, EOFError):
        raise SystemExit("Receiver enrollment needs an interactive terminal.") from None
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", key):
        raise SystemExit("Use the individual receiver key from Players > Receivers, not the voting token.")
    return key


def get_or_read_api_key():
    return read_saved_api_key() or prompt_receiver_key()


def read_current_manifest() -> dict:
    try:
        with open(CONFIG_PATH, "r") as f:
            config = json.load(f)
            return config.get("MANIFEST", {})
    except:
        print("Config file not found.")
        return {}
