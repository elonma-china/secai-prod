"""scripts/ev2-vm-switch.sh, chạy offline trong sandbox của tests/test_release_prod.py.

Dùng lại docker/curl/git/sleep/date giả của harness đó, chỉ chèn thêm phần mô phỏng mà script này
cần (đặt trước bộ dispatch gốc, nên release-prod.sh vẫn chạy trên đúng stub cũ):
  docker exec      vm-a/vm-b: thoát 1 nếu cổng nằm trong FAKE_SLOT_DOWN; gateway: chạy đoạn python
                   của script theo nội dung (ledger → FAKE_LEDGER, pool → ảnh chụp lúc recreate).
  docker compose   up/start/stop theo container_name (thiếu thì secai-docker-<svc>); project
                   secai-ev2-vm đòi đủ biến bắt buộc trong --env-file; recreate gateway chụp lại
                   IAS_SERVER_POOL trong .env + mount/group_add trong compose (giống env của container).
  docker inspect   {{.State.Health.Status}}: healthy nếu đang chạy và không nằm trong FAKE_UNHEALTHY.
  curl             /health :8131 hỏng khi số lần recreate gateway nằm trong FAKE_HEALTH_BAD_UPS.
Đoạn python thật mà script gửi vào gateway còn được chạy cục bộ (src thật, sqlite thật) để kiểm nội dung.
"""
from __future__ import annotations

import fcntl
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.test_release_prod import CURL_STUB, DOCKER_STUB, REAL_GIT, Sandbox, sh

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "ev2-vm-switch.sh"
PATCH = ROOT / "scripts" / "ev2_vm_patch.py"
FIXTURE = ROOT / "tests" / "fixtures" / "secai-docker-compose.sample.yml"
OLD = ["pentestcode"] + [f"pentestcode-{i}" for i in range(1, 25)]
OLD_IMG = "secai-pentestcode:1.3.14-tools"
PW = "f" * 64  # mật khẩu giả cố định để dò rò rỉ

DOCKER_EXT = r'''
import urllib.parse


def _ev2_env(path):
    d = {}
    if os.path.exists(path):
        for line in open(path):
            k, eq, v = line.rstrip("\n").partition("=")
            if eq and not k.startswith("#"):
                d[k] = v
    return d


def _ev2_compose(a):
    proj, files, envf, i = None, [], None, 0
    while i < len(a) and a[i].startswith("-"):
        if a[i] in ("-p", "--project-name"):
            proj = a[i + 1]; i += 2; continue
        if a[i] in ("-f", "--file"):
            files.append(a[i + 1]); i += 2; continue
        if a[i] == "--env-file":
            envf = a[i + 1]; i += 2; continue
        unsupported("compose flag")
    sub, rest = a[i], a[i + 1:]
    path = os.path.abspath(files[0]) if files else os.path.join(os.getcwd(), "docker-compose.yml")
    proj = proj or os.path.basename(os.path.dirname(path))
    svcs = compose_services(path)
    names = [x for x in rest if not x.startswith("-")] or list(svcs)
    if sub not in ("up", "start", "stop"):
        unsupported("compose sub")
    if proj == "secai-ev2-vm":
        env = _ev2_env(envf or "")
        miss = [k for k in ("IAS_SERVER_PASSWORD", "QWEN_BASE_URL", "QWEN_API_KEY", "QWEN_MODEL") if not env.get(k)]
        if miss or not os.environ.get("VM_IMAGE"):
            die(f"required variable missing: {miss or 'VM_IMAGE'}", 1)
    for svc in names:
        cn = (svcs.get(svc) or {}).get("container_name") or f"secai-docker-{svc}"
        if sub in ("start", "stop"):
            if cn not in C:
                die(f"no such service: {svc}", 1)
            C[cn]["status"] = "running" if sub == "start" else "exited"
            continue
        # VM: image từ ${VM_IMAGE}; service cũ vắng trong fixture rút gọn: giữ image container hiện có
        image = (svcs.get(svc) or {}).get("image") or \
            (os.environ.get("VM_IMAGE", "") if proj == "secai-ev2-vm" else C.get(cn, {}).get("image", ""))
        C.pop(cn, None)
        new_container(cn, image, "running", {"com.docker.compose.project": proj,
                                             "com.docker.compose.project.config_files": path})
        if svc == "gateway":
            text = open(path).read()
            s["gw_ups"] = s.get("gw_ups", 0) + 1
            C[cn]["snap"] = {"pool": _ev2_env(os.path.join(os.path.dirname(path), ".env")).get("IAS_SERVER_POOL", ""),
                             "mounts": "secai-ev2-vm_pool-home-a:/ias-pool-home-a" in text
                             and "secai-ev2-vm_pool-home-b:/ias-pool-home-b" in text,
                             "gid": 'group_add: ["10100"]' in text}
    save()
    sys.exit(0)


def _ev2_exec(a):
    i = 0
    while a[i].startswith("-"):
        unsupported("exec flag")
    name, cmd = a[i], a[i + 1:]
    if name not in C or C[name]["status"] != "running":
        die(f"Error response from daemon: container {name} is not running", 1)
    if name.startswith("secai-ev2-vm-"):
        down = cmd[-1] in os.environ.get("FAKE_SLOT_DOWN", "").split(",")
        sys.exit(1 if down or os.environ.get("FAKE_SLOT_DOWN_IMAGE") == C[name]["image"] else 0)
    if name != "secai-docker-gateway" or cmd[:2] != ["python", "-c"]:
        unsupported("exec target")
    code = cmd[2]
    if "tool_audit" in code:
        v = os.environ.get("FAKE_LEDGER", "0")
        if v == "error":
            die("sqlite3.OperationalError: no such table: tool_audit", 1)
        print(v)
    elif "_parse_pool" in code:
        snap = C[name].get("snap") or {"pool": "", "mounts": False, "gid": False}
        urls = [x.split("|")[0] for x in snap["pool"].split(",") if x] or \
            [f"http://pentestcode-{k}:4096" for k in range(1, 25)]
        hosts = ",".join(sorted({urllib.parse.urlparse(u).hostname for u in urls}))
        ok = int(os.environ.get("FAKE_VM_POOL_OK", len(urls))) if hosts == "vm-a,vm-b" else len(urls)
        print(f"n={len(urls)} hosts={hosts} ok={ok} mounts={int(snap['mounts'])} gid={int(snap['gid'])}")
    else:
        unsupported("exec code")
    sys.exit(0)


if argv[:1] == ["compose"]:
    _ev2_compose(argv[1:])
if argv[:1] == ["exec"]:
    _ev2_exec(argv[1:])
if argv[:1] == ["inspect"] and argv[1:3] == ["--format", "{{.State.Health.Status}}"]:
    bad = os.environ.get("FAKE_UNHEALTHY", "").split(",")
    for n in argv[3:]:
        print("healthy" if n in C and C[n]["status"] == "running" and n not in bad else "unhealthy")
    sys.exit(0)
'''

CURL_EXT = r'''
_bad = os.environ.get("FAKE_HEALTH_BAD_UPS", "")
if port == "8131" and _bad and str(json.load(open(os.environ["FAKE_STATE"])).get("gw_ups", 0)) in _bad.split(","):
    sys.exit(7)
'''


def _inject(src: str, marker: str, ext: str) -> str:
    assert src.count(marker) == 1, f"harness gốc đổi, không thấy mốc {marker!r}"
    return src.replace(marker, ext + marker)


class EvSandbox(Sandbox):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self._stub("docker", f"#!{sys.executable}\n" + _inject(DOCKER_STUB, 'cmd = argv[0] if argv else ""\n', DOCKER_EXT))
        self._stub("curl", f"#!{sys.executable}\n" + _inject(CURL_STUB, 'if path == "/health":\n', CURL_EXT))
        self.compose.write_text(FIXTURE.read_text().replace("secai-agent-gateway:main-00000000-20261120", self.prod_tag))
        self.compose.chmod(0o664)
        self.envf = self.docker_dir / ".env"
        self.envf.write_text("# prod env giả\nQWEN_BASE_URL=http://10.0.0.1:1\nQWEN_API_KEY=sk-fake-not-real\n"
                             "QWEN_MODEL=fake-model\nIAS_POOL_GPU_COUNT=2\nIAS_POOL_SLOTS_PER_GPU=12\nIAS_SERVER_POOL=\n")
        self.envf.chmod(0o600)
        # repo: compose VM thật + build.sh giả (in tag như bản thật), đẩy lên origin/main
        (self.repo / "deploy" / "ev2-vm").mkdir(parents=True)
        (self.repo / "deploy" / "ev2-vm" / "compose.yml").write_text((ROOT / "deploy" / "ev2-vm" / "compose.yml").read_text())
        b = self.repo / "stack" / "images" / "pentestcode-vm" / "build.sh"
        b.parent.mkdir(parents=True)
        b.write_text(f'#!/bin/sh\nset -e\necho "$1" >> "{root}/build.log"\n'
                     'sha=$(git -C "$(dirname "$0")/../../.." rev-parse "$1^{commit}")\n'
                     'echo "fake build log" >&2\necho "noise"\n'
                     'echo "secai-pentestcode-vm:$(echo "$sha" | cut -c1-8)-$(date +%Y%m%d)"\n')
        b.chmod(0o755)
        self.c3 = self._commit("feat: compose VM")
        sh(REAL_GIT, "push", "-q", "origin", "main", cwd=self.repo, env=self.genv)
        self.build_log = root / "build.log"
        self.build_log.write_text("")
        self.add_image(OLD_IMG, days_ago=30)
        for n in OLD:
            self.add_container(f"secai-docker-{n}", OLD_IMG)
        self.save()
        self.script = SCRIPT  # chạy tại chỗ: cần ev2_vm_patch.py + stack/lib/pool.sh thật cạnh nó
        self.state_env = self.releases / "ev2-vm" / "state.env"
        self.vm_tag = f"secai-pentestcode-vm:{self.c3[:8]}-{self.today}"

    def state_kv(self) -> dict[str, str]:
        return dict(x.split("=", 1) for x in self.state_env.read_text().splitlines() if "=" in x)

    def execs(self) -> list[list[str]]:
        return [a for a in self.docker_calls() if a[:1] == ["exec"]]

    def all_logs(self) -> str:
        return self.docker_log.read_text() + self.curl_log.read_text() + self.seq_log.read_text() + self.git_log.read_text()

    def set_gateway_pool(self, vm: bool) -> None:
        st = self.load()
        pool = subprocess.run(["bash", str(ROOT / "stack" / "lib" / "pool.sh"), "12"], capture_output=True, text=True).stdout.strip()
        st["containers"]["secai-docker-gateway"]["snap"] = {"pool": pool if vm else "", "mounts": vm, "gid": vm}
        self.state_file.write_text(json.dumps(st))

    def term_on_first_sleep(self, sig: str = "TERM") -> None:
        """sleep giả gửi tín hiệu cho script ở lần gọi đầu (mô phỏng SSH rớt giữa vòng chờ)."""
        mark = self.root / "term-sent"
        self._stub("sleep", f'#!/bin/sh\n[ -e "{mark}" ] || {{ : > "{mark}"; kill -{sig} $PPID; }}\nexit 0\n')

    def run_dead_stderr(self, *args: str, **extra_env: str) -> int:
        """stderr = /dev/full: mọi lần ghi stderr lỗi ENOSPC, như tty đã bị HUP."""
        with open("/dev/full", "w") as full:
            return subprocess.run(["bash", str(self.script), *args], cwd=self.root, env={**self.env, **extra_env},
                                  stdout=subprocess.DEVNULL, stderr=full, timeout=180).returncode

    def up(self) -> None:
        res = self.run("up", self.c3)
        assert res.returncode == 0, res.stderr + res.stdout
        self.docker_log.write_text(""), self.seq_log.write_text(""), self.curl_log.write_text("")

    def switched(self) -> None:
        self.up()
        self.before_env, self.before_compose = self.envf.read_bytes(), self.compose.read_bytes()
        res = self.run("switch", "--yes")
        assert res.returncode == 0, res.stderr + res.stdout
        self.docker_log.write_text(""), self.seq_log.write_text(""), self.curl_log.write_text("")


@pytest.fixture
def ev(tmp_path: Path) -> EvSandbox:
    return EvSandbox(tmp_path)


def gw_ups(sb: EvSandbox) -> list[int]:
    return [i for i, x in enumerate(sb.sequence()) if x[:2] == ["docker", "compose"] and x[-1] == "gateway" and "up" in x]


def idx(sb: EvSandbox, pred) -> list[int]:
    return [i for i, x in enumerate(sb.sequence()) if pred(x)]


def is_exec(x, marker: str) -> bool:
    return x[:3] == ["docker", "exec", "secai-docker-gateway"] and marker in x[-1]


# ------------------------------------------------------------------ up
def test_up_builds_installs_and_waits_24_slots(ev: EvSandbox) -> None:
    res = ev.run("up", ev.c3)
    assert res.returncode == 0, res.stderr + res.stdout
    assert ev.build_log.read_text().split() == [ev.c3]
    copy = ev.docker_dir / "ev2-vm" / "compose.yml"
    assert copy.read_text() == (ROOT / "deploy" / "ev2-vm" / "compose.yml").read_text()
    assert (ev.docker_dir / "ev2-vm" / "SOURCE_SHA").read_text().strip() == ev.c3
    ups = [a for a in ev.docker_calls() if a[:1] == ["compose"]]
    assert ups == [["compose", "-p", "secai-ev2-vm", "--env-file", str(ev.envf), "-f", str(copy), "up", "-d"]]
    cs = ev.load()["containers"]
    assert cs["secai-ev2-vm-a"]["image"] == cs["secai-ev2-vm-b"]["image"] == ev.vm_tag
    probes = {(a[1], a[-1]) for a in ev.execs()}
    assert probes == {("secai-ev2-vm-a", str(p)) for p in range(5101, 5113)} | {("secai-ev2-vm-b", str(p)) for p in range(5201, 5213)}
    for a in ev.execs():
        assert a[2:4] == ["sh", "-c"]
        assert '-u "ias:$OPENCODE_SERVER_PASSWORD"' in a[4] and "200" in a[4] and "401" in a[4]
    assert ev.state_kv() == {"VM_IMAGE": ev.vm_tag, "SOURCE_SHA": ev.c3, "MODE": "old", "RETIRED": "0"}
    # up chỉ thêm mật khẩu (compose VM bắt buộc), chưa đổi pool của gateway
    env = ev.envf.read_text()
    assert "IAS_SERVER_POOL=\n" in env and "AGENT_POC_SOURCES_PATH" not in env and env.count("IAS_SERVER_PASSWORD=") == 1
    assert (ev.envf.stat().st_mode & 0o777) == 0o600
    pw = env.split("IAS_SERVER_PASSWORD=")[1].split("\n")[0]
    assert pw not in res.stdout + res.stderr + ev.all_logs()
    assert not gw_ups(ev)


def test_up_refuses_sha_not_on_origin_main(ev: EvSandbox) -> None:
    sh(REAL_GIT, "checkout", "-q", "-b", "side", cwd=ev.repo, env=ev.genv)
    (ev.repo / "x.txt").write_text("x\n")
    side = ev._commit("nhánh chưa merge")
    res = ev.run("up", side)
    assert res.returncode != 0 and "origin/main" in res.stderr
    assert ev.build_log.read_text() == "" and ev.mutating() == []
    assert not ev.state_env.exists()


def test_up_fails_when_a_slot_never_answers(ev: EvSandbox) -> None:
    res = ev.run("up", ev.c3, FAKE_SLOT_DOWN="5207")
    assert res.returncode != 0 and "5207" in res.stderr


def test_up_when_serving_vm_checks_ledger(ev: EvSandbox) -> None:
    ev.switched()
    res = ev.run("up", ev.c3, FAKE_LEDGER="1")
    assert res.returncode != 0 and "exploit" in res.stderr
    assert not [a for a in ev.docker_calls() if a[:1] == ["compose"]]


def test_up_in_vm_mode_recreates_gateway_under_lock_and_checks_pool(ev: EvSandbox) -> None:
    ev.switched()
    res = ev.run("up", ev.c3)
    assert res.returncode == 0, res.stderr + res.stdout
    vm_up = idx(ev, lambda x: x[:4] == ["docker", "compose", "-p", "secai-ev2-vm"])
    up = gw_ups(ev)
    pool = idx(ev, lambda x: is_exec(x, "_parse_pool"))
    health = idx(ev, lambda x: x == ["curl", "http://127.0.0.1:8131/health"])
    assert len(vm_up) == 1 and len(up) == 1
    assert min(health) < vm_up[0] < up[0] < max(health) < max(pool)
    assert ev.state_kv()["MODE"] == "vm"
    with open(ev.releases / "gateway-deploy.lock", "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert "lock" in ev.run("up", ev.c3).stderr


def test_up_in_vm_mode_restores_previous_vm_when_probe_fails(ev: EvSandbox) -> None:
    ev.switched()
    copy = ev.docker_dir / "ev2-vm" / "compose.yml"
    old_copy = copy.read_bytes()
    f = ev.repo / "deploy" / "ev2-vm" / "compose.yml"
    f.write_text(f.read_text() + "# bản mới\n")
    c4 = ev._commit("feat: compose VM mới")
    sh(REAL_GIT, "push", "-q", "origin", "main", cwd=ev.repo, env=ev.genv)
    new_tag = f"secai-pentestcode-vm:{c4[:8]}-{ev.today}"
    res = ev.run("up", c4, FAKE_SLOT_DOWN_IMAGE=new_tag)
    assert res.returncode != 0 and "quay lại" in res.stderr
    cs = ev.load()["containers"]
    assert cs["secai-ev2-vm-a"]["image"] == cs["secai-ev2-vm-b"]["image"] == ev.vm_tag
    assert copy.read_bytes() == old_copy
    assert (ev.docker_dir / "ev2-vm" / "SOURCE_SHA").read_text().strip() == ev.c3
    assert ev.state_kv()["VM_IMAGE"] == ev.vm_tag and ev.state_kv()["SOURCE_SHA"] == ev.c3
    assert not gw_ups(ev)


# ------------------------------------------------------------------ switch
def test_switch_order(ev: EvSandbox) -> None:
    ev.up()
    env0, comp0 = ev.envf.read_bytes(), ev.compose.read_bytes()
    res = ev.run("switch", "--yes")
    assert res.returncode == 0, res.stderr + res.stdout
    ledger = idx(ev, lambda x: is_exec(x, "tool_audit"))
    up = gw_ups(ev)
    health = idx(ev, lambda x: x == ["curl", "http://127.0.0.1:8131/health"])
    pool = idx(ev, lambda x: is_exec(x, "_parse_pool"))
    assert len(ledger) == 1 and len(up) == 1
    assert ledger[0] < up[0] < max(health) < max(pool)
    assert any(h < up[0] for h in health)  # git_sha đọc trước khi đổi
    assert ["docker", "compose", "-f", str(ev.compose), "up", "-d", "--no-deps", "--no-build", "gateway"] in ev.sequence()
    # sao lưu 600 trong ev2-vm-<ngày> (700), đúng byte trước khi đổi
    bk = ev.releases / f"ev2-vm-{ev.today}"
    assert (bk.stat().st_mode & 0o777) == 0o700
    baks = sorted(bk.iterdir())
    assert all((p.stat().st_mode & 0o777) == 0o600 for p in baks)
    assert env0 in [p.read_bytes() for p in baks] and comp0 in [p.read_bytes() for p in baks]
    # gateway được recreate SAU khi patch: env pool VM, mount, group 10100
    snap = ev.load()["containers"]["secai-docker-gateway"]["snap"]
    assert snap["pool"].count("http://vm-") == 24 and snap["mounts"] and snap["gid"]
    assert (ev.compose.stat().st_mode & 0o777) == 0o664
    st = ev.state_kv()
    assert st["MODE"] == "vm" and st["RETIRED"] == "0" and st["VM_IMAGE"] == ev.vm_tag
    pw = ev.envf.read_text().split("IAS_SERVER_PASSWORD=")[1].split("\n")[0]
    assert pw not in res.stdout + res.stderr + ev.all_logs()
    for p in baks:
        assert pw not in p.name


def test_switch_reverts_on_signal(ev: EvSandbox) -> None:
    ev.up()
    env0, comp0 = ev.envf.read_bytes(), ev.compose.read_bytes()
    ev.term_on_first_sleep()
    res = ev.run("switch", "--yes", FAKE_HEALTH_BAD_UPS="1")  # health chưa lên → vòng chờ gọi sleep → TERM
    assert res.returncode != 0 and "hoàn tác" in res.stderr
    assert ev.envf.read_bytes() == env0 and ev.compose.read_bytes() == comp0
    assert len(gw_ups(ev)) == 2 and ev.state_kv()["MODE"] == "old"


@pytest.mark.parametrize("sig", ["TERM", "HUP"])
def test_switch_reverts_on_signal_with_dead_stderr(ev: EvSandbox, sig: str) -> None:
    ev.up()
    env0, comp0 = ev.envf.read_bytes(), ev.compose.read_bytes()
    ev.term_on_first_sleep(sig)
    rc = ev.run_dead_stderr("switch", "--yes", FAKE_HEALTH_BAD_UPS="1")
    assert rc != 0
    assert len(gw_ups(ev)) == 2  # đã vào cửa sổ đã patch (recreate lần 1) rồi mới hoàn tác (lần 2)
    assert ev.envf.read_bytes() == env0 and ev.compose.read_bytes() == comp0
    assert ev.state_kv()["MODE"] == "old"


def test_switch_refuses_when_env_pool_already_set(ev: EvSandbox) -> None:
    ev.up()
    subprocess.run([sys.executable, "-I", str(PATCH), "env-apply", str(ev.envf)], check=True, capture_output=True)
    env1, comp0 = ev.envf.read_bytes(), ev.compose.read_bytes()  # kill -9 giữa env-apply và compose-apply
    res = ev.run("switch", "--yes")
    assert res.returncode != 0 and "IAS_SERVER_POOL" in res.stderr
    assert ev.envf.read_bytes() == env1 and ev.compose.read_bytes() == comp0 and not ev.execs()
    assert not (ev.releases / "ev2-vm" / "pool-before.txt").exists()


def test_switch_refuses_when_compose_already_patched(ev: EvSandbox) -> None:
    ev.up()
    subprocess.run([sys.executable, "-I", str(PATCH), "compose-apply", str(ev.compose)], check=True, capture_output=True)
    comp = ev.compose.read_bytes()
    res = ev.run("switch", "--yes")
    assert res.returncode != 0 and "# ev2-vm" in res.stderr
    assert ev.compose.read_bytes() == comp and not gw_ups(ev) and not ev.execs()
    assert not (ev.releases / "ev2-vm" / "pool-before.txt").exists()


def test_switch_refuses_when_gateway_already_on_vm_pool(ev: EvSandbox) -> None:
    ev.up()
    ev.set_gateway_pool(vm=True)
    comp0 = ev.compose.read_bytes()
    res = ev.run("switch", "--yes")
    assert res.returncode != 0 and "pool VM" in res.stderr
    assert ev.compose.read_bytes() == comp0 and not gw_ups(ev)
    assert not (ev.releases / "ev2-vm" / "pool-before.txt").exists()


def test_switch_reverts_when_gateway_cannot_auth_to_all_slots(ev: EvSandbox) -> None:
    ev.up()
    env0, comp0 = ev.envf.read_bytes(), ev.compose.read_bytes()
    res = ev.run("switch", "--yes", FAKE_VM_POOL_OK="23")  # vd. .env có mật khẩu khác VM → slot trả 401
    assert res.returncode != 0 and "ok=23" in res.stderr and "hoàn tác" in res.stderr
    assert ev.envf.read_bytes() == env0 and ev.compose.read_bytes() == comp0
    assert len(gw_ups(ev)) == 2 and ev.state_kv()["MODE"] == "old"


def test_switch_refuses_when_env_has_no_password(ev: EvSandbox) -> None:
    ev.up()
    ev.envf.write_text("".join(x + "\n" for x in ev.envf.read_text().splitlines() if not x.startswith("IAS_SERVER_PASSWORD=")))
    env0, comp0 = ev.envf.read_bytes(), ev.compose.read_bytes()
    res = ev.run("switch", "--yes")
    assert res.returncode != 0 and "IAS_SERVER_PASSWORD" in res.stderr
    assert ev.envf.read_bytes() == env0 and ev.compose.read_bytes() == comp0
    assert "IAS_SERVER_PASSWORD=" not in ev.envf.read_text()
    assert not gw_ups(ev) and not ev.execs()


def test_switch_requires_yes_and_up(ev: EvSandbox) -> None:
    res = ev.run("switch")
    assert res.returncode != 0 and "--yes" in res.stderr
    res = ev.run("switch", "--yes")
    assert res.returncode != 0 and "up" in res.stderr
    assert ev.mutating() == []


def test_switch_refuses_while_lock_held(ev: EvSandbox) -> None:
    ev.up()
    comp0 = ev.compose.read_bytes()
    with open(ev.releases / "gateway-deploy.lock", "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        res = ev.run("switch", "--yes")
    assert res.returncode != 0 and "lock" in res.stderr
    assert ev.compose.read_bytes() == comp0 and not ev.execs()


def test_switch_auto_revert_on_bad_health(ev: EvSandbox) -> None:
    ev.up()
    env0, comp0 = ev.envf.read_bytes(), ev.compose.read_bytes()
    res = ev.run("switch", "--yes", FAKE_HEALTH_BAD_UPS="1")
    assert res.returncode != 0 and "hoàn tác" in res.stderr
    assert ev.envf.read_bytes() == env0 and ev.compose.read_bytes() == comp0
    assert (ev.compose.stat().st_mode & 0o777) == 0o664 and (ev.envf.stat().st_mode & 0o777) == 0o600
    assert len(gw_ups(ev)) == 2
    assert ev.load()["containers"]["secai-docker-gateway"]["snap"] == {"pool": "", "mounts": False, "gid": False}
    assert ev.state_kv()["MODE"] == "old"


@pytest.mark.parametrize("ledger", ["1", "error", "garbage"])
def test_switch_refuses_when_exploit_active(ev: EvSandbox, ledger: str) -> None:
    ev.up()
    env0, comp0 = ev.envf.read_bytes(), ev.compose.read_bytes()
    res = ev.run("switch", "--yes", FAKE_LEDGER=ledger)
    assert res.returncode != 0 and "exploit" in res.stderr
    assert ev.envf.read_bytes() == env0 and ev.compose.read_bytes() == comp0 and not gw_ups(ev)


def test_switch_force_skips_ledger_guard(ev: EvSandbox) -> None:
    ev.up()
    res = ev.run("switch", "--yes", "--force", FAKE_LEDGER="3")
    assert res.returncode == 0, res.stderr
    assert ev.state_kv()["MODE"] == "vm"


def test_switch_refuses_when_vm_slot_down(ev: EvSandbox) -> None:
    ev.up()
    comp0 = ev.compose.read_bytes()
    res = ev.run("switch", "--yes", FAKE_SLOT_DOWN="5112")
    assert res.returncode != 0 and "5112" in res.stderr
    assert ev.compose.read_bytes() == comp0 and not gw_ups(ev)


# ------------------------------------------------------------------ rollback / retire
def test_rollback_not_retired(ev: EvSandbox) -> None:
    ev.switched()
    res = ev.run("rollback", "--yes")
    assert res.returncode == 0, res.stderr + res.stdout
    assert ev.compose.read_bytes() == ev.before_compose
    assert ev.envf.read_bytes() == ev.before_env  # mật khẩu đã có từ lúc up, giữ nguyên
    assert len(gw_ups(ev)) == 1
    assert not [a for a in ev.docker_calls() if a[:1] == ["compose"] and "pentestcode-24" in a]
    assert ev.load()["containers"]["secai-docker-gateway"]["snap"]["pool"] == ""
    assert max(idx(ev, lambda x: is_exec(x, "_parse_pool"))) > gw_ups(ev)[0]  # pool kiểm lại sau recreate
    assert ev.state_kv()["MODE"] == "old"


def test_rollback_auto_revert_on_bad_health(ev: EvSandbox) -> None:
    ev.switched()  # recreate gateway lần 1
    env1, comp1 = ev.envf.read_bytes(), ev.compose.read_bytes()
    res = ev.run("rollback", "--yes", FAKE_HEALTH_BAD_UPS="2")
    assert res.returncode != 0 and "hoàn tác" in res.stderr
    assert ev.envf.read_bytes() == env1 and ev.compose.read_bytes() == comp1
    assert len(gw_ups(ev)) == 2
    assert ev.load()["containers"]["secai-docker-gateway"]["snap"]["mounts"] is True
    assert ev.state_kv()["MODE"] == "vm"


def test_rollback_reverts_on_signal(ev: EvSandbox) -> None:
    ev.switched()
    env1, comp1 = ev.envf.read_bytes(), ev.compose.read_bytes()
    ev.term_on_first_sleep()
    res = ev.run("rollback", "--yes", FAKE_HEALTH_BAD_UPS="2")
    assert res.returncode != 0 and "hoàn tác" in res.stderr
    assert ev.envf.read_bytes() == env1 and ev.compose.read_bytes() == comp1 and ev.state_kv()["MODE"] == "vm"


@pytest.mark.parametrize("sig", ["TERM", "HUP"])
def test_rollback_reverts_on_signal_with_dead_stderr(ev: EvSandbox, sig: str) -> None:
    ev.switched()
    env1, comp1 = ev.envf.read_bytes(), ev.compose.read_bytes()
    ev.term_on_first_sleep(sig)
    rc = ev.run_dead_stderr("rollback", "--yes", FAKE_HEALTH_BAD_UPS="2")
    assert rc != 0
    assert len(gw_ups(ev)) == 2
    assert ev.envf.read_bytes() == env1 and ev.compose.read_bytes() == comp1 and ev.state_kv()["MODE"] == "vm"


def test_rollback_retired_starts_old_first(ev: EvSandbox) -> None:
    ev.switched()
    assert ev.run("retire", "--yes").returncode == 0
    ev.docker_log.write_text(""), ev.seq_log.write_text("")
    res = ev.run("rollback", "--yes")
    assert res.returncode == 0, res.stderr + res.stdout
    # up (không phải start): container cũ được tạo lại theo .env hiện tại (QWEN_* có thể đã đổi)
    start = idx(ev, lambda x: x == ["docker", "compose", "-f", str(ev.compose), "up", "-d", "--no-deps", "--no-build", *OLD])
    healthy = idx(ev, lambda x: x[:3] == ["docker", "inspect", "--format"])
    up = gw_ups(ev)
    assert len(start) == 1 and not idx(ev, lambda x: x[:2] == ["docker", "compose"] and "start" in x)
    assert start[0] < min(healthy) and max(healthy) < up[0]
    assert all(c["status"] == "running" for n, c in ev.load()["containers"].items() if n.startswith("secai-docker-pentestcode"))
    assert ev.compose.read_bytes() == ev.before_compose
    assert ev.state_kv()["MODE"] == "old" and ev.state_kv()["RETIRED"] == "0"


def test_rollback_retired_stops_if_old_never_healthy(ev: EvSandbox) -> None:
    ev.switched()
    assert ev.run("retire", "--yes").returncode == 0
    patched = ev.compose.read_bytes()
    res = ev.run("rollback", "--yes", FAKE_UNHEALTHY="secai-docker-pentestcode-3")
    assert res.returncode != 0 and "healthy" in res.stderr
    assert ev.compose.read_bytes() == patched and not gw_ups(ev)


def test_rollback_refuses_when_exploit_active(ev: EvSandbox) -> None:
    ev.switched()
    res = ev.run("rollback", "--yes", FAKE_LEDGER="2")
    assert res.returncode != 0 and "exploit" in res.stderr and not gw_ups(ev)


def test_retire_only_stops_never_rm(ev: EvSandbox) -> None:
    ev.switched()
    res = ev.run("retire", "--yes")
    assert res.returncode == 0, res.stderr + res.stdout
    calls = ev.docker_calls()
    assert not [a for a in calls if {"rm", "down", "rmi", "kill"} & set(a)]
    stops = [a for a in calls if a[:1] == ["compose"] and "stop" in a]
    assert stops == [["compose", "-f", str(ev.compose), "stop", *OLD]]
    cs = ev.load()["containers"]
    assert all(cs[f"secai-docker-{n}"]["status"] == "exited" for n in OLD)
    assert cs["secai-docker-gateway"]["status"] == "running" and cs["secai-ev2-vm-a"]["status"] == "running"
    assert ev.state_kv()["RETIRED"] == "1"


def test_retire_refuses_when_gateway_not_on_vm_pool(ev: EvSandbox) -> None:
    ev.switched()
    ev.set_gateway_pool(vm=False)  # MODE=vm nhưng gateway thực tế đang dùng pool cũ
    res = ev.run("retire", "--yes")
    assert res.returncode != 0 and "pool VM" in res.stderr
    assert not [a for a in ev.docker_calls() if a[:1] == ["compose"]]
    assert ev.state_kv()["RETIRED"] == "0"


def test_retire_refuses_unless_mode_vm(ev: EvSandbox) -> None:
    ev.up()
    res = ev.run("retire", "--yes")
    assert res.returncode != 0 and "MODE" in res.stderr
    assert not [a for a in ev.docker_calls() if a[:1] == ["compose"]]


def test_unknown_mode_is_rejected(ev: EvSandbox) -> None:
    res = ev.run("status")
    assert res.returncode != 0 and "usage" in res.stderr


# ------------------------------------------------------------------ release-prod.sh vẫn chỉ đổi dòng image
def test_release_prod_touches_only_image_line(tmp_path: Path) -> None:
    sb = Sandbox(tmp_path)
    sb.compose.write_text(FIXTURE.read_text().replace("secai-agent-gateway:main-00000000-20261120", sb.prod_tag))
    assert subprocess.run([sys.executable, "-I", str(PATCH), "compose-apply", str(sb.compose)]).returncode == 0
    before = sb.compose.read_text().splitlines()
    res = sb.run("run", "--yes")
    assert res.returncode == 0, res.stderr[-2000:]
    after = sb.compose.read_text().splitlines()
    assert len(before) == len(after)
    diff = [(a, b) for a, b in zip(before, after) if a != b]
    assert diff == [(f"    image: {sb.prod_tag}", f"    image: {sb.new_tag}")]
    assert sum(x.endswith("# ev2-vm") for x in after) == 5


# ------------------------------------------------------------------ đoạn python gửi vào gateway (chạy thật)
@pytest.fixture
def snippets(ev: EvSandbox) -> dict[str, str]:
    ev.up()
    assert ev.run("switch", "--yes").returncode == 0
    codes = {}
    for a in ev.docker_calls():
        if a[:3] == ["exec", "secai-docker-gateway", "python"]:
            codes["ledger" if "tool_audit" in a[-1] else "pool"] = a[-1]
    assert set(codes) == {"ledger", "pool"}
    return codes


def test_ledger_snippet_counts_only_unfinished_recent_runs(snippets: dict[str, str], tmp_path: Path) -> None:
    db = tmp_path / "gateway.db"
    con = sqlite3.connect(db)
    con.execute("create table tool_audit (idempotency_key text primary key, run_id text not null, tool_name text not null,"
                " payload_hash text not null, metadata text not null, created_at integer not null)")
    now = int(time.time())
    rows = [("a", "exploit_v2_http", now - 60),                               # đang chạy
            ("b", "exploit_v2_http", now - 60), ("b", "exploit_v2_final", now - 5),  # đã xong
            ("c", "exploit_v2_http", now - 4000),                             # quá 1800 s
            ("d", "exploit_v2_http", now - 100), ("d", "exploit_v2_http", now - 90)]  # 1 run, 2 dòng
    con.executemany("insert into tool_audit values (?, ?, ?, '', '{}', ?)",
                    [(f"k{i}", r, t, ts) for i, (r, t, ts) in enumerate(rows)])
    con.commit()
    out = subprocess.run([sys.executable, "-c", snippets["ledger"]], env={**os.environ, "GATEWAY_DB_PATH": str(db)},
                         capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "2"
    missing = subprocess.run([sys.executable, "-c", snippets["ledger"]],
                             env={**os.environ, "GATEWAY_DB_PATH": str(tmp_path / "none.db")}, capture_output=True, text=True)
    assert missing.returncode != 0  # không có DB → lỗi → script từ chối (fail closed)


@pytest.mark.parametrize("password,want_ok", [(PW, 3), ("sai-mat-khau", 0)])
def test_pool_snippet_checks_gateway_auth_to_each_slot(snippets: dict[str, str], tmp_path: Path,
                                                       password: str, want_ok: int) -> None:
    """Chạy đoạn pool thật (src thật) với 3 slot giả trên 127.0.0.1: 200 chỉ khi Basic ias:<PW>, ngược lại 401."""
    import base64
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    good = "Basic " + base64.b64encode(f"ias:{PW}".encode()).decode()

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200 if self.path == "/global/health" and self.headers.get("Authorization") == good else 401)
            self.end_headers()

        def log_message(self, *a):
            pass
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        port = srv.server_address[1]
        pool = ",".join(f"http://127.0.0.1:{port}|/ias-pool-home-a/slot{i}" for i in (1, 2, 3))
        env = {k: v for k, v in os.environ.items() if not k.startswith("IAS_")}
        env.update(PYTHONPATH=str(ROOT / "src"), IAS_SERVER_POOL=pool, IAS_SERVER_PASSWORD=password)
        out = subprocess.run([sys.executable, "-c", snippets["pool"]], env=env, cwd=tmp_path, capture_output=True,
                             text=True, timeout=60)
    finally:
        srv.shutdown()
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip().startswith(f"n=3 hosts=127.0.0.1 ok={want_ok} mounts=")
    assert password not in out.stdout + out.stderr
