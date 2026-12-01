"""M-39 environment hard gate for the g102up migration stack.

Shared by test_g102_migration.py (which refuses to run any destructive
operation unless validate_config passes for BOTH compose files) and by
test_g102_rework5.py (which proves the gate rejects tampered configs).

EXACT whitelist, item by item -- project name, services, containers,
ports, DB environment variables (including the app's ACTUAL DB_HOST /
DB_PORT, which must point at the isolated mysql service), EVERY volume
and bind mount, and every volume's driver / driver_opts / external
flags (a whitelisted volume NAME whose local driver binds another
directory is a storage redirect and is refused). All refusals are
explicit RuntimeError exceptions, never assert, so the gate also fires
under `python -O`.
"""

EXPECTED_VOLUMES = {
    "sumaiboard-g102up_g102up-attach", "sumaiboard-g102up_g102up-backup",
    "sumaiboard-g102up_g102up-docs", "sumaiboard-g102up_g102up-mysql",
}
EXPECTED_MOUNTS = {
    "app": {("g102up-docs", "/app/private_storage/referral-documents"),
            ("g102up-attach", "/app/attachments"),
            ("g102up-backup", "/app/backups")},
    "mysql": {("g102up-mysql", "/var/lib/mysql")},
}
PROD_PATH_MARKERS = ("/opt/sumaiboard", "mallboard", "suzutrader",
                     "/root/build/sb-g101", "sb_g102test", "g102test")
# The isolated mysql service of THIS stack listens on host port 13307
# (network_mode: host); the app must point exactly there.
ISOLATED_DB_HOSTS = ("127.0.0.1", "mysql")
ISOLATED_DB_PORT = "13307"


def _gate_fail(message):
    raise RuntimeError(f"environment gate REFUSED: {message}")


def validate_config(cfg):
    """Raise RuntimeError unless cfg (docker compose config --format
    json output) matches the exact g102up whitelist."""
    if cfg.get("name") != "sumaiboard-g102up":
        _gate_fail(f"project name {cfg.get('name')!r} != 'sumaiboard-g102up'")
    services = cfg.get("services", {})
    if set(services) != {"app", "mysql"}:
        _gate_fail(f"services {sorted(services)} != ['app', 'mysql']")
    containers = {svc.get("container_name") for svc in services.values()}
    if containers != {"g102up-app", "g102up-mysql"}:
        _gate_fail(f"containers {containers}")
    volumes = cfg.get("volumes", {})
    volume_names = {v.get("name") for v in volumes.values()}
    if volume_names != EXPECTED_VOLUMES:
        _gate_fail(f"top-level volumes {volume_names} != {EXPECTED_VOLUMES}")
    for vol_key, vol in volumes.items():
        # M-39-R1-R1-R1-R1: a whitelisted NAME is not enough -- an
        # external volume, a non-default driver, or any driver_opts
        # (e.g. local driver with a bind device pointing elsewhere)
        # redirects the actual storage and is refused.
        if vol.get("external"):
            _gate_fail(f"external volume is not approved: {vol_key} {vol}")
        if vol.get("driver") not in (None, "local"):
            _gate_fail(f"unapproved volume driver: {vol_key} {vol}")
        if vol.get("driver_opts"):
            _gate_fail(
                f"volume driver_opts may redirect storage: {vol_key} {vol}")
    for svc_name, svc in services.items():
        env = svc.get("environment") or {}
        if svc_name == "app":
            if env.get("DB_NAME") != "sb_g102up" or env.get("DB_USER") != "sb_g102up":
                _gate_fail(f"app DB env {env}")
            # M-39-R1-R1-R1-R1: verify where the app will ACTUALLY
            # connect -- DB_HOST/DB_PORT must resolve to this stack's
            # isolated mysql service, not merely have the right
            # DB_NAME/DB_USER.
            if env.get("DB_HOST") not in ISOLATED_DB_HOSTS:
                _gate_fail(f"app DB_HOST {env.get('DB_HOST')!r} does not "
                           f"point at the isolated mysql service")
            if str(env.get("DB_PORT")) != ISOLATED_DB_PORT:
                _gate_fail(f"app DB_PORT {env.get('DB_PORT')!r} != "
                           f"{ISOLATED_DB_PORT} (isolated mysql port)")
        if svc_name == "mysql":
            if env.get("MYSQL_DATABASE") != "sb_g102up" or env.get("MYSQL_USER") != "sb_g102up":
                _gate_fail(f"mysql DB env {env}")
        for port in svc.get("ports") or []:
            if str(port.get("published")) not in ("18298", "13307"):
                _gate_fail(f"unexpected published port {port}")
        mounts = set()
        for vol in svc.get("volumes") or []:
            if vol.get("type") != "volume":
                _gate_fail(f"bind mount is not whitelisted: {vol}")
            if vol.get("bind") or vol.get("driver_opts"):
                _gate_fail(f"mount carries a storage redirect: {vol}")
            mounts.add((vol.get("source"), vol.get("target")))
            for marker in PROD_PATH_MARKERS:
                if marker in str(vol.get("source")) or marker in str(vol.get("target")):
                    _gate_fail(f"production/test path in mount: {vol}")
        if mounts != EXPECTED_MOUNTS[svc_name]:
            _gate_fail(f"{svc_name} mounts {mounts} != {EXPECTED_MOUNTS[svc_name]}")
    return True
