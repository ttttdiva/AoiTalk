from pathlib import Path
import sys

def home():
    if getattr(sys, 'frozen', False):
        return Path(sys.executable).resolve().parent
    # The server runs from a copy under .local/runtime. The pipe to Edge and the data belong to the checkout itself.
    from src.runtime_paths import home_for
    return home_for(Path(__file__).resolve().parents[1])

def data_dir():
    return home() / 'AoiTalk-PC-Bridge-data'

def extension_source():
    base = Path(sys._MEIPASS) if getattr(sys, 'frozen', False) else home()
    return base / 'resources' / 'edge-browser-extension'
