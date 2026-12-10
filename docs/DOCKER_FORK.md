# The fork in Docker

Run this fork's Qwen4-35B-A3B GSQ-RCO server in a container on an NVIDIA card. The image is built from this repository's
source by GitHub Actions and published to `ghcr.io/tekgnosis-net/strata`. It follows the [README Quick Start](../README.md#quick-start):
the first start downloads the turnkey pack from Hugging Face into a volume, splits the trunk, builds the expert pack, and serves.
Later starts skip straight to serving.

This page is about the **fork image** (`tools/docker/Dockerfile.fork`). Upstream's images, which use the Terminal launcher and
upstream's model catalogue, are described in [DOCKER.md](DOCKER.md) and are unchanged here.

> **On this page:** [Start it](#start-it) · [Settings](#settings) · [Files you already have](#files-you-already-have) ·
> [Two cards](#two-cards-batching) · [Watch and stop](#watch-it-and-stop-it) · [The image and the CI](#how-the-image-is-built) ·
> [Build it yourself](#build-it-yourself) · [Troubleshooting](#troubleshooting)

## What you need

- Linux with Docker and the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html),
  or Docker Desktop on Windows with WSL 2 (NVIDIA cards pass through).
- An NVIDIA driver for CUDA 12.8 or newer (driver 570 or newer). The image is built for `sm_86` (RTX 3060 to 3090, A6000),
  `sm_89` (RTX 40) and `sm_120` (RTX 50).
- About 30 GB free in the volume for the IQ3_XXS pack: the 14 GB model, the 11 GB n-gram file, and the pack and trunk split
  made from them. Image: 2.1 GB (measured, the sm_86-only build; the three-architecture build is somewhat bigger).

## Start it

```sh
git clone https://github.com/tekgnosis-net/Strata.git && cd Strata     # or just download the two sample files
cp docker-compose.yml.sample docker-compose.yml
cp .env.sample .env                   # edit: STRATA_MODELS_DIR (tens of GB), HF_QUANT, CONFIG, API_KEY
docker compose up -d
docker compose logs -f                # the first start: download (resumable), trunk split, pack build, load
```

The port opens when the model is loaded. `docker ps` shows `starting` until then and `healthy` after. The API is
OpenAI- and Anthropic-compatible at `http://127.0.0.1:8080/v1`; the model name comes from `GET /v1/models`.

The same with plain `docker run`:

```sh
docker run -d --name strata-fork --gpus all -p 127.0.0.1:8080:8080 \
  --ulimit memlock=-1:-1 --shm-size 2g --stop-timeout 120 --restart unless-stopped \
  -v strata-fork-models:/models -e HF_QUANT=IQ3_XXS -e API_KEY=$(openssl rand -hex 24) \
  ghcr.io/tekgnosis-net/strata:fork-latest
```

What the options are for: `--ulimit memlock` lets the engine pin the RAM it uses, `--shm-size` gives it shared memory, and
`--stop-timeout 120` gives the model two minutes to unload (Docker's default 10 seconds is too short). Put no memory limit
on the container.

## Settings

Everything is an environment variable, read by `tools/docker/fork-entrypoint.sh`. `.env.sample` lists them all with the
defaults; `docker-compose.yml.sample` forwards them. The defaults are the README's 1x RTX 3090 setup.

| Variable | What it does | Default |
|---|---|---|
| `HF_REPO` | the Hugging Face repository of the turnkey pack | `alesha-pro/Qwen4-35B-A3B-GSQ-RCO-Uncensored-GGUF` |
| `HF_QUANT` | which quant of it: `IQ3_XXS` (14 GB, PPL 8.369) or `IQ3_S` (15 GB, PPL 8.539) | `IQ3_XXS` |
| `HF_FILES` | the files to download, space separated, instead of the README's list; `configs/*` always come along | the README's six files |
| `HF_REVISION` | branch, tag or commit of the repository | `main` |
| `HF_TOKEN` | a Hugging Face token, for a private or gated repository; never printed | none |
| `MODEL_DOWNLOAD` | `auto`: download the files that are not in the volume; `never`: stop with a message if one is missing, download nothing; `always`: run the download again (files that match are skipped) | `auto` |
| `CONFIG` | the server config: a file name from the repository's `configs/` folder or from the image's `/app/configs` (see [Long contexts](#long-contexts-on-two-cards)), or an absolute path inside the container to your own | `strata-qwen4-gsq-<quant>-1x3090-uncensored.json` |
| `HOST` / `PORT` | what the server listens on **inside** the container; the host side is `STRATA_BIND:STRATA_PORT` in `.env` | `0.0.0.0` / `8080` |
| `STRATA_MODELS_DIR` | (compose only) the host folder mounted at `/models`: the download, the trunk split and the expert pack, tens of GB | `./models` next to the compose file |
| `API_KEY` | the key clients send as `Authorization: Bearer`. Empty: no key, with a warning (fine on 127.0.0.1) | none |
| `REPLICAS` | data-parallel replicas over several cards (`2` with `GPUS=0,1`) | one engine |
| `GPUS` | card numbers as `nvidia-smi` lists them: `0` or `0,1` | the engine's choice |
| `EXTRA_ARGS` | more `server.py` options, appended as written | none |
| `PACK_COMPAT_BF16` | `1`: build the pack with `--compat-bf16` as the README does; `0`: without | `1` |
| `STRATA_NO_ARENA_THP`, `STRATA_GDN_SPLIT`, `STRATA_MOE_SH9` | the README's engine switches for 1x 3090 solo; an empty value hands the choice back to the engine | `1`, `16`, `0` |
| `STRATA_BATCH_WIN_MAX` | `24` for the README's batching numbers | the engine's default |
| `MODELS_DIR` | where the volume is mounted inside the container | `/models` |
| `TZ` | your time zone, for the log's times (compose only) | `UTC` |

Any other `STRATA_*` variable is passed to the engine as it is.

The container also takes a command: `serve` (the default), `prepare` (download and build the pack, then exit: warms a
volume on a machine without a card), `plan` (print what a start would do, download nothing), or any program in the image
(`docker run --rm IMAGE sh`).

## Files you already have

If the pack is already on disk (for example from `hf download` as in the README), mount it and turn the download off:

```sh
docker run ... -v /srv/qwen4-gsq:/models/qwen4-gsq:ro -v strata-fork-models:/models -e MODEL_DOWNLOAD=never ...
```

The folder has to hold the files the README downloads, with the `configs/` folder beside them. A missing file stops the start at
once with its name, and nothing is downloaded. The trunk split and the pack are written into the volume, so a read-only mount is
fine for the download folder as long as the trunk split (`...-trunk40.gguf`) is already in it; otherwise mount it read-write.

What is in the volume: `qwen4-gsq/` (the download and the trunk split), `packs/qwen4-gsq-<quant>/` (the expert pack and its
tokenizer, with a `.done` marker once complete).

## Two cards (batching)

```ini
# .env
CONFIG=strata-qwen4-gsq-iq3xxs-batch-uncensored.json
REPLICAS=2
GPUS=0,1
STRATA_GDN_SPLIT=
STRATA_MOE_SH9=
STRATA_BATCH_WIN_MAX=24
```

This mirrors the README's "2x RTX 3090 Continuous Batching" command. Compose's `count: all` gives the container both cards.
The empty lines matter: an empty engine switch tells the entry point to leave that setting to the engine. The compose sample
forwards those switches with `${VAR-default}` (no colon) so that an empty value in `.env` stays empty; `${VAR:-default}`
would put the README's solo value back.

### Long contexts on two cards

The README's batch config gives each card 16 slots of 8K. The image ships a second one, `tools/docker/configs/`
`strata-qwen4-gsq-iq3xxs-batch128k-uncensored.json`, with 4 slots of 128K per card: the same config with `--max-context 131072`
and `--batch 4`. The KV cache is what the slots share, so fewer, longer slots cost the same VRAM. Set
`CONFIG=strata-qwen4-gsq-iq3xxs-batch128k-uncensored.json` with the two-card settings above.

Measured on 2x RTX 3090 (24 GB), GSQ-RCO-IQ3_XXS, all 10,240 experts resident, 8 requests of 73K tokens at once, 1,200 tokens
each in the answer, 2026-12-10:

| What | Measured |
|---|---|
| VRAM at the peak | 22.9 GB a card (a fifth 128K slot does not fit) |
| Cold prefill, 4 prompts a card | the first answer starts after 32 s, the last after 122 s (about 2,400 tok/s a card; prompts are prefilled one at a time) |
| Warm prefill, the same prompts again | 0.3 to 9 s (the conversation cache) |
| Decode with all 8 streams active | 32 to 59 tok/s a stream, 223 tok/s in all |

For comparison the 8K config reaches 967 tok/s in all with 32 streams: a long context makes every decode step attend over
tens of thousands of tokens for each slot. Pick the config by what your clients send.

### One engine over two cards (the layer split)

`strata-qwen4-gsq-iq3xxs-split128k-uncensored.json` runs one engine across both cards instead of two replicas: the config
has `"layer_split": "auto"`, which the server turns into `--layer-split`, and each card holds half the layers with the experts
of those layers. Set it with `REPLICAS` empty and `GPUS=0,1`. Two things follow from the one process:

- **Half the RAM.** One copy of the experts (15 GB) and one locked n-gram table (11 GB) instead of two of each: the container
  starts at 17 GB instead of 34 GB. The config gives the saved RAM to the conversation cache, `--conversation-cache-mib 24576`
  with `--conversation-cache-slots 16`, so a parked 128K conversation resumes without a new prefill.
- **Twice the slots.** Each card caches 5,120 experts (5.2 GB) instead of all 10,240 (11.3 GB), and the freed VRAM holds 8
  more 128K slots: 16 in all, where two replicas fit 4 each.

Measured on the same 2x RTX 3090, GSQ-RCO-IQ3_XXS, 2026-12-10, requests of 73K tokens with 1,200-token answers:

| What | Two replicas, 8 slots | One engine, split, 16 slots |
|---|---|---|
| RAM at start | 34 GB | 17 GB (40 GB after the tests, the conversation cache full) |
| VRAM | 22.9 GB a card | 21.7 and 22.6 GB |
| Decode, 8 streams | 223 tok/s in all, 32 to 59 a stream | 269 tok/s in all, 34 to 56 a stream |
| Decode, 16 streams | does not fit | 349 tok/s in all, 23 to 33 a stream |
| Cold prefill, 8 prompts | the last starts after 122 s (two cards in parallel) | the last starts after 150 s (one pipeline) |
| Warm prefill | 0.3 to 9 s | 1 to 20 s |
| Short prompts, 8 streams, 200 tokens | | 196 tok/s in all |

The pipeline costs about a fifth of the cold prefill speed, because the two cards take turns on each prompt instead of each
reading its own. Everything else is better or equal. The n-gram table stays in RAM (`--ple-io ram`) on purpose: the disk under
`/data` here, a ZFS zvol through virtio, measured 306 MB/s sequential and 0.5 ms a random 4K read, too slow to read the table
during decode.

### 256K on two cards

`strata-qwen4-gsq-iq3xxs-split256k-uncensored.json` is the split config with `--max-context 262144` and `--batch 8`: the same
KV budget spent as 8 slots of 256K instead of 16 of 128K. The maximum is a ceiling, not a cost: a short request runs at the same
speed in either config, so the choice is only how many requests you need in flight at once against how long the longest may be.
Its conversation cache is `--conversation-cache-mib 40960` with 24 parked conversations, sized for a dedicated inference VM: that
is more than this 70 GB PC has free, and the engine's RAM floor (`--conversation-cache-min-free-mib`, 2,560 MiB) is what stops
the parking. A parked 256K conversation holds about 3 GB.

Measured on the same 2x RTX 3090, GSQ-RCO-IQ3_XXS, 2026-12-10, 8 requests of 200K tokens at once:

| What | Measured |
|---|---|
| VRAM | 22.1 and 23.0 GB |
| RAM | 17 GB at start, 40 GB with the 8 conversations parked |
| Cold prefill, 8 prompts of 200K | the first answer starts after 96 s, the last after 446 s (about 3,600 tok/s, one prompt at a time) |
| Warm prefill, the same prompts again | 3 to 21 s |
| Decode with 8 streams of 200K, 1,200-token answers | 29 to 51 tok/s a stream, 229 tok/s in all |
| Short prompts, 8 streams, 200 tokens, idle engine | 190 tok/s in all (the 128K config: 196) |

Eight 200K prompts arriving together is the worst case: prefill is sequential, so the last one waits seven minutes for its first
token. Spread out, or repeated from the conversation cache, the same prompts start in seconds.

## Watch it and stop it

```sh
docker compose logs -f              # what it is doing
docker ps                           # healthy once the model is loaded
docker compose stop                 # unloads the model, frees the graphics memory (give it the 2 minute grace period)
docker compose pull && docker compose up -d     # a newer image; the volume and the pack are kept
```

The health check asks `GET /v1/models` with the key every 30 seconds, after a 3 hour start period for the first download.

## How the image is built

Two GitHub Actions workflows in this repository, both off by default on pull requests:

- **`fork-docker.yml`** builds `tools/docker/Dockerfile.fork` and pushes `ghcr.io/<owner>/strata:fork-latest`,
  `:fork-<YYYYMMDD>` and `:fork-<sha>`. It runs on a push to `main` that changes the engine, the server, the tools or the
  Docker files, by hand from the Actions tab (with a choice of CUDA architectures and a build-only switch), and after an
  upstream merge. The layer cache lives in `ghcr.io/<owner>/strata:fork-buildcache`.
- **`fork-upstream-sync.yml`** runs daily at 03:17 UTC. It fetches `alesha-pro/Strata` `main`, merges it into `main` when it is
  ahead, pushes, and runs the build. A merge that conflicts is aborted and not pushed; one issue labelled
  `upstream-sync-conflict` names the files and the waiting commits, and is closed by the next clean run. It never force-pushes.

Repository variables (Settings, Secrets and variables, Actions, Variables):

| Variable | What it does | Default |
|---|---|---|
| `FORK_RUNNER` | where the image build runs, as a JSON list of runner labels, for example `["self-hosted","linux","x64","gpu"]` | GitHub's `ubuntu-24.04` |
| `FORK_UPSTREAM` | the repository to merge from | `alesha-pro/Strata` |
| `FORK_UPSTREAM_BRANCH` | its branch | `main` |

On GitHub's 4-core runner the first build of three CUDA architectures takes over an hour (not measured; the job allows five hours).
A self-hosted runner builds in minutes. Before pointing `FORK_RUNNER` at your own machine, read GitHub's warning about self-hosted
runners on public repositories: these two workflows never run on `pull_request`, and the build that the daily upstream merge
starts always runs on GitHub's ephemeral runner, whatever `FORK_RUNNER` says. Only a push you make yourself, or a run you
start by hand, uses your machine. Code merged from upstream still runs there the next time you push, so read the merge commits.

### A self-hosted runner

A machine of your own with Docker and an NVIDIA card builds the image in minutes and can run the GPU smoke test. What was
done on the maintainer's build host, as a recipe (no root needed when the user is in the `docker` group and may linger):

```sh
mkdir -p ~/actions-runner && cd ~/actions-runner
curl -fsSL -o runner.tar.gz https://github.com/actions/runner/releases/download/v2.338.2/actions-runner-linux-x64-2.338.2.tar.gz
sha256sum runner.tar.gz        # compare with the digest on the release page, then:
tar xzf runner.tar.gz && rm runner.tar.gz
token=$(gh api -X POST repos/<owner>/Strata/actions/runners/registration-token -q .token)
./config.sh --unattended --url https://github.com/<owner>/Strata --token "$token" --name "$(hostname)" --labels gpu,cuda --work _work
```

Keep it running as a user service (`~/.config/systemd/user/github-runner-strata.service` with `ExecStart=.../run.sh`,
`Restart=always`, `KillSignal=SIGINT`; then `systemctl --user enable --now github-runner-strata` and `loginctl enable-linger`).
Point the builds at it: `gh variable set FORK_RUNNER --body '["self-hosted","Linux","X64","gpu"]'`. Turn on
"Require approval for all external contributors" under Settings, Actions, General, so no pull request from a stranger can
reach the machine; the fork workflows do not run on pull requests anyway.

The package has to be public for `docker pull` without a login: after the first push, open the package on GitHub
(Packages, `strata`, Package settings) and set its visibility.

## Build it yourself

```sh
docker build -f tools/docker/Dockerfile.fork -t strata:fork .                                 # sm_86 + sm_89 + sm_120
docker build -f tools/docker/Dockerfile.fork -t strata:fork --build-arg CUDA_ARCHITECTURES=86 .   # one card: much faster
STRATA_IMAGE=strata:fork docker compose up -d
```

Build arguments: `CUDA_ARCHITECTURES` (default `86;89;120`), `GEOMETRY` (default `q4_lite`), `WINDOW_MAX_T` (default `64`),
`CUDA_IMAGE` (default `nvidia/cuda:12.8.1-devel-ubuntu24.04`) and `RUNTIME_IMAGE` (default `ubuntu:24.04`). The build stage
compiles with the CUDA toolkit; only `build/strata`, `build-vision/bin/strata-vision`, the three CUDA libraries they link
(cudart, cuBLAS, cuBLASLt: 0.85 GB, collected by `tools/packaging/collect_libs.py`), the Python server and its tools reach the
runtime image. The host's driver supplies `libcuda`. The build checks that every library the binaries need resolves inside the
image and that the server imports. Measured on this layout: 2.12 GB for the sm_86-only image, against 6.11 GB when the
runtime was based on `nvidia/cuda:12.8.1-runtime-ubuntu24.04`.

The tests for these files: `python -m pytest terminal/tests/terminal/test_docker_fork.py`.

## Troubleshooting

**`HF_FILES is '# leave empty ...': an inline comment that Docker Compose kept as the value`** (or the download asks for files named
`#`, `leave`, `empty`). Docker Compose drops a `# comment` after a value, but keeps it **as** the value when the value before it is
empty: `CONFIG=   # note` gives `CONFIG` the text `# note`. In `.env` put every comment on its own line, as `.env.sample` does.

**`MODEL_DOWNLOAD=never, but these files are not in /models/qwen4-gsq`.** Mount the folder with the files (see
[Files you already have](#files-you-already-have)), or set `MODEL_DOWNLOAD=auto`.

**`the config ... is not there`.** `CONFIG` names a file in the repository's `configs/` folder; the message lists what is there.
For your own config give an absolute path inside the container and mount the file.

**`no NVIDIA device is visible in the container`.** Start it with `--gpus all` (Docker) or `--device nvidia.com/gpu=all` (Podman),
and install the NVIDIA Container Toolkit on the host.

**The first start seems stuck.** `docker compose logs -f` shows the download's progress. Stopping and starting again continues
where it stopped. The pack build that follows takes a few minutes and prints little.

**`docker stop` ended with exit code 137.** The model was still unloading when Docker's time ran out. Use the sample's
`stop_grace_period: 2m` or `--stop-timeout 120`.

**The image does not match the card.** The published image carries `sm_86`, `sm_89` and `sm_120`. For another card build it
yourself with its architecture (`--build-arg CUDA_ARCHITECTURES=75` for RTX 20, for example); the fork's kernels are tuned for
`sm_86` and newer.
