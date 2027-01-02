"""Compile both pinned modules and execute the edited submission and completion statements with fakes."""

import argparse
import ast
import os
import tempfile
import textwrap
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import evidence
import instrument


def verify(src):
    texts = {}
    for name in instrument.PINS:
        raw = (src / (name + ".py")).read_bytes()
        for trace, whole_row in ((True, False), (False, True), (True, True)):
            patched = instrument.patch(name, raw, trace=trace, whole_row=whole_row)
            if trace and whole_row:
                texts[name] = patched
    if "Enabled whole-row GQA NIXL region" not in texts["base_worker"]:
        raise RuntimeError("whole-row GQA patch missing")
    context = {
        "request_id": "cmpl-x",
        "remote_request_id": "foo",
        "remote_rank": 0,
        "self": NS(tp_rank=0),
        "remote_block_ids": [[0, 1, 2]],
        "local_block_ids": [[6, 8, 9]],
        "remote_block_descs_ids": [0, 1, 2],
        "local_block_descs_ids": [6, 8, 9],
        "handle": 123,
        "res": NS(descCount=2, totalBytes=3 * 65536),
    }
    with (
        tempfile.TemporaryDirectory() as tmp,
        patch.dict(os.environ, H20_TRACE_DIR=tmp),
    ):
        for name in ("pull_worker", "base_worker"):
            module = ast.parse(texts[name])
            lines = []
            for node in ast.walk(module):
                if isinstance(node, (ast.Import, ast.Assign, ast.Expr)):
                    source = ast.unparse(node)
                    if "_h15" in source:
                        lines.append((node.lineno, source))
            code = "\n".join(row for _, row in sorted(lines))
            exec(textwrap.dedent(code), context)  # noqa: S102 - SHA-pinned mock test only
        rows = evidence.reduce_hooks(Path(tmp))
        if len(rows) != 1 or (
            rows[0]["pre"],
            rows[0]["reported"],
            rows[0]["candidate_runs"],
        ) != (3, 2, 2):
            raise RuntimeError(rows)
    print(
        "PASS pinned sources compiled and injected statements exercised on mock descriptors"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    verify(parser.parse_args().directory)
