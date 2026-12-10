"""Floor 2 — the worker's Claude login comes only from the dedicated service dir.

User ruling (docs/decisions.md 2026-10-10, R-025): the claude_code worker gets
its CLI login from ``STUDYAIO_CLAUDE_LOGIN_DIR`` (default
``/opt/studyaio/claude-login``), read-only, and never from the operator's
personal ``~/.claude``, whose session transcripts, history and plugins must not
be visible to a root process that feeds untrusted lecture text to ``claude -p``.

These are static checks over every tracked compose file, so a new service or
overlay that mounts a Claude directory fails here before it ships:

* only the AI worker pools in ``CLAUDE_LOGIN_SERVICES`` (``worker`` and, since the
  GL#51 queue split, ``worker-ondemand``) mount anything Claude-related; api, beat,
  ``worker-maintenance`` and the rest get nothing, and a new service fails until it
  is listed here with a reason (``test_floor2_worker_pool_credentials`` ties the
  list to the queues each pool consumes);
* every such mount is sourced from the dedicated-dir variable, read-only, onto
  one of three known targets (no directory overlay onto ``/root/.claude``);
* a file that pins ``.credentials.json`` is always paired with the directory
  mount at ``/run/claude-host`` and ``CLAUDE_HOST_CREDENTIALS_FILE`` pointing
  into it, so the GL#8 retry re-reads a path that tracks rename-over refreshes
  instead of the single-file mount's pinned inode;
* IMG-02: a pool whose image CI builds with ``INSTALL_CLAUDE_CLI=false`` (the
  slim api image) may drop the login paths but never repoint them, and mounts
  no login at all; the Dockerfile default keeps the CLI, and only the slim CI
  build turns it off;
* no compose file or ``.env.example`` line still names ``CLAUDE_CONFIG_DIR`` or
  ``~/.claude`` as a mount source.

The setup script is exercised for real: it must refuse root, create the dir
0700 with an empty ``settings.json``, and never copy credentials in.
"""

from __future__ import annotations

import os
import pathlib
import re
import shutil
import subprocess
import tempfile

import pytest
import yaml

from tests.safety._source import SERVICE_ROOT

REPO_ROOT = SERVICE_ROOT.parents[1]

LOGIN_VAR = "${STUDYAIO_CLAUDE_LOGIN_DIR:-/opt/studyaio/claude-login}"
HOST_DIR_TARGET = "/run/claude-host"
ALLOWED_TARGETS = {
    HOST_DIR_TARGET: "",
    "/root/.claude/.credentials.json": "/.credentials.json",
    "/root/.claude/settings.json": "/settings.json",
}
BASE = "docker-compose.yml"

#: The only compose services that may see the Claude login (the mounts and the
#: ``CLAUDE_HOST_*`` paths). Exact names, so ``worker-maintenance``, ``api``,
#: ``beat``, ``ui`` and any service added later fail until listed here.
#: ``worker`` consumes ``pipeline`` (classify, summarize, assets and courseops
#: call the agent); ``worker-ondemand`` consumes ``ai_ondemand`` (targeted
#: generation and concept extraction call the agent). M33-S3-SAFETY-059, GL#51.
CLAUDE_LOGIN_SERVICES = frozenset({"worker", "worker-ondemand"})


class _Tagged:
    """A YAML node carrying a compose merge tag (``!override``, ``!reset``)."""

    def __init__(self, tag: str, value: object) -> None:
        self.tag = tag
        self.value = value


class _ComposeLoader(yaml.SafeLoader):
    """SafeLoader that keeps compose's custom tags instead of failing on them."""


def _construct_tagged(loader: yaml.SafeLoader, suffix: str, node: yaml.Node) -> _Tagged:
    if isinstance(node, yaml.SequenceNode):
        value: object = loader.construct_sequence(node, deep=True)
    elif isinstance(node, yaml.MappingNode):
        value = loader.construct_mapping(node, deep=True)
    else:
        value = loader.construct_scalar(node)
    return _Tagged(suffix, value)


_ComposeLoader.add_multi_constructor("!", _construct_tagged)


def _untag(value: object) -> object:
    return value.value if isinstance(value, _Tagged) else value


def _compose_files() -> list[pathlib.Path]:
    out = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "ls-files", "-z"],
        capture_output=True,
        check=True,
    ).stdout
    files = [
        REPO_ROOT / p.decode()
        for p in out.split(b"\0")
        if p and re.search(r"(^|/)docker-compose[^/]*\.ya?ml$", p.decode())
    ]
    if not files:
        pytest.fail(f"Floor 2: no tracked compose file under {REPO_ROOT}; not a checkout?")
    return sorted(files)


def _load(path: pathlib.Path) -> dict:
    return yaml.load(path.read_text(), Loader=_ComposeLoader) or {}  # noqa: S506 - SafeLoader subclass


_SHORT = re.compile(r"^(?P<src>(?:\$\{[^}]*\}|[^:$])*):(?P<dst>[^:]+)(?::(?P<mode>[\w,]+))?$")


def _volumes(service: dict) -> list[tuple[str, str, str]]:
    """``(source, target, mode)`` for every bind/volume entry of a service."""
    result = []
    for entry in _untag(service.get("volumes")) or []:
        if isinstance(entry, dict):
            mode = "ro" if entry.get("read_only") else "rw"
            result.append((str(entry.get("source", "")), str(entry.get("target", "")), mode))
            continue
        m = _SHORT.match(str(entry))
        if not m:
            result.append(("", str(entry), "rw"))
            continue
        result.append((m["src"], m["dst"], m["mode"] or "rw"))
    return result


def _is_claude(source: str, target: str) -> bool:
    return "claude" in source.lower() or "claude" in target.lower()


def _environment(service: dict) -> tuple[dict[str, str], bool]:
    """The service's environment as a dict, and whether it is ``!override``-tagged."""
    raw = service.get("environment")
    overridden = isinstance(raw, _Tagged)
    raw = _untag(raw) or {}
    if isinstance(raw, list):
        raw = dict(item.split("=", 1) if "=" in item else (item, "") for item in raw)
    return {str(k): str(v) for k, v in raw.items()}, overridden


def _cases() -> list[tuple[str, str, tuple[str, str, str]]]:
    cases = []
    for path in _compose_files():
        for name, service in (_load(path).get("services") or {}).items():
            for vol in _volumes(service or {}):
                if _is_claude(vol[0], vol[1]):
                    cases.append((path.relative_to(REPO_ROOT).as_posix(), name, vol))
    return cases


# ── IMG-02: which services ship the Claude CLI ───────────────────────────
#
# The slim api image (``INSTALL_CLAUDE_CLI=false``) has no ``claude`` binary, so a
# pool running it has no use for the login paths and may drop them. Which image
# is slim is read from the tracked CI file, never from a list of compose file
# names here: an overlay is exempt only because the image it runs is built
# without the CLI, so a future overlay on the full image stays pinned.

CI_FILE = REPO_ROOT / ".gitlab-ci.yml"
API_DOCKERFILE = SERVICE_ROOT / "Dockerfile"
API_BUILD_CONTEXT = "services/app"
CLI_ARG = "INSTALL_CLAUDE_CLI"
_CI_CLI_ARG = re.compile(rf"--build-arg[ =]{CLI_ARG}=(\S+)")
_MISSING = object()


def _ci_api_images() -> dict[str, bool]:
    """``IMAGE_NAME`` -> ships the CLI, for every CI job that builds the api image.

    An image name built twice counts as shipping the CLI if either build does,
    so a name collision can only narrow the exemption, never widen it.
    """
    images: dict[str, bool] = {}
    for job in _load(CI_FILE).values():
        variables = _untag(job.get("variables")) if isinstance(job, dict) else None
        if not isinstance(variables, dict) or "IMAGE_NAME" not in variables:
            continue
        if str(variables.get("BUILD_CONTEXT", "")).rstrip("/") != API_BUILD_CONTEXT:
            continue
        values = _CI_CLI_ARG.findall(str(variables.get("EXTRA_BUILD_ARGS") or ""))
        ships = all(v.strip("\"'") == "true" for v in values)  # absent -> Dockerfile default
        name = str(variables["IMAGE_NAME"])
        images[name] = images.get(name, False) or ships
    return images


def _slim_images() -> frozenset[str]:
    return frozenset(name for name, ships in _ci_api_images().items() if not ships)


def _image_repo(image: object) -> str:
    """``ghcr.io/${OWNER:-x}/studyaio-api-slim:${TAG:-latest}`` -> ``studyaio-api-slim``."""
    last = str(image or "").rsplit("/", 1)[-1]
    return last.split("@", 1)[0].split(":", 1)[0]


def _raw_env(service: dict) -> tuple[dict[str, object], bool]:
    """The environment with values untouched (``None`` = pass-through, ``_Tagged`` = reset)."""
    raw = service.get("environment")
    overridden = isinstance(raw, _Tagged)
    raw = _untag(raw) or {}
    if isinstance(raw, list):
        raw = dict(item.split("=", 1) if "=" in item else (item, None) for item in map(str, raw))
    return {str(k): v for k, v in raw.items()}, overridden


class _Effective:
    """A service as compose runs it with one file layered on base (base alone for base).

    A later overlay (``docker-compose.production.yml`` sits on the self-host
    one) is still read against base alone; each file is checked on its own.
    """

    def __init__(self, path: pathlib.Path, name: str) -> None:
        own = (_load(path).get("services") or {}).get(name) or {}
        base = {}
        if path.relative_to(REPO_ROOT).as_posix() != BASE:
            base = (_load(REPO_ROOT / BASE).get("services") or {}).get(name) or {}

        def pick(key: str) -> object:
            if key in own:
                value = own[key]
                return None if isinstance(value, _Tagged) and value.tag == "reset" else value
            return base.get(key)

        self.image = _untag(pick("image"))
        self.build = _untag(pick("build"))
        self.pull_policy = str(_untag(pick("pull_policy")) or "")

        env, overridden = _raw_env(own)
        merged = {} if overridden else _raw_env(base)[0]
        for key, value in env.items():
            if isinstance(value, _Tagged) and value.tag == "reset":
                merged.pop(key, None)
            else:
                merged[key] = value
        self.env = merged

        own_vols = own.get("volumes")
        if isinstance(own_vols, _Tagged):
            vols = [] if own_vols.tag == "reset" else _volumes(own)
        else:
            vols = _volumes(base) + _volumes(own)
        self.claude_mounts = [v for v in vols if _is_claude(v[0], v[1])]

    def build_args_cli(self) -> object:
        args = self.build.get("args") if isinstance(self.build, dict) else None
        if isinstance(args, list):
            args = dict(a.split("=", 1) if "=" in a else (a, None) for a in map(str, args))
        return (args or {}).get(CLI_ARG, _MISSING)

    def runs_slim_image(self, slim: frozenset[str]) -> bool:
        """The image named is a CLI-less build (whatever else the service says)."""
        return _image_repo(self.image) in slim if self.image else False

    def ships_cli(self, slim: frozenset[str]) -> bool:
        """False only when what this service runs is provably built without the CLI.

        The image must be a slim one, and compose must not build it from the
        Dockerfile default instead: with a ``build:`` still in effect, only
        ``pull_policy: always`` or ``INSTALL_CLAUDE_CLI=false`` in its args keeps
        a local full build from being tagged with the slim name.
        """
        if not self.runs_slim_image(slim):
            return True
        if not self.build:
            return False
        if self.pull_policy == "always":
            return False
        return str(self.build_args_cli()).lower() != "false"


def _services(path: pathlib.Path) -> list[str]:
    return sorted((_load(path).get("services") or {}).keys())


def test_floor2_compose_volume_parser_reads_the_dedicated_dir_mounts():
    """Guard the guard: the parser sees each AI pool's three Claude mounts in base."""
    base = [c for c in _cases() if c[0] == BASE]
    for svc in sorted(CLAUDE_LOGIN_SERVICES):
        targets = sorted(vol[1] for _f, s, vol in base if s == svc)
        assert targets == sorted(ALLOWED_TARGETS), (
            f"expected {svc}'s three dedicated-dir mounts in {BASE}, parsed {base}"
        )


def test_floor2_only_the_ai_worker_pools_mount_a_claude_login():
    """api, beat, worker-maintenance, ui, db, redis and any new service see no login."""
    leaks = [
        f"{f}: {svc} mounts {vol}" for f, svc, vol in _cases() if svc not in CLAUDE_LOGIN_SERVICES
    ]
    assert not leaks, (
        f"Floor 2 (R-025): a service outside {sorted(CLAUDE_LOGIN_SERVICES)} mounts a "
        "Claude login:\n" + "\n".join(leaks)
    )


def test_floor2_claude_mounts_come_only_from_the_dedicated_dir_read_only():
    """Never ``~/.claude`` or ``CLAUDE_CONFIG_DIR``; never writable; never a dir overlay."""
    bad = []
    for f, svc, (src, dst, mode) in _cases():
        suffix = ALLOWED_TARGETS.get(dst)
        if suffix is None:
            bad.append(f"{f}: {svc} mounts onto unexpected target {dst!r}")
        elif src != LOGIN_VAR + suffix:
            bad.append(f"{f}: {svc} mounts {dst} from {src!r}, not {LOGIN_VAR + suffix!r}")
        if "ro" not in mode.split(","):
            bad.append(f"{f}: {svc} mounts {dst} writable ({mode!r})")
    assert not bad, "Floor 2 (R-025): Claude login mount outside the ruling:\n" + "\n".join(bad)


def test_floor2_pinned_credentials_file_is_paired_with_the_tracking_dir_mount():
    """GL#8: a single-file ``.credentials.json`` mount pins an inode.

    The host replaces the file by rename on refresh or re-login, so the
    container's copy goes stale for good. The adapter's one retry reads
    ``CLAUDE_HOST_CREDENTIALS_FILE``, which must point into the directory
    mount at ``/run/claude-host`` (a directory bind tracks renames), and the
    variable must survive every overlay's merge.

    IMG-02: a pool whose image is built without the CLI (see ``_Effective``)
    may drop the variable, since nothing in it reads a login. It may never
    repoint it. Base compose builds the full image, so it is never exempt.
    """
    per_service: dict[tuple[str, str], set[str]] = {}
    for f, svc, (_src, dst, _mode) in _cases():
        per_service.setdefault((f, svc), set()).add(dst)
    for (f, svc), targets in per_service.items():
        if "/root/.claude/.credentials.json" in targets:
            assert HOST_DIR_TARGET in targets, (
                f"{f}: {svc} pins .credentials.json without the {HOST_DIR_TARGET} dir mount; "
                "the GL#8 retry would re-read the same stale inode"
            )

    want = f"{HOST_DIR_TARGET}/.credentials.json"
    base_services = _load(REPO_ROOT / BASE)["services"]
    for svc in sorted(CLAUDE_LOGIN_SERVICES):
        base_env, _ = _environment(base_services[svc])
        assert base_env.get("CLAUDE_HOST_CREDENTIALS_FILE") == want, (
            f"{BASE}: {svc} CLAUDE_HOST_CREDENTIALS_FILE must be {want!r}, "
            f"got {base_env.get('CLAUDE_HOST_CREDENTIALS_FILE')!r}"
        )
    slim = _slim_images()
    bad = []
    for path in _compose_files():
        rel = path.relative_to(REPO_ROOT).as_posix()
        for svc in sorted(CLAUDE_LOGIN_SERVICES & set(_services(path))):
            eff = _Effective(path, svc)
            value = eff.env.get("CLAUDE_HOST_CREDENTIALS_FILE", _MISSING)
            if value is _MISSING and not eff.ships_cli(slim):
                continue  # IMG-02: no CLI in this image, nothing reads the login
            if value != want:
                shown = "dropped" if value is _MISSING else repr(value)
                bad.append(f"{rel}: {svc} CLAUDE_HOST_CREDENTIALS_FILE is {shown}, want {want!r}")
    assert not bad, "Floor 2 (GL#8):\n" + "\n".join(bad)


def test_floor2_the_api_dockerfile_installs_the_claude_cli_by_default():
    """IMG-02: ``ARG INSTALL_CLAUDE_CLI=true`` in the final stage guards the CLI install.

    Self-host and dev build or pull this Dockerfile with no build arg. A default
    flipped to ``false``, a second ``ARG`` overriding it, or an inverted guard
    would ship them an image without the CLI and nothing else would notice.
    """
    text = API_DOCKERFILE.read_text()
    joined = re.sub(r"\\\n", " ", text)
    instructions = [ln.strip() for ln in joined.splitlines() if ln.strip() and ln.strip()[0] != "#"]
    final = max(i for i, ln in enumerate(instructions) if re.match(r"FROM\s", ln, re.I))
    stage = instructions[final:]

    decls = [ln for ln in instructions if re.match(rf"ARG\s+{CLI_ARG}\b", ln, re.I)]
    assert len(decls) == 1, f"Floor 2 (IMG-02): want one ARG {CLI_ARG}, found {decls}"
    m = re.fullmatch(rf"ARG\s+{CLI_ARG}=[\"']?(\w*)[\"']?", decls[0], re.I)
    assert m and m[1] == "true", (
        f"Floor 2 (IMG-02): the Dockerfile default must keep the CLI, got {decls[0]!r}"
    )
    assert decls[0] in stage, f"ARG {CLI_ARG} is not in the final stage, so it is not in scope"

    installs = [ln for ln in stage if "@anthropic-ai/claude-code" in ln]
    assert len(installs) == 1, f"expected one CLI install RUN in the final stage, got {installs}"
    guard = re.search(
        rf"if \[ \"\${{?{CLI_ARG}}}?\" = \"true\" \]; then(?P<body>.*?)\belse\b", installs[0]
    )
    assert guard and "@anthropic-ai/claude-code" in guard["body"], (
        f'Floor 2 (IMG-02): the CLI install is not the `= "true"` branch: {installs[0]!r}'
    )
    assert stage.index(decls[0]) < stage.index(installs[0]), "ARG declared after its use"


# A value assigned to the build arg anywhere: ``ARG X=v``, ``--build-arg X=v``,
# a compose ``args`` entry ``X: v`` / ``- X=v``. A ``$X`` / ``${X}`` use is not one.
_CLI_ASSIGN = re.compile(rf"(?<![\w${{]){CLI_ARG}\s*[=:]\s*[\"']?(\w+)")


def test_floor2_only_the_slim_ci_build_turns_the_claude_cli_off():
    """IMG-02: one CI job builds the api image without the CLI, under its own name.

    Every tracked file outside docs and tests is scanned, so a compose ``build.args``,
    a Makefile or a script that turns the CLI off fails here. The slim name must
    differ from every full build's, or the full image's tag would be overwritten.
    """
    out = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "grep", "-n", "-I", CLI_ARG, "--", ".", ":!docs", ":!*.md"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout
    off = []
    for hit in out.splitlines():
        rel, _n, line = hit.split(":", 2)
        if rel.startswith("services/app/tests/") or line.lstrip().startswith("#"):
            continue
        off += [f"{rel}: {line.strip()}" for v in _CLI_ASSIGN.findall(line) if v != "true"]
    ci = CI_FILE.relative_to(REPO_ROOT).as_posix()
    assert len(off) == 1 and off[0].startswith(f"{ci}: "), (
        f"Floor 2 (IMG-02): {CLI_ARG} may be turned off only by the slim CI build; found {off}"
    )

    images = _ci_api_images()
    slim = sorted(n for n, ships in images.items() if not ships)
    full = sorted(n for n, ships in images.items() if ships)
    assert len(slim) == 1, f"Floor 2 (IMG-02): want one slim api image, CI builds {images}"
    assert full, f"no CI job builds the api image with the CLI; parsed {images}"


#: The only compose files that may run the slim image. Adding one is a floor-2
#: review: self-host and dev must keep the CLI their operators can opt into.
SLIM_IMAGE_FILES = frozenset({"docker-compose.prod.yml"})


def test_floor2_no_stack_that_mounts_a_claude_login_runs_the_slim_image():
    """IMG-02: the slim image runs only where no Claude login is mounted.

    A login mounted into a pool with no CLI is a credential with no consumer,
    readable by anything that compromises the pool. Also: only the files in
    ``SLIM_IMAGE_FILES`` use the slim image, so self-host and dev keep the CLI,
    and the base AI pools ship it (guarding the classifier itself).
    """
    slim = _slim_images()
    assert slim, "no slim api image found in CI, so this pin proves nothing"
    bad, users = [], set()
    for path in _compose_files():
        rel = path.relative_to(REPO_ROOT).as_posix()
        for svc in _services(path):
            eff = _Effective(path, svc)
            if not eff.runs_slim_image(slim):
                continue
            users.add(rel)
            if eff.claude_mounts:
                bad.append(f"{rel}: {svc} runs a slim image and mounts {eff.claude_mounts}")
    assert not bad, "Floor 2 (IMG-02):\n" + "\n".join(bad)
    assert users <= SLIM_IMAGE_FILES, (
        f"Floor 2 (IMG-02): {sorted(users - SLIM_IMAGE_FILES)} run the slim image (no CLI); "
        f"only {sorted(SLIM_IMAGE_FILES)} may"
    )
    for svc in sorted(CLAUDE_LOGIN_SERVICES):
        assert _Effective(REPO_ROOT / BASE, svc).ships_cli(slim), f"{BASE}: {svc} has no CLI"


def _live_lines(path: pathlib.Path) -> list[tuple[int, str]]:
    return [
        (n, line)
        for n, line in enumerate(path.read_text().splitlines(), 1)
        if line.strip() and not line.lstrip().startswith("#")
    ]


_PERSONAL = re.compile(r"CLAUDE_CONFIG_DIR|~/\.claude|\$\{?HOME\}?/\.claude")


def test_floor2_no_compose_or_env_example_line_points_at_the_personal_claude_dir():
    """Comments may explain the ruling; no live line may revive the old source."""
    hits = []
    for path in [*_compose_files(), REPO_ROOT / ".env.example"]:
        for n, line in _live_lines(path):
            if _PERSONAL.search(line):
                hits.append(f"{path.relative_to(REPO_ROOT)}:{n}  {line.strip()}")
    assert not hits, "Floor 2 (R-025): personal Claude dir referenced:\n" + "\n".join(hits)


SETUP = REPO_ROOT / "scripts" / "setup-claude-login.sh"
SCRIPT_SENTINEL = "floor2-sentinel-personal-claude-token-51e0"


def _as_non_root() -> list[str]:
    """Command prefix that drops root; CI's test-floor job runs as root."""
    if os.geteuid() != 0:
        return []
    return ["setpriv", "--reuid=65534", "--regid=65534", "--clear-groups"]


def test_floor2_setup_script_creates_a_private_empty_dir_and_copies_no_login():
    """Run the real script with a personal login planted where it might look."""
    base = pathlib.Path(tempfile.mkdtemp(prefix="floor2-setup-"))
    base.chmod(0o777)  # reachable by the unprivileged uid when the suite runs as root
    home = base / "home"
    (home / ".claude").mkdir(parents=True)
    personal = home / ".claude" / ".credentials.json"
    personal.write_text(f'{{"claudeAiOauth": {{"accessToken": "{SCRIPT_SENTINEL}"}}}}')
    target = base / "claude-login"
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home)}
    env["CLAUDE_CONFIG_DIR"] = str(home / ".claude")

    try:
        run = subprocess.run(
            [*_as_non_root(), "bash", str(SETUP), str(target)],
            env=env,
            stdin=subprocess.DEVNULL,  # no token offered; a tty would block on the prompt
            capture_output=True,
            text=True,
            check=False,
        )
        listing = sorted(p.name for p in target.iterdir()) if target.is_dir() else None
        mode = target.stat().st_mode & 0o777 if target.exists() else None
        settings = target / "settings.json"
        settings_text = settings.read_text() if settings.exists() else None
        settings_mode = settings.stat().st_mode & 0o077 if settings.exists() else None
        placeholder = target / ".credentials.json"
        placeholder_text = placeholder.read_text().strip() if placeholder.exists() else "{}"
        placeholder_mode = placeholder.stat().st_mode & 0o077 if placeholder.exists() else 0
    finally:
        shutil.rmtree(base, ignore_errors=True)

    assert run.returncode == 0, run.stderr
    assert mode == 0o700, f"login dir mode {oct(mode) if mode else mode}, want 0o700"
    assert (settings_text or "").strip() == "{}"
    assert settings_mode == 0, "settings.json is group/other readable"
    # SAFETY-053: an empty, private ``.credentials.json`` placeholder is allowed (and
    # recommended): without it ``compose up`` makes Docker create a root-owned dir there.
    assert set(listing or []) <= {"settings.json", ".credentials.json"}, (
        f"the setup script left {listing} in the login dir; it must copy no credentials"
    )
    assert placeholder_text == "{}" and placeholder_mode == 0, (
        ".credentials.json is more than a private '{}' placeholder"
    )
    assert SCRIPT_SENTINEL not in run.stdout + run.stderr, "the script printed a credential"


@pytest.mark.skipif(os.geteuid() != 0, reason="behavioural root check needs root (CI)")
def test_floor2_setup_script_refuses_to_run_as_root(tmp_path):
    """As root the script exits non-zero and creates nothing."""
    target = tmp_path / "claude-login"
    run = subprocess.run(
        ["bash", str(SETUP), str(target)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode != 0
    assert not target.exists(), "the script created the login dir as root"


def test_floor2_setup_script_has_its_root_guard_before_mkdir():
    """Static: the root guard is present and exits non-zero before touching the dir."""
    text = SETUP.read_text()
    guard = text.find('"$(id -u)" -eq 0')
    assert guard != -1, "setup-claude-login.sh lost its refuse-root guard"
    assert "exit 1" in text[guard : guard + 200]
    assert guard < text.find("mkdir"), "the root guard runs after the dir is created"
