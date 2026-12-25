"""CLI entrypoint for `python3 -m installer` (launched by `./install.sh`)."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

from . import __version__, console_ui, engine, web_ui


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog='hermes-tiiny-installer',
        description='Universal Portable Linux Installer, Updater, Repair & Uninstaller for Hermes Agent + Tiiny Pocket Lab.',
    )
    parser.add_argument('--version', action='version', version=f'%(prog)s {__version__}')
    ui_grp = parser.add_mutually_exclusive_group()
    ui_grp.add_argument('--console', action='store_true', help='Launch interactive Console wizard directly')
    ui_grp.add_argument('--web', action='store_true', help='Launch remote-safe Web Installer server directly')
    parser.add_argument('--port', type=int, default=8787, help='Preferred TCP port for Web Installer (default: 8787)')
    parser.add_argument('--mode', choices=['install', 'update', 'repair', 'uninstall'], default=None, help='Pre-select operation mode')
    parser.add_argument('--install-doc-tools', dest='install_doc_tools', action='store_true', help='Also install lightweight Python document tools (PDF, Word, Excel, PPTX) in user space')
    parser.add_argument('--yes', '--non-interactive', dest='non_interactive', action='store_true', help='Run Console mode without prompts')
    args = parser.parse_args(argv)

    release_root = Path(__file__).resolve().parent.parent
    journal = engine.StateJournal()

    if args.web:
        return web_ui.run_web_wizard(release_root, journal, preferred_port=args.port)
    if args.console or args.non_interactive:
        return console_ui.run_console_wizard(
            release_root,
            journal,
            preset_mode=args.mode,
            non_interactive=args.non_interactive,
            install_doc_tools=args.install_doc_tools,
        )

    # Interactive mode choice at startup
    if not sys.stdin.isatty():
        print('Non-interactive stdin detected. Re-run with `--web`, `--console`, or `--yes`.', file=sys.stderr)
        return 2

    print('\n====================================================================')
    print('  HERMES AGENT + TIINY POCKET LAB — UNIVERSAL LINUX INSTALLER')
    print('====================================================================')
    print('  Choose installation interface:')
    print('    [1] Console Mode (interactive terminal wizard)')
    print('    [2] Web Installer Mode (browser wizard over LAN / SSH — prints URLs)')
    print('    [3] Exit')
    while True:
        try:
            choice = (input('\nSelect interface (1, 2, or 3) [1]: ').strip().lower()) or '1'
        except (KeyboardInterrupt, EOFError):
            print('\nExited cleanly.')
            return 0
        if choice in ('1', '2', '3', 'q', 'quit', 'exit'):
            break
        print('Invalid selection. Please enter 1, 2, or 3.')

    if choice == '2':
        return web_ui.run_web_wizard(release_root, journal, preferred_port=args.port)
    if choice in ('3', 'q', 'quit', 'exit'):
        print('Exited without changes.')
        return 0
    return console_ui.run_console_wizard(
        release_root,
        journal,
        preset_mode=args.mode,
        non_interactive=False,
        install_doc_tools=args.install_doc_tools,
    )


if __name__ == '__main__':
    raise SystemExit(main())
