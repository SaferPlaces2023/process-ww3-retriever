from .ww3_retriever import _WW3Retriever

import importlib.util
if importlib.util.find_spec('pygeoapi') is not None:
    from .ww3_retriever_processor import WW3RetrieverProcessor
