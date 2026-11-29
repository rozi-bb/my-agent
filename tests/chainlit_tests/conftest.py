"""Tes UI Chainlit. Hanya jalan di venv `.venv-chainlit`: `make test-chainlit`."""

import importlib.util
import os

# Venv utama tidak punya `chainlit` (bentrok dependency), jadi folder ini dilewati.
if importlib.util.find_spec("chainlit") is None:
    collect_ignore_glob = ["test_*.py"]

# Kunci token palsu khusus tes, supaya import `serve.py` tidak membuat file di data/.
os.environ.setdefault("CHAINLIT_AUTH_SECRET", "kunci-palsu-untuk-tes-chainlit")
