"""PyInstaller entrypoint; multiprocessing must be diverted before app imports."""
from multiprocessing import freeze_support

if __name__ == "__main__":
    freeze_support()
    from icyseas_ias.desktop_backend import main
    raise SystemExit(main())
