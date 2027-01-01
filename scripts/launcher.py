"""Ponto de entrada usado pelo PyInstaller."""
import os
import sys

if sys.platform != "win32":
    # o executavel aponta LD_LIBRARY_PATH para as bibliotecas embutidas; ffmpeg, parec, loginctl etc. sao
    # do sistema e precisam das bibliotecas do sistema
    _orig = os.environ.pop("LD_LIBRARY_PATH_ORIG", None)
    os.environ.pop("LD_LIBRARY_PATH", None)
    if _orig:
        os.environ["LD_LIBRARY_PATH"] = _orig

from screencam.__main__ import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
