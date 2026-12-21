"""Where the Mini server keeps its code and household data.

The Mac app runs this code from its bundle and sets TVHUB_DATA to the household
data folder. A checkout without that variable keeps code and data together.
"""
import os
from pathlib import Path

CODE = Path(__file__).resolve().parent
DATA = Path(os.environ.get('TVHUB_DATA') or CODE)
