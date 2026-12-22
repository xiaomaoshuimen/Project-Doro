#!/usr/bin/env bash
set -euo pipefail
umask 077
cd "$(dirname "$0")"
sha256sum --check --strict --quiet artifacts.sha256
export PYTHONUTF8=1 PYTHONUNBUFFERED=1 MPLBACKEND=Agg PYTHONDONTWRITEBYTECODE=1
export PIP_DISABLE_PIP_VERSION_CHECK=1
shopt -s nullglob
base=""
for exe in "$(command -v python || true)" "$(command -v python3 || true)" /root/miniconda*/bin/python /opt/conda/bin/python /root/miniforge*/bin/python /root/miniconda*/envs/*/bin/python /opt/conda/envs/*/bin/python /opt/venv/bin/python; do
  [[ -x "$exe" ]] || continue
  if "$exe" -c 'import torch,sys; sys.exit(0 if sys.version_info >= (3,11) and torch.cuda.is_available() else 1)'; then
    base="$exe"
    break
  fi
done
test -n "$base"
# Reuse the CUDA image's PyTorch. Keep all new dependencies in this model version.
"$base" -m venv --system-site-packages --without-pip env
py="$PWD/env/bin/python"
"$py" -c 'import pip,sys; sys.exit(sys.prefix == sys.base_prefix)'
install_dep() {
  "$py" -m pip install --isolated --no-input --timeout 18 --retries 1 --only-binary=:all: --index-url https://pypi.tuna.tsinghua.edu.cn/simple "$@" ||
  "$py" -m pip install --isolated --no-input --timeout 24 --retries 1 --only-binary=:all: --index-url https://pypi.org/simple "$@"
}
if ! "$py" -c 'import torchaudio'; then
  ver=$("$py" -c 'import torch;print(torch.__version__.split("+")[0])')
  "$py" -m pip install --isolated --no-input --timeout 24 --retries 1 --no-deps --force-reinstall --index-url https://download.pytorch.org/whl/cu128 "torchaudio==$ver" ||
  install_dep --no-deps --force-reinstall "torchaudio==$ver"
fi
install_dep 'numpy>=1.26,<2.4' 'scipy>=1.12' 'librosa>=0.10.2,<1.1' soundfile soxr onnxruntime 'imageio-ffmpeg==0.6.0' 'transformers==4.57.3' 'huggingface-hub>=0.34,<1.0' 'einops>=0.8' 'munch==4.0.0' pyyaml matplotlib tqdm
"$py" - <<'PY'
import sys
sys.path.insert(0, "Seed-VC")
import convert
import torch, torchaudio, inference
from transformers import AutoFeatureExtractor, WhisperModel
from modules.bigvgan import bigvgan
from modules.campplus.DTDNN import CAMPPlus
from modules.flow_matching import CFM
from modules.rmvpe import RMVPE
import onnxruntime, imageio_ffmpeg
convert.verify(False)
print("READY", torch.__version__, torchaudio.__version__, torch.cuda.get_device_name(0))
PY
