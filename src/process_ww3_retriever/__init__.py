from dotenv import load_dotenv
load_dotenv()

from .ww3 import _WW3Retriever
import importlib.util
if importlib.util.find_spec('pygeoapi') is not None:
    from .ww3 import WW3RetrieverProcessor

from .main import run_ww3_retriever
from .utils.strings import parse_event
