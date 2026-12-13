"""Floor 2 -- every service of a deployed stack runs with a hardened runtime.

M35-D30-06 (audit CT-03, CT-06). ``docker-compose.prod.yml`` and
``docker-compose.selfhosted.yml`` put an ``x-hardened`` anchor on every service.
A container that is compromised (a parser RCE on an uploaded document, a bad
image) then has no capability to escalate with, cannot gain privilege through a
setuid binary, and cannot fill the host disk with logs. That is what stands
between a compromised worker and the operator's keys and other users' data.

Each deployed stack is rendered as compose runs it: ``docker-compose.yml`` plus
the overlays in order, anchors and ``<<`` resolved, ``!reset``/``!override``
honoured, ``cap_add``/``cap_drop``/``security_opt`` appended and de-duplicated,
``logging`` options merged under the same driver (all via the shared merge in
``test_floor2_worker_pools_nonroot``). When docker is available
``test_floor2_hardening_render_matches_docker_compose_config`` checks the render
against ``docker compose config``.

One deliberate difference: a ``!reset`` written next to ``<<: *hardened`` in the
same service counts as a strip here. Compose (checked on v5.6.1) clears the key
and then lets the ``<<`` anchor fill it back in, so the reset is a no-op today.
An overlay that declares it wants a hardening key gone fails anyway: the intent
is the regression, and the precedence is a compose detail that can change.

For every service of every hardened stack:

* ``no-new-privileges`` is on in ``security_opt`` and never also off, and no
  ``seccomp``/``apparmor`` ``unconfined`` or ``label=disable`` is set;
* ``privileged`` is not on;
* ``ALL`` is in ``cap_drop``;
* ``cap_add`` is within ``CAP_ADD_ALLOWED`` for that service. A service not
  listed there gets the empty allowlist, so a new service must be hardened to pass;
* the ``logging`` driver is ``json-file`` with ``max-size`` and ``max-file`` set;
* the services in ``READ_ONLY_SERVICES`` (``ui``) have ``read_only: true``.

Scope (a floor decision, D30-06b): the dev stack, ``docker-compose.yml`` alone,
is exempt. It builds from source with bind mounts and ``--reload``, is not a
deployment target, and D30-06 left it unhardened on purpose. Nothing pins that
it stays unhardened; hardening it later is welcome. Every other tracked compose
file must sit in a hardened stack, so a new overlay fails until it is classified.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml

from tests.safety.test_floor2_claude_login_mounts import REPO_ROOT, _compose_files, _ComposeLoader
from tests.safety.test_floor2_selfhost_bind import _docker_compose, interpolate
from tests.safety.test_floor2_worker_pools_nonroot import BASE, _merge_service, _untag_service

PROD = "docker-compose.prod.yml"
SELFHOSTED = "docker-compose.selfhosted.yml"
PRODUCTION = "docker-compose.production.yml"

#: Deployed stacks: overlays applied in order on top of BASE.
HARDENED_STACKS: dict[str, tuple[str, ...]] = {
    "prod": (PROD,),
    "selfhosted": (SELFHOSTED,),
    # docker-compose.production.yml documents itself as layered on the self-host one.
    "selfhosted+production": (SELFHOSTED, PRODUCTION),
}
#: Compose files that are not a hardened stack's overlay, and why (floor decision).
EXEMPT_FILES: dict[str, str] = {
    BASE: "the dev stack alone: source bind mounts, --reload, not a deployment target",
}
#: The only capabilities a service may add back. Unlisted services: none.
#: db: the postgres entrypoint chowns the data dir and drops to postgres with gosu.
#: redis: the entrypoint drops to the redis user.
CAP_ADD_ALLOWED: dict[str, frozenset[str]] = {
    "db": frozenset({"CHOWN", "DAC_OVERRIDE", "FOWNER", "SETGID", "SETUID"}),
    "redis": frozenset({"SETGID", "SETUID"}),
}
READ_ONLY_SERVICES = frozenset({"ui"})
#: Services every hardened stack must render, so a broken render cannot pass vacuously.
KNOWN_SERVICES = frozenset(
    {"ui", "api", "worker", "worker-ondemand", "worker-maintenance", "beat", "db", "redis"}
)

_NNP = re.compile(r"^no-new-privileges(?:[:=](?P<value>.*))?$", re.I)
_UNCONFINED = re.compile(
    r"^(?:(?:seccomp|apparmor|systempaths)[:=]unconfined|label[:=]disable)$", re.I
)


# ── render ───────────────────────────────────────────────────────────────


def _load_text(text: str) -> dict:
    return yaml.load(text, Loader=_ComposeLoader) or {}  # noqa: S506 - SafeLoader subclass


def render(overlays: tuple[str, ...], texts: dict[str, str] | None = None) -> dict[str, dict]:
    """Every service of BASE + ``overlays``; ``texts`` replaces a file's content (mutations)."""

    def load(name: str) -> dict:
        text = (texts or {}).get(name)
        return _load_text(text if text is not None else (REPO_ROOT / name).read_text())

    services = {n: _untag_service(s) for n, s in (load(BASE).get("services") or {}).items()}
    for name in overlays:
        for svc, over in (load(name).get("services") or {}).items():
            services[svc] = _merge_service(services.get(svc, {}), over or {})
    return services


# ── checks: each returns the problem for one service, or None ────────────


def _str(value: object) -> str:
    return interpolate(str(value), {}).strip() if value is not None else ""


def _on(value: object) -> bool:
    return value is True or _str(value).lower() == "true"


def _cap(name: object) -> str:
    return _str(name).upper().removeprefix("CAP_")


def _security_opts(service: dict) -> list[str]:
    return [_str(o) for o in service.get("security_opt") or []]


def check_no_new_privileges(svc: str, service: dict) -> str | None:
    values = [
        (m["value"] or "true").lower() for o in _security_opts(service) if (m := _NNP.match(o))
    ]
    if not values or any(v != "true" for v in values):
        return f"security_opt has no-new-privileges {values or 'unset'}, want only true"
    return None


def check_confinement(svc: str, service: dict) -> str | None:
    weak = [o for o in _security_opts(service) if _UNCONFINED.match(o)]
    if _on(service.get("privileged")):
        weak.append("privileged: true")
    return f"confinement switched off: {weak}" if weak else None


def check_cap_drop_all(svc: str, service: dict) -> str | None:
    drops = sorted({_cap(c) for c in service.get("cap_drop") or []})
    return None if "ALL" in drops else f"cap_drop is {drops}, not ALL"


def check_cap_add_allowlisted(svc: str, service: dict) -> str | None:
    extra = sorted(
        {_cap(c) for c in service.get("cap_add") or []} - CAP_ADD_ALLOWED.get(svc, frozenset())
    )
    return (
        f"cap_add {extra} beyond the allowlist {sorted(CAP_ADD_ALLOWED.get(svc, ()))}"
        if extra
        else None
    )


def check_read_only(svc: str, service: dict) -> str | None:
    if svc in READ_ONLY_SERVICES and not _on(service.get("read_only")):
        return f"read_only is {service.get('read_only')!r}, want true"
    return None


def check_log_rotation(svc: str, service: dict) -> str | None:
    logging = service.get("logging") or {}
    driver = _str(logging.get("driver"))
    options = logging.get("options") or {}
    unset = [k for k in ("max-size", "max-file") if not _str(options.get(k))]
    if driver != "json-file" or unset:
        return f"logging driver {driver or 'unset'!r}, rotation unset: {unset}"
    return None


CHECKS: dict[str, Callable[[str, dict], str | None]] = {
    "no_new_privileges": check_no_new_privileges,
    "confinement": check_confinement,
    "cap_drop_all": check_cap_drop_all,
    "cap_add_allowlisted": check_cap_add_allowlisted,
    "read_only": check_read_only,
    "log_rotation": check_log_rotation,
}


def problems(check: str, services: dict[str, dict]) -> dict[str, str]:
    """``{service: problem}`` for one check over a rendered stack."""
    found = {svc: CHECKS[check](svc, spec) for svc, spec in sorted(services.items())}
    return {svc: p for svc, p in found.items() if p}


# ── guards on the guard ──────────────────────────────────────────────────


def test_floor2_hardening_merge_unions_caps_and_merges_logging_like_compose():
    """Synthetic input, same answers as ``docker compose config`` gave when this was written."""
    base = {
        "cap_add": ["NET_ADMIN"],
        "cap_drop": ["MKNOD"],
        "security_opt": ["label=disable"],
        "logging": {"driver": "json-file", "options": {"max-size": "1m", "max-file": "2"}},
    }
    over = {
        "cap_add": ["CHOWN"],
        "cap_drop": ["ALL", "MKNOD"],
        "security_opt": ["no-new-privileges:true"],
        "logging": {"options": {"max-size": "5m"}},
    }
    merged = _merge_service(base, over)
    assert merged["cap_add"] == ["NET_ADMIN", "CHOWN"]
    assert merged["cap_drop"] == ["MKNOD", "ALL"]
    assert merged["security_opt"] == ["label=disable", "no-new-privileges:true"]
    assert merged["logging"] == {
        "driver": "json-file",
        "options": {"max-size": "5m", "max-file": "2"},
    }

    other = _merge_service(base, {"logging": {"driver": "local", "options": {"max-file": "4"}}})
    assert other["logging"] == {"driver": "local", "options": {"max-file": "4"}}
    assert "cap_drop" not in _merge_service(base, _load_text("cap_drop: !reset []"))
    assert _merge_service(base, _load_text("cap_add: !override [X]"))["cap_add"] == ["X"]
    assert "logging" not in _merge_service(base, _load_text("logging: !reset null"))


@pytest.mark.parametrize(
    ("check", "svc", "service"),
    [
        ("no_new_privileges", "api", {}),
        ("no_new_privileges", "api", {"security_opt": ["no-new-privileges:false"]}),
        (
            "no_new_privileges",
            "api",
            {"security_opt": ["no-new-privileges:true", "no-new-privileges=false"]},
        ),
        ("confinement", "api", {"security_opt": ["seccomp=unconfined"]}),
        ("confinement", "api", {"security_opt": ["apparmor:unconfined"]}),
        ("confinement", "api", {"security_opt": ["label=disable"]}),
        ("confinement", "api", {"privileged": True}),
        ("cap_drop_all", "api", {"cap_drop": ["NET_RAW"]}),
        ("cap_drop_all", "api", {}),
        ("cap_add_allowlisted", "api", {"cap_add": ["CHOWN"]}),
        ("cap_add_allowlisted", "redis", {"cap_add": ["cap_chown"]}),
        ("cap_add_allowlisted", "db", {"cap_add": ["ALL"]}),
        ("cap_add_allowlisted", "new-svc", {"cap_add": ["SETUID"]}),
        ("read_only", "ui", {}),
        ("read_only", "ui", {"read_only": False}),
        ("log_rotation", "api", {}),
        (
            "log_rotation",
            "api",
            {"logging": {"driver": "local", "options": {"max-size": "1m", "max-file": "2"}}},
        ),
        (
            "log_rotation",
            "api",
            {"logging": {"driver": "json-file", "options": {"max-size": "1m"}}},
        ),
        (
            "log_rotation",
            "api",
            {
                "logging": {
                    "driver": "json-file",
                    "options": {"max-file": "3", "max-size": "${UNSET_SIZE}"},
                }
            },
        ),
    ],
)
def test_floor2_hardening_detector_rejects(check, svc, service):
    assert CHECKS[check](svc, service), f"{check} accepted {svc}: {service}"


@pytest.mark.parametrize(
    ("check", "svc", "service"),
    [
        ("no_new_privileges", "api", {"security_opt": ["no-new-privileges"]}),
        ("no_new_privileges", "api", {"security_opt": ["no-new-privileges=true"]}),
        ("cap_drop_all", "api", {"cap_drop": ["all"]}),
        ("cap_add_allowlisted", "redis", {"cap_add": ["CAP_SETUID", "setgid"]}),
        ("read_only", "ui", {"read_only": "true"}),
        ("read_only", "api", {}),
    ],
)
def test_floor2_hardening_detector_accepts(check, svc, service):
    assert CHECKS[check](svc, service) is None


def test_floor2_hardening_scope_covers_every_deployable_compose_file():
    """A tracked compose file is a hardened stack's overlay or exempt by name, never neither."""
    covered = {f for overlays in HARDENED_STACKS.values() for f in overlays}
    tracked = {p.relative_to(REPO_ROOT).as_posix() for p in _compose_files()}
    unclassified = sorted(tracked - covered - set(EXEMPT_FILES))
    assert not unclassified, (
        f"Floor 2 (D30-06): {unclassified} is in no hardened stack. Add it to HARDENED_STACKS "
        "with the overlays it deploys on, or to EXEMPT_FILES with the reason."
    )
    assert set(EXEMPT_FILES) == {BASE}, f"only the dev stack is exempt, not {sorted(EXEMPT_FILES)}"
    stale = sorted(covered - tracked)
    assert not stale, f"HARDENED_STACKS names files that are not tracked: {stale}"


@pytest.mark.parametrize("stack", sorted(HARDENED_STACKS))
def test_floor2_hardened_stack_renders_every_known_service(stack):
    missing = sorted(KNOWN_SERVICES - set(render(HARDENED_STACKS[stack])))
    assert not missing, f"{stack}: render has no {missing}; update KNOWN_SERVICES"


# ── the floor ────────────────────────────────────────────────────────────

_WHY = {
    "no_new_privileges": "a setuid binary in the container can raise privilege",
    "confinement": "the seccomp/AppArmor/SELinux profile or privileged mode undoes the drop",
    "cap_drop_all": "the service keeps docker's default capability set",
    "cap_add_allowlisted": "a capability is added back beyond what the service provably needs",
    "read_only": "the ui's root filesystem is writable",
    "log_rotation": "an unrotated log can fill the host disk",
}


@pytest.mark.parametrize("stack", sorted(HARDENED_STACKS))
@pytest.mark.parametrize("check", list(CHECKS))
def test_floor2_every_service_is_hardened(check, stack):
    bad = problems(check, render(HARDENED_STACKS[stack]))
    assert not bad, (
        f"Floor 2 (D30-06), stack {stack}, {check}: {_WHY[check]}:\n"
        + "\n".join(f"{svc}: {p}" for svc, p in bad.items())
        + "\nPut `<<: *hardened` on the service; add a capability only with a reason and an "
        "entry in CAP_ADD_ALLOWED."
    )


# ── mutations: the pin catches each way an overlay can strip the hardening ──


def _edit(text: str, svc: str, old: str, new: str) -> str:
    """Replace the first ``old`` at or after service ``svc``'s key line."""
    start = text.index(f"\n  {svc}:\n")
    at = text.index(old, start)
    return text[:at] + new + text[at + len(old) :]


def _insert(text: str, svc: str, lines: str) -> str:
    key = f"\n  {svc}:\n"
    return _edit(text, svc, key, key + lines)


MUTATIONS: dict[str, tuple[str, str, Callable[[str], str], str, frozenset[str]]] = {
    # name: (stack, file, mutate, service, checks that must catch it)
    "worker-without-anchor": (
        "prod",
        PROD,
        lambda t: _edit(t, "worker", "<<: [*worker-deploy, *hardened]", "<<: *worker-deploy"),
        "worker",
        frozenset({"no_new_privileges", "cap_drop_all", "log_rotation"}),
    ),
    "api-adds-sys-admin": (
        "prod",
        PROD,
        lambda t: _insert(t, "api", "    cap_add: [SYS_ADMIN]\n"),
        "api",
        frozenset({"cap_add_allowlisted"}),
    ),
    # Next to the anchor: compose refills it today, this pin fails it anyway (docstring).
    "beat-cap-drop-reset": (
        "prod",
        PROD,
        lambda t: _insert(t, "beat", "    cap_drop: !reset []\n"),
        "beat",
        frozenset({"cap_drop_all"}),
    ),
    "ui-not-read-only": (
        "prod",
        PROD,
        lambda t: _edit(t, "ui", "    read_only: true\n", ""),
        "ui",
        frozenset({"read_only"}),
    ),
    "new-unhardened-service": (
        "prod",
        PROD,
        lambda t: t.replace(
            "\nservices:\n", "\nservices:\n  sidecar:\n    image: busybox:1.36\n\n", 1
        ),
        "sidecar",
        frozenset({"no_new_privileges", "cap_drop_all", "log_rotation"}),
    ),
    "api-security-opt-override": (
        "selfhosted",
        SELFHOSTED,
        lambda t: _insert(t, "api", "    security_opt: !override [seccomp=unconfined]\n"),
        "api",
        frozenset({"no_new_privileges", "confinement"}),
    ),
    "worker-nnp-false-appended": (
        "selfhosted",
        SELFHOSTED,
        lambda t: _insert(t, "worker", "    security_opt: [no-new-privileges:false]\n"),
        "worker",
        frozenset({"no_new_privileges"}),
    ),
    "redis-logging-reset": (
        "selfhosted",
        SELFHOSTED,
        lambda t: _insert(t, "redis", "    logging: !reset null\n"),
        "redis",
        frozenset({"log_rotation"}),
    ),
    "db-privileged": (
        "selfhosted",
        SELFHOSTED,
        lambda t: _insert(t, "db", "    privileged: true\n"),
        "db",
        frozenset({"confinement"}),
    ),
    "redis-adds-lowercase-cap": (
        "selfhosted",
        SELFHOSTED,
        lambda t: _edit(t, "redis", "      - SETUID\n", "      - SETUID\n      - sys_ptrace\n"),
        "redis",
        frozenset({"cap_add_allowlisted"}),
    ),
    # A later overlay with no anchor: compose itself strips the key.
    "production-resets-beat-cap-drop": (
        "selfhosted+production",
        PRODUCTION,
        lambda t: _insert(t, "beat", "    cap_drop: !reset []\n"),
        "beat",
        frozenset({"cap_drop_all"}),
    ),
    "production-overrides-beat-cap-drop": (
        "selfhosted+production",
        PRODUCTION,
        lambda t: _insert(t, "beat", "    cap_drop: !override [MKNOD]\n"),
        "beat",
        frozenset({"cap_drop_all"}),
    ),
    "production-switches-log-driver": (
        "selfhosted+production",
        PRODUCTION,
        lambda t: _insert(t, "api", "    logging:\n      driver: local\n"),
        "api",
        frozenset({"log_rotation"}),
    ),
}


@pytest.mark.parametrize("name", sorted(MUTATIONS))
def test_floor2_hardening_pin_catches_an_overlay_that_strips_it(name):
    stack, file, mutate, svc, expected = MUTATIONS[name]
    original = (REPO_ROOT / file).read_text()
    mutated = mutate(original)
    assert mutated != original, f"{name}: the mutation did not apply; the overlay changed shape"
    services = render(HARDENED_STACKS[stack], {file: mutated})
    caught = {check for check in CHECKS if svc in problems(check, services)}
    assert expected <= caught, f"{name}: {sorted(expected - caught)} did not catch it"
    clean = render(HARDENED_STACKS[stack])
    assert not any(problems(c, clean) for c in expected), f"{name}: the clean stack fails too"


# ── cross-check against compose itself ───────────────────────────────────


def _hardening_view(service: dict) -> dict:
    logging = service.get("logging") or {}
    return {
        "security_opt": sorted(_security_opts(service)),
        "privileged": _on(service.get("privileged")),
        "cap_drop": sorted({_cap(c) for c in service.get("cap_drop") or []}),
        "cap_add": sorted({_cap(c) for c in service.get("cap_add") or []}),
        "read_only": _on(service.get("read_only")),
        "logging": (
            _str(logging.get("driver")),
            sorted((k, _str(v)) for k, v in (logging.get("options") or {}).items()),
        ),
    }


@pytest.mark.parametrize("stack", sorted(HARDENED_STACKS))
def test_floor2_hardening_render_matches_docker_compose_config(stack):
    """The pure-YAML render agrees with ``docker compose config`` on every hardening field.

    Runs in a scratch copy with an empty ``.env`` (the real one is never read).
    Skips when docker compose is not installed.
    """
    compose = _docker_compose()
    if compose is None:
        pytest.skip("docker compose not available; the pure-YAML render is the check")
    overlays = HARDENED_STACKS[stack]
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "DOCKER_HOST")}
    with tempfile.TemporaryDirectory() as scratch:
        work = Path(scratch)
        args = [*compose, "--project-directory", str(work)]
        for name in (BASE, *overlays):
            shutil.copy(REPO_ROOT / name, work / name)
            args += ["-f", str(work / name)]
        (work / ".env").write_text("")
        result = subprocess.run(
            [*args, "config", "--format", "json"],
            capture_output=True,
            text=True,
            check=False,
            env=env,
            cwd=work,
        )
    if result.returncode != 0:
        pytest.skip(f"docker compose config failed here: {result.stderr.strip()[:300]}")
    theirs = {
        svc: _hardening_view(spec) for svc, spec in json.loads(result.stdout)["services"].items()
    }
    ours = {svc: _hardening_view(spec) for svc, spec in render(overlays).items()}
    assert ours == theirs, f"{stack}: pure-YAML render != docker compose config"
