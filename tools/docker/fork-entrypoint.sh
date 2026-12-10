#!/bin/sh
# Entry point of the fork image (tools/docker/Dockerfile.fork). It does what the fork's README Quick Start does, once, then serves.
#
#   docker run ... strata:fork                 the same as `serve` (below)
#   docker run ... strata:fork serve           download what is missing, build the pack once, start the server (the default)
#   docker run ... strata:fork prepare         download and build the pack, then exit 0 (a volume warmed up without a card)
#   docker run ... strata:fork plan            print what the start would do and exit; nothing is downloaded
#   docker run ... strata:fork sh|python3 ...  run any command in the image instead
#
# Settings (environment variables; the defaults are the fork README's 1x RTX 3090 setup). Every one is read here and listed in
# docs/DOCKER_FORK.md; terminal/tests/terminal/test_docker_fork.py checks that the two agree.
#
#   HF_REPO          Hugging Face repository of the turnkey pack      (alesha-pro/Qwen4-35B-A3B-GSQ-RCO-Uncensored-GGUF)
#   HF_QUANT         quant of that repository: IQ3_XXS or IQ3_S        (IQ3_XXS: 14 GB, PPL 8.369)
#   HF_FILES         the files to download, space separated, instead of the README's list (configs/* always come along)
#   HF_REVISION      branch, tag or commit of HF_REPO                  (main)
#   HF_TOKEN         a Hugging Face token (a private or gated repository); read by the downloader, never printed
#   MODEL_DOWNLOAD   auto: download only the files that are not in /models | never: stop if any is missing, download nothing |
#                    always: download again (the client skips files whose size and hash match)        (auto)
#   CONFIG           the server config: a file name from the repository's configs/ folder, or an absolute path to your own
#                    (strata-qwen4-gsq-<quant>-1x3090-uncensored.json)
#   HOST / PORT      what the server listens on inside the container  (0.0.0.0 / 8080; publish the port on 127.0.0.1 unless you want more)
#   API_KEY          the API key clients send (empty: none, a warning is printed, fine on 127.0.0.1)
#   REPLICAS         data-parallel replicas (several cards)           (empty: one engine)
#   GPUS             card numbers as nvidia-smi lists them, "0" or "0,1" (empty: the engine's choice)
#   EXTRA_ARGS       more server.py options, appended as written
#   PACK_COMPAT_BF16 1: iq_pack.py --compat-bf16, as the README does; 0: leave it out                       (1)
#   STRATA_*         any engine switch is passed through to the engine (STRATA_NO_ARENA_THP, STRATA_GDN_SPLIT, STRATA_MOE_SH9,
#                    STRATA_BATCH_WIN_MAX, ...). The defaults set here are the README's 1x 3090 solo values; an empty value unsets one.
#
# Nothing is written outside /models and /app (the log the config names). A stop during the download or the pack build is safe:
# the next start continues where it stopped (hf download resumes; the pack is rebuilt only when its done-marker is missing).
set -eu

say()  { printf '[strata-fork] %s\n' "$*"; }
warn() { printf '[strata-fork] WARNING: %s\n' "$*" >&2; }
die()  { printf '[strata-fork] ERROR: %s\n' "$1" >&2; exit "${2:-1}"; }

cmd="${1:-serve}"
case "$cmd" in
  serve|prepare|plan) shift $(( $# > 0 ? 1 : 0 )) ;;
  *) exec "$@" ;;
esac

APP=/app
MODELS_DIR="${MODELS_DIR:-/models}"
HF_REPO="${HF_REPO:-alesha-pro/Qwen4-35B-A3B-GSQ-RCO-Uncensored-GGUF}"
HF_QUANT="${HF_QUANT:-IQ3_XXS}"
HF_REVISION="${HF_REVISION:-main}"
MODEL_DOWNLOAD="${MODEL_DOWNLOAD:-auto}"
HOST="${HOST:-0.0.0.0}"
PORT="${PORT:-8080}"
PACK_COMPAT_BF16="${PACK_COMPAT_BF16:-1}"

case "$MODEL_DOWNLOAD" in auto|never|always) ;; *) die "MODEL_DOWNLOAD must be auto, never or always (got '$MODEL_DOWNLOAD')" 2 ;; esac
case "$PORT" in ''|*[!0-9]*) die "PORT must be a number (got '$PORT')" 2 ;; esac
# Docker Compose keeps an inline comment as the value when the value before it is empty ("KEY=   # note" gives KEY the
# text "# note"); a comment after a non-empty value is dropped. Such a value can never be meant, so say what happened.
for k in HF_REPO HF_QUANT HF_FILES HF_REVISION HF_TOKEN MODEL_DOWNLOAD CONFIG HOST PORT API_KEY REPLICAS GPUS EXTRA_ARGS PACK_COMPAT_BF16 \
         STRATA_NO_ARENA_THP STRATA_GDN_SPLIT STRATA_MOE_SH9 STRATA_BATCH_WIN_MAX; do
  eval "v=\${$k-}"
  case "$v" in "#"*)
    case "$k" in HF_TOKEN|API_KEY) shown="starts with '#'" ;; *) shown="is '$v'" ;; esac   # a secret's value is never printed
    die "$k $shown: an inline comment that Docker Compose kept as the value. In .env put the comment on its own line above $k." 2 ;;
  esac
done

# the README's 1x RTX 3090 engine switches, unless the user set (or emptied) them
for kv in STRATA_NO_ARENA_THP=1 STRATA_GDN_SPLIT=16 STRATA_MOE_SH9=0; do
  k=${kv%%=*}
  eval "set_already=\${$k+x}"
  [ -n "$set_already" ] || export "$kv"
done
# an empty STRATA_* value means "do not pass it": unset it so the engine sees its own default
for k in STRATA_NO_ARENA_THP STRATA_GDN_SPLIT STRATA_MOE_SH9 STRATA_BATCH_WIN_MAX; do
  eval "v=\${$k-__unset__}"
  [ "$v" = "" ] && unset "$k" || true
done

# ---- names, as the README and the repository's configs use them
quant_lower=$(printf '%s' "$HF_QUANT" | tr 'A-Z' 'a-z' | tr -d '_')     # IQ3_XXS -> iq3xxs
base="Qwen4-35B-A3B-GSQ-RCO-${HF_QUANT}"
hf_dir="$MODELS_DIR/qwen4-gsq"
packs_dir="$MODELS_DIR/packs"
shard="$hf_dir/${base}-00001-of-00002.gguf"
trunk="$hf_dir/${base}-trunk40.gguf"
pack="$packs_dir/qwen4-gsq-${quant_lower}"
CONFIG="${CONFIG:-strata-qwen4-gsq-${quant_lower}-1x3090-uncensored.json}"
# CONFIG: an absolute path, or a file name looked up in the repository's configs/ (downloaded) and then in /app/configs (shipped in the image)
resolve_config() {
  case "$CONFIG" in
    /*) config_path="$CONFIG" ;;
    *) config_path="$hf_dir/configs/$CONFIG"; [ -f "$config_path" ] || [ ! -f "/app/configs/$CONFIG" ] || config_path="/app/configs/$CONFIG" ;;
  esac
}
resolve_config

# the README's download list; HF_FILES replaces it
if [ -n "${HF_FILES:-}" ]; then
  files="$HF_FILES"
else
  files="${base}-00001-of-00002.gguf ngram/Qwen4-35B-A3B-ngram-IQ4_NL.gguf mmproj-F16.gguf qwen4-35b-a3b-cvec-nht.gguf dflash2-q4_0-sel4.pack expert-profile-40x256.bin"
fi

missing=""
for f in $files; do [ -s "$hf_dir/$f" ] || missing="$missing $f"; done
[ -d "$hf_dir/configs" ] || missing="$missing configs/*"

say "repository $HF_REPO ($HF_REVISION), quant $HF_QUANT, config $(basename "$config_path")$( [ -n "${HF_TOKEN:-}" ] && echo ", with a Hugging Face token" )"
say "models volume $MODELS_DIR: $( [ -n "$missing" ] && echo "missing:$missing" || echo "all files present" )"
[ -s "$trunk" ] && say "trunk split present: $trunk" || say "trunk split: to be made"
[ -f "$pack/.done" ] && say "expert pack present: $pack" || say "expert pack: to be built"

if [ "$cmd" = plan ]; then
  say "plan only: nothing was downloaded or written"
  exit 0
fi

if ! mountpoint -q "$MODELS_DIR" 2>/dev/null && ! grep -qs " $MODELS_DIR " /proc/mounts; then
  warn "$MODELS_DIR is not a volume: the 25 GB download and the pack are lost when this container is removed. Add: -v strata-fork-models:/models"
fi
mkdir -p "$hf_dir" "$packs_dir"

# ---- 1. download (conditional)
need_download=0
[ "$MODEL_DOWNLOAD" = always ] && need_download=1
[ "$MODEL_DOWNLOAD" = auto ] && [ -n "$missing" ] && need_download=1
if [ "$MODEL_DOWNLOAD" = never ] && [ -n "$missing" ]; then
  die "MODEL_DOWNLOAD=never, but these files are not in $hf_dir:$missing. Put them there (docs/DOCKER_FORK.md, \"Files you already have\") or set MODEL_DOWNLOAD=auto. Nothing was downloaded." 2
fi
if [ "$need_download" = 1 ]; then
  say "downloading from https://huggingface.co/$HF_REPO into $hf_dir (resumable; stop and start again any time)"
  # shellcheck disable=SC2086
  # two calls: hf download ignores --include when file names are given, so the configs folder needs its own
  hf download "$HF_REPO" $files --revision "$HF_REVISION" --local-dir "$hf_dir" \
    || die "the download from $HF_REPO failed (the lines above say why). Start the container again to continue it." 3
  hf download "$HF_REPO" --include "configs/*" --revision "$HF_REVISION" --local-dir "$hf_dir" \
    || die "the download of $HF_REPO/configs failed (the lines above say why). Start the container again to continue it." 3
  for f in $files; do [ -s "$hf_dir/$f" ] || die "downloaded, but $hf_dir/$f is missing or empty: check HF_FILES / HF_QUANT against the repository's file list" 3; done
else
  say "download skipped (MODEL_DOWNLOAD=$MODEL_DOWNLOAD)"
fi
resolve_config   # again: the download may have brought the configs folder
[ -f "$config_path" ] || die "the config $config_path is not there. CONFIG names a file of $HF_REPO/configs (one of: $(ls "$hf_dir/configs" 2>/dev/null | tr '\n' ' ')), one shipped in the image (one of: $(ls /app/configs 2>/dev/null | tr '\n' ' ')) or an absolute path." 2

# ---- 2. trunk split and expert pack (once; the marker says the pack is complete)
cd "$APP"
if [ ! -s "$trunk" ]; then
  [ -s "$shard" ] || die "the trunk split needs $shard; it is not in HF_FILES" 2
  say "splitting the trunk: $trunk (about a minute)"
  python3 terminal/tools/qwen4_split_gguf.py --gguf "$shard" --out "$trunk.part" && mv "$trunk.part" "$trunk" \
    || { rm -f "$trunk.part"; die "the trunk split failed" 4; }
fi
if [ ! -f "$pack/.done" ]; then
  say "building the expert pack: $pack (about two minutes)"
  rm -rf "$pack"
  compat=""; [ "$PACK_COMPAT_BF16" = 1 ] && compat="--compat-bf16"
  # shellcheck disable=SC2086
  python3 terminal/tools/iq_pack.py --gguf "$trunk" --out "$pack" $compat || die "the expert pack build failed" 4
  [ -f "$pack/tokenizer/vocab.json" ] || die "the pack was built but has no tokenizer ($pack/tokenizer/vocab.json)" 4
  date -u +%Y-%m-%dT%H:%M:%SZ > "$pack/.done"
fi

if [ "$cmd" = prepare ]; then
  say "prepared: $hf_dir and $pack are complete. Nothing is served."
  exit 0
fi

# ---- 3. serve
[ -e /dev/nvidia0 ] || [ -e /dev/nvidiactl ] || [ -e /dev/dxg ] \
  || warn "no NVIDIA device is visible in the container: start it with --gpus all (Docker) or --device nvidia.com/gpu=all (Podman)"
set -- --engine strata --config "$config_path" --host "$HOST" --port "$PORT"
[ -n "${API_KEY:-}" ] && export STRATA_API_KEY="$API_KEY" || warn "no API_KEY set: the server takes requests without a key (fine on 127.0.0.1)"
[ -n "${REPLICAS:-}" ] && set -- "$@" --replicas "$REPLICAS"
[ -n "${GPUS:-}" ]     && set -- "$@" --gpu "$GPUS"
# shellcheck disable=SC2086
[ -n "${EXTRA_ARGS:-}" ] && set -- "$@" $EXTRA_ARGS
say "serving: python3 terminal/serve/server.py $*"
exec python3 terminal/serve/server.py "$@"
