#!/usr/bin/env bash
set -euo pipefail

repo_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
models_dir="$repo_dir/models"

git lfs version >/dev/null
mkdir -p -- "$models_dir"

for model in MiniCPM-OCR-1.0 MiniCPM-OCR-1.0-DSpark MiniCPM-OCR-Jev; do
    model_dir="$models_dir/$model"
    if [[ ! -e "$model_dir" ]]; then
        GIT_LFS_SKIP_SMUDGE=1 git clone "https://www.modelscope.cn/OpenBMB/$model.git" "$model_dir"
    fi
    if [[ ! -e "$model_dir/.git" ]]; then
        printf 'Model path is not a Git checkout: %s\n' "$model_dir" >&2
        exit 1
    fi
    git -C "$model_dir" lfs install --local --skip-repo >/dev/null
    git -C "$model_dir" lfs pull
done
