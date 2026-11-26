"""Clean module entrypoint for `pythonw -m exphub.desktop` (zero RuntimeWarning)."""

from exphub.desktop.launcher import main

if __name__ == "__main__":
    main()
