"""In-memory patch for the pinned vLLM pull path. No changes in site-packages."""

import hashlib
import importlib.abc
import importlib.machinery
import importlib.metadata
import os
import sys
from pathlib import Path

PREFIX = "vllm.distributed.kv_transfer.kv_connector.v1.nixl."
PINS = {
    "pull_worker": "252ab7040b028ae37f526e7ebe8c76bbedcc46fa676351a9595b0312023aeb2c",
    "base_worker": "2b513ba6cc4f21f8e94ab8b76ba89837402dfd8da4fde116af3c015079c2cb0a",
}


def patch(name, raw, *, trace=True, whole_row=False):
    source = raw.replace(b"\r\n", b"\n")
    if hashlib.sha256(source).hexdigest() != PINS[name]:
        raise ValueError("vLLM 0.35.0 source mismatch: " + name)
    text = source.decode()

    def before(anchor, code):
        nonlocal text
        if text.count(anchor) != 1:
            raise ValueError("expected one hook at " + anchor)
        text = text.replace(anchor, code + "\n" + anchor)

    def replace_once(old, new):
        nonlocal text
        if text.count(old) != 1:
            raise ValueError("expected one patch site at " + old)
        text = text.replace(old, new)

    if name == "pull_worker":
        if trace:
            before(
                "        remote_block_descs_ids = self._compute_desc_ids(",
                "        import kv15_hook as _h15\n        _kv_begin = _h15.clock()",
            )
            before(
                '            handle = self.nixl_wrapper.make_prepped_xfer(\n                "READ",\n                local_xfer_side_handle,',
                "            _kv_build = _h15.clock()",
            )
            before(
                "            # Begin async xfer.", "            _kv_submit = _h15.clock()"
            )
            before(
                "            # Use handle to check completion in future step().",
                "            _h15.submitted(handle, request_id, remote_request_id, self.tp_rank, remote_rank,\n"
                "                           local_block_ids, remote_block_ids, local_block_descs_ids,\n"
                "                           remote_block_descs_ids, _kv_begin, _kv_build, _kv_submit, _h15.clock())",
            )
    else:
        if whole_row:
            before(
                "        if split_packed_rows and any(",
                "        _shared_gqa_storage = (\n"
                "            self._has_packed_cache\n"
                "            and not self._has_mamba\n"
                "            and not self.use_mla\n"
                "            and not self.use_host_buffer\n"
                "            and not self._is_csa_linear\n"
                "            and not split_packed_rows\n"
                "            and self.pp_size == 1\n"
                "            and _share_storage_and_block_stride(list(xfer_buffers.values()))\n"
                "        )",
            )
            before(
                "                if not self._has_packed_cache and _splits_kernel_rows(",
                "                _packed_gqa = (\n"
                "                    _shared_gqa_storage\n"
                "                    and storage_is_block_major\n"
                "                    and not is_mla_region\n"
                "                    and type(layer_spec) is AttentionSpec\n"
                "                )",
            )
            replace_once(
                "                elif packed_mla and (self.pp_size == 1 or not page_contiguous):",
                "                elif (packed_mla or _packed_gqa) and (self.pp_size == 1 or not page_contiguous):",
            )
            before(
                "        # Total local FA descriptors (boundary between FA and mamba descs).",
                "        if _shared_gqa_storage and self._packed_member_layouts:\n"
                '            logger.info(\n'
                '                "Enabled whole-row GQA NIXL region: num_regions=%s, num_descs=%s, block_lens=%s",\n'
                "                self.num_regions,\n"
                "                len(seen_base_addresses) and sum(self.region_num_blocks),\n"
                "                self.block_len_per_layer,\n"
                "            )",
            )
        if trace:
            before(
                "                        self.xfer_stats.record_transfer(res)",
                "                        import kv15_hook as _h15\n"
                "                        _h15.completed(handle, res, _h15.clock())",
            )
    compile(text, name, "exec")
    return text


def validate():
    dist = importlib.metadata.distribution("vllm")
    if dist.version.split("+")[0] != "0.35.0":
        raise ValueError("unsupported vllm " + dist.version)
    for name in PINS:
        raw = Path(dist.locate_file(PREFIX.replace(".", "/") + name + ".py")).read_bytes()
        for trace, whole_row in ((True, False), (False, True), (True, True)):
            patch(name, raw, trace=trace, whole_row=whole_row)


class HookLoader(importlib.machinery.SourceFileLoader):
    def get_code(self, fullname):
        # Bypass bytecode caches in both directions.
        trace = bool(os.getenv("H20_TRACE_DIR"))
        whole_row = os.getenv("H20_WHOLE_ROW_GQA") == "1"
        source = patch(
            fullname.split(".")[-1],
            Path(self.path).read_bytes(),
            trace=trace,
            whole_row=whole_row,
        )
        return compile(source, self.path, "exec")


class Hooks(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path, target=None):
        if fullname.startswith(PREFIX) and fullname[len(PREFIX) :] in PINS:
            spec = importlib.machinery.PathFinder.find_spec(fullname, path)
            if spec is None or not spec.origin:
                raise ImportError(fullname)
            spec.loader = HookLoader(fullname, spec.origin)
            return spec
        return None


def install():
    sys.meta_path.insert(0, Hooks())
