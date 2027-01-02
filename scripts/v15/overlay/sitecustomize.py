"""Only injected into explicitly traced or whole-row-GQA vLLM processes."""

import os

if os.getenv("H20_TRACE_DIR") or os.getenv("H20_WHOLE_ROW_GQA") == "1":
    from instrument import install

    install()
