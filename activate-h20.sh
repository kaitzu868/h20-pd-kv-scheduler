# Source this file in bash. Only the current shell is affected.
if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    echo "Use: source ./activate-h20.sh" >&2
    exit 2
fi
_h20_env="${H20_ENV:-/root/h20-env}"
_h20_cuda=$("$_h20_env/bin/python" -c 'from pathlib import Path; import sysconfig; print(Path(sysconfig.get_path("purelib")) / "nvidia/cu13")')
if [[ ! -x "$_h20_cuda/bin/nvcc" || ! -r "$_h20_cuda/include/cuda_runtime.h" ]]; then
    echo "Missing CUDA 13 compiler or headers in $_h20_env" >&2
    unset _h20_env _h20_cuda
    return 1
fi
source "$_h20_env/bin/activate" || return 1
export CUDA_HOME="$_h20_cuda"
export PATH="$CUDA_HOME/bin:$PATH"
# CUDA 13 wheels may lack the linker names for -lcudart and -lnvrtc.
_h20_link="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/.cuda-link"
for _h20_lib in libcudart.so libnvrtc.so; do
    [[ -e "$CUDA_HOME/lib/$_h20_lib" ]] && continue
    if [[ ! -e "$CUDA_HOME/lib/$_h20_lib.13" ]]; then
        echo "Missing $_h20_lib.13 in $CUDA_HOME/lib" >&2
        return 1
    fi
    mkdir -p "$_h20_link" || return 1
    if [[ ! -e "$_h20_link/$_h20_lib" ]]; then
        ln -s "$CUDA_HOME/lib/$_h20_lib.13" "$_h20_link/$_h20_lib" || return 1
    fi
    if [[ ! "$_h20_link/$_h20_lib" -ef "$CUDA_HOME/lib/$_h20_lib.13" ]]; then
        echo "Check $_h20_lib link in $_h20_link" >&2
        return 1
    fi
done
export LIBRARY_PATH="$CUDA_HOME/lib:$_h20_link${LIBRARY_PATH:+:$LIBRARY_PATH}"
export LD_LIBRARY_PATH="$CUDA_HOME/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
unset _h20_link _h20_lib
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 VLLM_NO_USAGE_STATS=1
export MODEL="${MODEL:-/root/autodl-tmp/models/Qwen3-32B-FP8}"
unset _h20_env _h20_cuda
