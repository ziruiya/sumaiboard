"""FIX-R live suite: F-X5J-01 (WS-R1, section 17.3 detection-limit
disclosure on the operations screen) and F-X5J-03 (WS-R2, return-export
download step-up bound to the requesting session).

Contract: FIXR-CONTRACT-20261219, verdict R-1..R-5 fixed forms:
  R-2 (a) anchor status panel inside the existing settings structure,
          rendering GET /anchors/status data plus the section 17.3
          fixed wording;
  R-3 (a) wording source = backend detection_limit payload rendering
          plus fixed text substantively identical to manual ch.07
          section 17.3, via the i18n dictionary (ja/zh);
  R-4 (a) step_up_check injected into register_g106_routes from
          main.py (same form as the g103 injection); the download
          handler takes request: Request and uses step_up_check(request);
          on False the legacy 403 E-EXPORT-STEPUP form is kept, and the
          check stays in its existing position (after designated-
          downloader / GENERATED / qualification re-verification).

Red proof on baseline a4006d6c:
  - WS-R1 checks R1-1/R1-2/R1-3 FAIL (no anchor screen exists in the
    baseline frontend; the built bundle carries no anchor wording).
  - WS-R2 check R2-1 FAILS (baseline downloads successfully using the
    OTHER session's step-up and consumes it) and R2-2 FAILS (baseline
    consumes the newest step_up_at, i.e. session B's, not the
    requesting session A's).
The control checks R2-3 (no step-up anywhere), R2-4 (own step-up past
the 10-minute TTL) and R2-5 (re-download of a DELIVERED package) are
expected GREEN on the baseline as well: their role is regression
defence of the fail-closed behaviour.

NOTE (baseline suite blind spot, contract section 3.8): the existing
test_g106_b8.py helper step_up_sql(user_id) sets step_up_at on ALL of
the user's sessions, so it cannot distinguish own-session from
other-session step-up. This suite never uses that form; step_up_at is
set per session id only.
"""
import hashlib
import json
import sys
import urllib.error
import urllib.request
import uuid
from pathlib import Path

sys.path.insert(0, ".")
import g104harness as h

G106 = "/api/rental/g106"
REPO = Path(__file__).resolve().parents[2]

_orig_call_once = h.Client._call_once


def _safe_call_once(self, method, path, payload=None):
    try:
        return _orig_call_once(self, method, path, payload)
    except Exception as exc:  # noqa: BLE001 - red-run counting
        return 0, {"error": str(exc)}


h.Client._call_once = _safe_call_once


def check(name, condition, detail=""):
    h.check(name, bool(condition), detail)


def sql1(statement):
    try:
        return h.sql(statement)
    except Exception:  # noqa: BLE001 - red-run resilience
        return ""


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return -1


h.guard_environment()
manager = h.demo(2)           # user 2, manager (g106_read)
exec_c = h.guest()            # user 4, executive
creator = h.demo(3)           # user 3, hq_finance (fixture builder)
fin_a = h.demo(3)             # user 3, session A
fin_b = h.demo(3)             # user 3, session B

# ---------------------------------------------------------------- WS-R1
src = (REPO / "frontend" / "src" / "main.jsx").read_text(encoding="utf-8")

JA_POINTS = [
    "保証できるのは已锚定区間だけです",
    "未锚定尾部（最後のチェックポイントより後のイベント）の削除は、他の独立証拠がない限り検出を保証しません",
    "锚定間隔はそのまま露出窓です",
    "日次＋月締め確定時＋重大処置時",
]
ZH_POINTS = [
    "能够保证的只有已锚定区间",
    "未锚定尾部（最后一个检查点之后的事件）的删除，除非有其他独立证据，否则不保证能够检测",
    "锚定间隔即为暴露窗口",
    "每日＋月结确定时＋重大处置时",
]
check("R1-1 section 17.3 substance (3 points + cadence) present in ja "
      "and zh i18n wording",
      all(x in src for x in JA_POINTS) and all(x in src for x in ZH_POINTS),
      "ja missing=" + str([x for x in JA_POINTS if x not in src])
      + " zh missing=" + str([x for x in ZH_POINTS if x not in src]))

check("R1-2 anchor panel is rendered from the settings page (normal "
      "navigation: nav includes settings, SettingsPage mounts the panel)",
      "<AnchorStatusPanel" in src and 'page === "settings"' in src
      and '["settings", t("settings")]' in src
      and "/api/rental/g106/anchors/status" in src,
      "panel mount or fetch path not found in main.jsx")


def fetch_text(path):
    try:
        with urllib.request.urlopen(h.BASE + path, timeout=h.HTTP_TIMEOUT) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001
        return 0, str(exc)


st, index_html = fetch_text("/")
import re as _re
assets = _re.findall(r"/assets/index-[^\"']+\.js", index_html)
bundle = ""
if assets:
    _, bundle = fetch_text(assets[0])
check("R1-2b built frontend bundle served by the app carries the "
      "anchor panel and its section 17.3 wording",
      st == 200 and bool(assets) and "anchors/status" in bundle
      and all(x in bundle for x in JA_POINTS[:3])
      and all(x in bundle for x in ZH_POINTS[:3]),
      f"index_status={st} assets={assets} bundle_len={len(bundle)}")

st, astat = manager.call("GET", f"{G106}/anchors/status")
dl = astat.get("detection_limit") if isinstance(astat, dict) else None
tail_expected = None
if isinstance(astat, dict):
    last = astat.get("last_checkpoint_seq")
    cmax = astat.get("current_max_seq")
    if isinstance(cmax, int):
        tail_expected = cmax - last if isinstance(last, int) else cmax
check("R1-3 /anchors/status payload drives the panel: detection_limit "
      "present, unanchored tail NOT guaranteed, tail count consistent, "
      "and the bundle renders those exact fields",
      st == 200 and isinstance(dl, dict)
      and dl.get("unanchored_tail_guaranteed") is False
      and bool(dl.get("guaranteed_range")) and bool(dl.get("exposure_window"))
      and astat.get("unanchored_tail_events") == tail_expected
      and "unanchored_tail_events" in bundle and "detection_limit" in bundle,
      f"status={st} body={str(astat)[:240]}")

# ---------------------------------------------------------------- WS-R2
def session_id_of(client):
    token = None
    for cookie in client.jar:
        if cookie.name == "mallboard_session":
            token = cookie.value
    if not token:
        return ""
    digest = hashlib.sha256(token.encode()).hexdigest()
    return sql1("SELECT id FROM auth_sessions "
                f"WHERE token_hash='{digest}' LIMIT 1")


def step_state(session_id):
    if not session_id:
        return "MISSING"
    raw = sql1("SELECT IF(step_up_at IS NULL,'NULL','SET') "
               f"FROM auth_sessions WHERE id='{session_id}'")
    return raw or "MISSING"


def set_step(session_id, when_sql):
    sql1(f"UPDATE auth_sessions SET step_up_at={when_sql} "
         f"WHERE id='{session_id}'")


FRESH = "DATE_ADD(UTC_TIMESTAMP(), INTERVAL 9 HOUR)"
# TTL expiry is expressed in APP time: the test stack pins the app
# clock with faketime to 2026-11-30 12:00 JST, and the standard check
# (_step_up_valid) compares step_up_at against the app clock. 11:49 is
# 11 minutes before app noon, i.e. past the 10-minute TTL. The
# baseline MySQL-side check (real clock) rejects this value too, so
# R2-4 stays a green control on the baseline.
STALE = "'2026-11-30 11:49:00'"

sid_a = session_id_of(fin_a)
sid_b = session_id_of(fin_b)
check("R2-0 two independent sessions A/B exist for the same user (id 3)",
      bool(sid_a) and bool(sid_b) and sid_a != sid_b,
      f"A={sid_a} B={sid_b}")

# classification seed + approval (fixture prerequisite, B8 form)
creator.call("POST", f"{G106}/export-classifications/seed", {})
exec_c.call("POST", f"{G106}/export-classifications/bulk-approve", {})

PKG_SEQ = [0]


def make_generated_package():
    PKG_SEQ[0] += 1
    code = f"FIXR-{uuid.uuid4().hex[:8]}-{PKG_SEQ[0]:02d}"
    status, body = creator.call(
        "POST", f"{G106}/export-packages",
        {"package_code": code, "reason": "FIX-R session-binding fixture",
         "designated_downloader_id": 3})
    pkg_id = body.get("id", -1) if isinstance(body, dict) else -1
    if status != 201 or _int(pkg_id) <= 0:
        return -1
    exec_c.call("POST", f"{G106}/export-packages/{pkg_id}/approve", {})
    gstatus, _gbody = creator.call(
        "POST", f"{G106}/export-packages/{pkg_id}/generate", {})
    state = sql1(f"SELECT status FROM export_packages WHERE id={_int(pkg_id)}")
    return _int(pkg_id) if gstatus == 200 and state == "GENERATED" else -1


def pkg_status(pkg_id):
    return sql1(f"SELECT status FROM export_packages WHERE id={_int(pkg_id)}")


def raw_download(client, pkg_id):
    req = urllib.request.Request(
        h.BASE + f"{G106}/export-packages/{pkg_id}/download",
        data=b"{}", method="POST")
    req.add_header("X-Requested-With", "XMLHttpRequest")
    req.add_header("Origin", h.BASE)
    req.add_header("Content-Type", "application/json")
    try:
        with client.opener.open(req, timeout=h.HTTP_TIMEOUT) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()
    except Exception as exc:  # noqa: BLE001
        return 0, str(exc).encode()


def clear_all_steps():
    sql1("UPDATE auth_sessions SET step_up_at=NULL "
         "WHERE user_id=3 AND revoked_at IS NULL")


# (i) step-up only on B: A's download must be refused, B untouched.
pkg = make_generated_package()
clear_all_steps()
set_step(sid_b, FRESH)
status, raw = raw_download(fin_a, pkg)
check("R2-1 other-session step-up does NOT authorise download: A is "
      "refused 403 E-EXPORT-STEPUP, B's step_up_at is NOT consumed, "
      "package stays GENERATED",
      status == 403 and b"E-EXPORT-STEPUP" in raw
      and step_state(sid_b) == "SET" and step_state(sid_a) == "NULL"
      and pkg_status(pkg) == "GENERATED",
      f"status={status} raw={raw[:120]} B={step_state(sid_b)} "
      f"A={step_state(sid_a)} pkg={pkg_status(pkg)} (fixture pkg={pkg})")

# (ii) step-up on both, B newest: A's download succeeds and consumes
# ONLY A's step_up_at; B remains set.
pkg = make_generated_package()
clear_all_steps()
set_step(sid_a, FRESH)
set_step(sid_b, "DATE_ADD(DATE_ADD(UTC_TIMESTAMP(), INTERVAL 9 HOUR), INTERVAL 1 MINUTE)")
status, raw = raw_download(fin_a, pkg)
check("R2-2 own-session step-up authorises download and consumes ONLY "
      "the requesting session: A consumed, B still set, package DELIVERED",
      status == 200 and raw[:2] == b"PK"
      and step_state(sid_a) == "NULL" and step_state(sid_b) == "SET"
      and pkg_status(pkg) == "DELIVERED",
      f"status={status} zip={raw[:2]} A={step_state(sid_a)} "
      f"B={step_state(sid_b)} pkg={pkg_status(pkg)} (fixture pkg={pkg})")

# (iii) control: no step-up anywhere -> 403 (green on baseline too).
pkg = make_generated_package()
clear_all_steps()
status, raw = raw_download(fin_a, pkg)
check("R2-3 control: no step-up on any session -> 403 E-EXPORT-STEPUP",
      status == 403 and b"E-EXPORT-STEPUP" in raw
      and pkg_status(pkg) == "GENERATED",
      f"status={status} raw={raw[:120]} pkg={pkg_status(pkg)}")

# (iv) control: own step-up past TTL -> 403 (green on baseline too).
pkg = make_generated_package()
clear_all_steps()
set_step(sid_a, STALE)
status, raw = raw_download(fin_a, pkg)
check("R2-4 control: own-session step-up older than TTL (10 min) "
      "-> 403 E-EXPORT-STEPUP",
      status == 403 and b"E-EXPORT-STEPUP" in raw
      and pkg_status(pkg) == "GENERATED",
      f"status={status} raw={raw[:120]} pkg={pkg_status(pkg)}")

# (v) control: after a successful download, a re-download is refused by
# the transition check even with a fresh own-session step-up.
pkg = make_generated_package()
clear_all_steps()
set_step(sid_a, FRESH)
status1, raw1 = raw_download(fin_a, pkg)
set_step(sid_a, FRESH)
status2, raw2 = raw_download(fin_a, pkg)
check("R2-5 control: re-download of a DELIVERED package refused "
      "E-EXPORT-TRANSITION (transition check unchanged)",
      status1 == 200 and status2 == 409
      and b"E-EXPORT-TRANSITION" in raw2
      and pkg_status(pkg) == "DELIVERED",
      f"first={status1} second={status2} raw2={raw2[:120]} "
      f"pkg={pkg_status(pkg)}")

h.finish()
