"""The fork's Docker files stay consistent (tools/docker/Dockerfile.fork, fork-entrypoint.sh, the compose and .env samples, the two
fork workflows): the scripts parse, the build context keeps what the Dockerfile compiles, every setting the document lists is one the
entry point reads and the compose sample forwards, and the workflows pin their actions and never run on a pull request."""
from __future__ import annotations

import re
import shutil
import subprocess
import unittest
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[3]
DOCKER = REPO / "tools" / "docker"
DOCKERFILE = DOCKER / "Dockerfile.fork"
IGNORE = DOCKER / "Dockerfile.fork.dockerignore"
ENTRY = DOCKER / "fork-entrypoint.sh"
HEALTH = DOCKER / "fork-healthcheck.sh"
COMPOSE = REPO / "docker-compose.yml.sample"
ENV_SAMPLE = REPO / ".env.sample"
DOC = REPO / "docs" / "DOCKER_FORK.md"
SHIPPED_CONFIGS = DOCKER / "configs"
WORKFLOWS = [REPO / ".github" / "workflows" / "fork-docker.yml", REPO / ".github" / "workflows" / "fork-upstream-sync.yml"]
SH = shutil.which("sh")

# the settings the entry point documents in its header: NAME on a line that starts with "#   NAME"
HEADER_SETTING = re.compile(r"^#   ([A-Z][A-Z0-9_]+)(?: / ([A-Z][A-Z0-9_]+))?\s", re.M)


def entry_settings() -> set[str]:
    out: set[str] = set()
    for m in HEADER_SETTING.finditer(ENTRY.read_text(encoding="utf-8")):
        out.add(m.group(1))
        if m.group(2):
            out.add(m.group(2))
    out.discard("STRATA_")
    return out


def env_sample_keys() -> set[str]:
    keys = set()
    for line in ENV_SAMPLE.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^([A-Z][A-Z0-9_]+)=", line)
        if m:
            keys.add(m.group(1))
    return keys


class Scripts(unittest.TestCase):
    @unittest.skipIf(SH is None, "needs sh")
    def test_shell_scripts_parse(self):
        for script in (ENTRY, HEALTH):
            r = subprocess.run([SH, "-n", str(script)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, f"{script.name}: {r.stderr}")

    def test_no_bash_only_indirection(self):
        # the image runs the entry point with dash: ${!name} is a bad substitution there
        self.assertNotIn("${!", ENTRY.read_text(encoding="utf-8"))

    def test_scripts_use_unix_line_ends(self):
        for script in (ENTRY, HEALTH, DOCKERFILE):
            self.assertNotIn(b"\r\n", script.read_bytes(), script.name)

    def test_every_documented_setting_is_read_by_the_entry_point(self):
        body = ENTRY.read_text(encoding="utf-8").split("set -eu", 1)[1]
        for name in sorted(entry_settings()):
            self.assertRegex(body, r"\$\{?" + re.escape(name) + r"\b", f"{name} is in the header but never read")

    def test_the_entry_point_downloads_only_when_asked_or_missing(self):
        body = ENTRY.read_text(encoding="utf-8").split("set -eu", 1)[1]
        self.assertIn('[ "$MODEL_DOWNLOAD" = never ] && [ -n "$missing" ]', body)
        self.assertIn("hf download", body)
        self.assertLess(body.index('MODEL_DOWNLOAD=never'), body.index("hf download"), "the never-guard runs before the download")
        self.assertIn("Nothing was downloaded", body)
        # hf download ignores --include when file names are listed: the configs folder is fetched by a call of its own
        self.assertNotRegex(body, r'hf download "\$HF_REPO" \$files[^\n]*--include', "--include is ignored next to file names")
        self.assertRegex(body, r'hf download "\$HF_REPO" --include "configs/\*"')


class Dockerfile(unittest.TestCase):
    def test_two_stages_and_the_runtime_has_no_toolchain(self):
        text = DOCKERFILE.read_text(encoding="utf-8")
        froms = re.findall(r"^FROM\s+(\S+)(?:\s+AS\s+(\S+))?", text, re.M)
        self.assertEqual(len(froms), 2, froms)
        self.assertEqual(froms[0][1], "build")
        runtime = text.split("# ---- 2. the runtime image", 1)[1]
        for word in ("build-essential", "cmake", "ninja", "nvcc", "requirements-build"):
            self.assertNotIn(word, runtime, f"the runtime stage must not carry {word}")
        self.assertIn("COPY --from=build /src/build/strata", text)
        self.assertIn("COPY --from=build /src/build-vision/bin/strata-vision", text)

    def test_the_fork_flags_are_passed(self):
        text = DOCKERFILE.read_text(encoding="utf-8")
        self.assertIn("-DSTRATA_GEOMETRY=${GEOMETRY}", text)
        self.assertIn("-DSTRATA_WINDOW_MAX_T=${WINDOW_MAX_T}", text)
        self.assertIn("ARG GEOMETRY=q4_lite", text)
        self.assertIn("ARG WINDOW_MAX_T=64", text)
        self.assertRegex(text, r"ARG CUDA_IMAGE=nvidia/cuda:12\.8")

    def test_only_legacy_builder_syntax(self):
        text = DOCKERFILE.read_text(encoding="utf-8")
        self.assertNotIn("<<", text)
        self.assertNotIn("--mount=", text)

    def test_the_model_paths_point_into_the_volume(self):
        text = DOCKERFILE.read_text(encoding="utf-8")
        self.assertIn("ln -s /models/qwen4-gsq /app/qwen4-gsq", text)
        self.assertIn("ln -s /models/packs /app/packs", text)
        self.assertIn('VOLUME ["/models"]', text)

    def test_the_context_keeps_what_the_build_compiles(self):
        rules = [ln.strip() for ln in IGNORE.read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.startswith("#")]
        for needed in ("engine", "terminal", "tools", "/engine/", "/terminal/", "engine/third_party"):
            self.assertNotIn(needed, rules, f"{needed} is cut out of the context")
        for excluded in (".git", "/build/", "/packs/", "/models/", "*.gguf", ".env"):
            self.assertIn(excluded, rules)
        copied = re.findall(r"^COPY\s+(?!--from)(\S+)", DOCKERFILE.read_text(encoding="utf-8"), re.M)
        for src in copied:
            src = src.rstrip("/")
            self.assertTrue((REPO / src).exists(), f"COPY {src}: not in the repository")


class Compose(unittest.TestCase):
    def test_compose_forwards_every_entry_point_setting_the_env_sample_has(self):
        compose = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
        env = compose["services"]["strata"]["environment"]
        wanted = env_sample_keys() - {"STRATA_IMAGE", "STRATA_BIND", "STRATA_PORT", "STRATA_MODELS_DIR"}
        for key in sorted(wanted):
            self.assertIn(key, env, f".env.sample sets {key} but the compose sample does not forward it")
        for key in env:
            if key.startswith("STRATA_") or key == "TZ":
                continue
            self.assertIn(key, entry_settings(), f"compose forwards {key}, which the entry point does not read")

    def test_compose_has_the_gpu_and_the_volume(self):
        compose = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
        svc = compose["services"]["strata"]
        dev = svc["deploy"]["resources"]["reservations"]["devices"][0]
        self.assertEqual(dev["driver"], "nvidia")
        self.assertIn("gpu", dev["capabilities"])
        self.assertTrue(any(v.endswith(":/models") for v in svc["volumes"]), svc["volumes"])
        self.assertEqual(svc["stop_grace_period"], "2m")
        self.assertIn("127.0.0.1", svc["ports"][0])

    def test_an_empty_switch_in_env_reaches_the_container(self):
        # ${VAR:-d} puts the default back for an EMPTY value; ${VAR-d} only for an absent one. The engine switches and the pack
        # flag document "empty = the engine's own default", so the compose sample must use the colon-less form for them.
        text = COMPOSE.read_text(encoding="utf-8")
        for key in ("STRATA_NO_ARENA_THP", "STRATA_GDN_SPLIT", "STRATA_MOE_SH9", "PACK_COMPAT_BF16"):
            self.assertNotIn(f"${{{key}:-", text, f"{key}: the colon form would turn an empty .env value back into the default")
            self.assertRegex(text, rf"\${{{key}-[^}}]*}}", f"{key} is not forwarded with a colon-less default")

    def test_env_sample_has_no_inline_comment(self):
        # Docker Compose keeps "KEY=   # note" as the value "# note" when the value is empty (a comment after a non-empty value is
        # dropped): the first container start failed that way. Comments go on their own line.
        for n, line in enumerate(ENV_SAMPLE.read_text(encoding="utf-8").splitlines(), 1):
            if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", line):
                self.assertNotIn("#", line, f".env.sample:{n} has an inline comment; Docker Compose keeps it as the value when the value is empty")

    def test_entry_point_rejects_a_value_that_is_a_kept_comment(self):
        body = ENTRY.read_text(encoding="utf-8")
        self.assertIn('case "$v" in "#"*)', body)
        self.assertIn("an inline comment that Docker Compose kept as the value", body)
        self.assertIn("HF_TOKEN|API_KEY) shown=\"starts with '#'\"", body, "a secret's value is never printed")

    def test_env_sample_names_only_settings_something_reads(self):
        known = entry_settings() | {"STRATA_IMAGE", "STRATA_BIND", "STRATA_PORT", "STRATA_MODELS_DIR", "TZ",
                                    "STRATA_NO_ARENA_THP", "STRATA_GDN_SPLIT", "STRATA_MOE_SH9", "STRATA_BATCH_WIN_MAX"}
        for key in sorted(env_sample_keys()):
            self.assertIn(key, known, f".env.sample has {key}, which nothing reads")


class ShippedConfigs(unittest.TestCase):
    """Configs the image carries in /app/configs, beside the repository's configs/ folder."""

    def test_the_128k_batch_config_is_the_readme_batch_config_with_four_long_slots(self):
        import json
        cfg = json.loads((SHIPPED_CONFIGS / "strata-qwen4-gsq-iq3xxs-batch128k-uncensored.json").read_text(encoding="utf-8"))
        a = cfg["args"]
        self.assertEqual(a[a.index("--max-context") + 1], "131072")
        self.assertEqual(a[a.index("--batch") + 1], "4")
        self.assertEqual(a[a.index("--kv") + 1], "int8")
        self.assertIn("qwen4-gsq/Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-trunk40.gguf", a)   # the volume's layout, through the /app symlink
        self.assertEqual(cfg["cwd"], ".")

    def test_the_split_config_is_one_engine_over_the_cards_with_the_saved_ram_in_the_conversation_cache(self):
        import json
        cfg = json.loads((SHIPPED_CONFIGS / "strata-qwen4-gsq-iq3xxs-split128k-uncensored.json").read_text(encoding="utf-8"))
        a = cfg["args"]
        self.assertEqual(cfg["layer_split"], "auto", "the server turns this key into --layer-split: one engine, both cards")
        self.assertEqual(a[a.index("--max-context") + 1], "131072")
        self.assertEqual(a[a.index("--batch") + 1], "16")
        self.assertEqual(a[a.index("--conversation-cache-mib") + 1], "24576")
        self.assertEqual(a[a.index("--conversation-cache-slots") + 1], "16")   # the engine's default of 4 parks too few for 16 slots
        self.assertEqual(a[a.index("--ple-io") + 1], "ram")   # the n-gram table stays in RAM: the disk measured 0.5 ms a 4K read

    def test_the_256k_split_config_trades_slots_for_context_at_the_same_kv_budget(self):
        import json
        c128 = json.loads((SHIPPED_CONFIGS / "strata-qwen4-gsq-iq3xxs-split128k-uncensored.json").read_text(encoding="utf-8"))
        c256 = json.loads((SHIPPED_CONFIGS / "strata-qwen4-gsq-iq3xxs-split256k-uncensored.json").read_text(encoding="utf-8"))
        v = lambda cfg, flag: int(cfg["args"][cfg["args"].index(flag) + 1])   # noqa: E731
        self.assertEqual(c256["layer_split"], "auto")
        self.assertEqual(v(c256, "--max-context"), 262144)
        self.assertEqual(v(c256, "--batch"), 8)
        self.assertEqual(v(c128, "--max-context") * v(c128, "--batch"), v(c256, "--max-context") * v(c256, "--batch"),
                         "slots x context is the KV budget; both configs fit the same two cards")
        self.assertEqual(v(c256, "--conversation-cache-mib"), 40960)   # a dedicated inference VM: more than is free, so the engine's RAM floor is the only limit
        self.assertGreaterEqual(v(c256, "--conversation-cache-slots"), 8)
        rest = lambda cfg: [x for x in cfg["args"] if x not in ("--max-context", "--batch", "--conversation-cache-mib", "--conversation-cache-slots")
                            and not x.isdigit()]   # noqa: E731
        self.assertEqual(rest(c128), rest(c256), "the two split configs differ only in the knobs named here")

    def test_every_shipped_config_reaches_the_image_and_the_entry_point(self):
        names = sorted(p.name for p in SHIPPED_CONFIGS.glob("*.json"))
        self.assertTrue(names)
        self.assertIn("COPY tools/docker/configs/ /app/configs/", DOCKERFILE.read_text(encoding="utf-8"))
        ignore = IGNORE.read_text(encoding="utf-8")
        self.assertLess(ignore.index("strata-*.json"), ignore.index("!/tools/docker/configs/*.json"),
                        "the context drops strata-*.json: the shipped configs need the exception after it")
        body = ENTRY.read_text(encoding="utf-8")
        self.assertIn('/app/configs/$CONFIG', body)
        self.assertIn("tools/docker/configs/**", WORKFLOWS[0].read_text(encoding="utf-8"), "a config change must rebuild the image")
        doc = DOC.read_text(encoding="utf-8")
        for n in names:
            self.assertIn(n, doc, f"{n} is shipped but docs/DOCKER_FORK.md does not name it")


class Document(unittest.TestCase):
    def test_every_entry_point_setting_is_in_the_document(self):
        doc = DOC.read_text(encoding="utf-8")
        for name in sorted(entry_settings()):
            self.assertIn(f"`{name}`", doc, f"{name} is read by the entry point but docs/DOCKER_FORK.md does not list it")

    def test_the_document_names_the_files(self):
        doc = DOC.read_text(encoding="utf-8")
        for name in ("Dockerfile.fork", "docker-compose.yml.sample", ".env.sample", "fork-docker.yml", "fork-upstream-sync.yml"):
            self.assertIn(name, doc)


class Workflows(unittest.TestCase):
    def test_workflows_parse_and_never_run_on_pull_request(self):
        for wf in WORKFLOWS:
            data = yaml.safe_load(wf.read_text(encoding="utf-8"))
            on = data.get("on") or data.get(True)      # PyYAML reads a bare `on:` as True
            self.assertIsNotNone(on, wf.name)
            self.assertNotIn("pull_request", on, f"{wf.name} must not run pull-request code (a self-hosted runner may be in use)")
            self.assertNotIn("pull_request_target", on, wf.name)

    def test_every_action_is_pinned_to_a_commit(self):
        for wf in WORKFLOWS:
            for m in re.finditer(r"uses:\s*(\S+)", wf.read_text(encoding="utf-8")):
                ref = m.group(1)
                if ref.startswith("./"):
                    continue
                self.assertRegex(ref, r"@[0-9a-f]{40}$", f"{wf.name}: {ref} is not pinned to a commit")

    def test_the_build_runs_where_the_variable_says_and_pushes_to_the_owner(self):
        text = WORKFLOWS[0].read_text(encoding="utf-8")
        self.assertIn("vars.FORK_RUNNER", text)
        self.assertIn("ghcr.io/${{ github.repository_owner }}/strata", text)
        self.assertIn("tools/docker/Dockerfile.fork", text)
        # an unset input equals false in an expression: `inputs.push != false` skipped the push on every push event (run 48373346839)
        self.assertNotIn("inputs.push != false", text)
        self.assertIn("steps.tags.outputs.push == 'true'", text)

    def test_the_sync_never_force_pushes_and_calls_the_build(self):
        text = WORKFLOWS[1].read_text(encoding="utf-8")
        self.assertNotIn("--force", text)
        self.assertNotIn("push -f", text)
        self.assertIn("git merge --abort", text)
        self.assertIn("uses: ./.github/workflows/fork-docker.yml", text)
        self.assertIn("github_hosted: true", text, "the build the sync calls must stay off a self-hosted runner")
        self.assertIn("inputs.github_hosted && 'ubuntu-24.04'", WORKFLOWS[0].read_text(encoding="utf-8"))
        data = yaml.safe_load(text)
        on = data.get("on") or data.get(True)
        self.assertIn("schedule", on)


if __name__ == "__main__":
    unittest.main()
