"""Entrypoint for the NTE Background Auto-Fisher GUI."""

from __future__ import annotations

from nte_gamepad_fisher.gui import run_gui
from nte_gamepad_fisher.window_capture import enable_dpi_awareness


def main() -> None:
    enable_dpi_awareness()
    run_gui()


if __name__ == "__main__":
    main()
