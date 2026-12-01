"""scripts/serving-repoint.sh + scripts/serving_repoint_env.py, offline.

docker/curl/sleep giả trên PATH, .env prod giả, thư mục releases tạm:
  docker inspect   nhãn compose của gateway, image, health pool (FAKE_UNHEALTHY).
  docker compose   config --services / ps --services --filter status=running / ps -q / up (recreate: chụp env
                   từ .env của project dir, hoặc --env-file cho project secai-ev2-vm, như env_file thật).
  docker ps        container của project secai-ev2-vm.
  docker exec      ledger exploit-v2 (FAKE_LEDGER).
  curl             probe `-K -` (config đọc từ stdin: key không nằm trong argv; sai key → 401) và /health tính
                   từ env đã chụp của gateway (LLM_X có mặt thì thắng QWEN_X, như pydantic AliasChoices).
Mọi argv của docker/curl được ghi lại để dò rò rỉ key.
"""
from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "serving-repoint.sh"
HELPER = ROOT / "scripts" / "serving_repoint_env.py"

OLD_ENV = """# prod env giả
LLM_PROVIDER=
QWEN_BASE_URL=http://10.0.0.5:8000/v1
QWEN_API_KEY=OLDKEY-llm-0000
QWEN_MODEL=old-llm
QWEN_CONTEXT_WINDOW=131072
EMBEDDING_API_URL=http://10.0.0.5:8001
RERANKER_API_URL=http://10.0.0.5:8002
EMBEDDING_API_KEY=OLDKEY-emb-0000
RERANKER_API_KEY=OLDKEY-rer-0000
EMBEDDING_MODEL=old-emb
RERANKER_MODEL=old-rer
IAS_SERVER_PASSWORD=OLDPW-not-touched
OTHER_SETTING=keep-me
"""
NEW_KEYS = {"llm": "NEWKEY-llm-s3cr3t-1111", "embedding": "NEWKEY-emb-s3cr3t-2222", "reranker": "NEWKEY-rer-s3cr3t-3333"}
NEW_INPUT = f"""# serving mới (máy thuê)
LLM_BASE_URL=http://10.9.9.9:8000/v1
LLM_API_KEY={NEW_KEYS['llm']}
LLM_MODEL=new-llm
EMBEDDING_API_URL=http://10.9.9.9:8001
EMBEDDING_MODEL=new-emb
EMBEDDING_API_KEY={NEW_KEYS['embedding']}
RERANKER_API_URL=http://10.9.9.9:8002
RERANKER_MODEL=new-rer
RERANKER_API_KEY={NEW_KEYS['reranker']}
"""
SECRETS = list(NEW_KEYS.values()) + ["OLDKEY-llm-0000", "OLDKEY-emb-0000", "OLDKEY-rer-0000", "OLDPW-not-touched"]

DOCKER = r'''
import json, os, sys
st_path = os.environ["FAKE_STATE"]
st = json.load(open(st_path))
argv = sys.argv[1:]
with open(os.environ["FAKE_DOCKER_LOG"], "a") as fh:
    fh.write(json.dumps(argv) + "\n")
C = st["containers"]

def save():
    json.dump(st, open(st_path, "w"))

def die(msg, rc=1):
    print(msg, file=sys.stderr); sys.exit(rc)

def envfile(path):
    d = {}
    if os.path.exists(path):
        for line in open(path):
            k, eq, v = line.rstrip("\n").partition("=")
            if eq and not k.startswith("#") and k not in d:
                d[k] = v
    return d

if argv[:1] == ["inspect"]:
    fmt, names = argv[2], argv[3:]
    bad = os.environ.get("FAKE_UNHEALTHY", "").split(",")
    for n in names:
        if n not in C:
            die(f"Error: No such object: {n}")
        c = C[n]
        if "com.docker.compose.project" in fmt:
            print(f"{c['project']}|{c['config_files']}")
        elif ".Config.Image" in fmt:
            print(c["image"])
        elif ".State" in fmt:
            print("unhealthy" if n in bad or c["status"] != "running" else "healthy")
        else:
            die("unsupported inspect format", 99)
    sys.exit(0)

if argv[:1] == ["ps"]:
    proj = argv[argv.index("--filter") + 1].split("=", 2)[2]
    for n, c in sorted(C.items()):
        if c["project"] == proj and c["status"] == "running":
            print(n)
    sys.exit(0)

if argv[:1] == ["exec"]:
    v = os.environ.get("FAKE_LEDGER", "0")
    if v == "error":
        die("no such table")
    print(v); sys.exit(0)

if argv[:1] == ["compose"]:
    a, proj, files, envf = argv[1:], "secai-docker", [], None
    while a and a[0].startswith("-"):
        if a[0] == "-p": proj = a[1]; a = a[2:]
        elif a[0] == "-f": files.append(a[1]); a = a[2:]
        elif a[0] == "--env-file": envf = a[1]; a = a[2:]
        else: die("unsupported compose flag", 99)
    sub, rest = a[0], a[1:]
    compose = os.path.abspath(files[0])
    envf = envf or os.path.join(os.path.dirname(compose), ".env")
    if sub == "config" and rest == ["--services"]:
        print("\n".join(st["services"])); sys.exit(0)
    mine = {n: c for n, c in C.items() if c["project"] == proj}
    if sub == "ps" and rest == ["--services", "--filter", "status=running"]:
        print("\n".join(c["service"] for c in mine.values() if c["status"] == "running")); sys.exit(0)
    if sub == "ps" and rest[:1] == ["-q"]:
        for n, c in mine.items():
            if c["service"] in rest[1:]:
                print(n)
        sys.exit(0)
    if sub == "up":
        svcs = [x for x in rest if not x.startswith("-")]
        if proj == "secai-ev2-vm":
            if not os.environ.get("VM_IMAGE"):
                die("required variable VM_IMAGE is missing")
            svcs = [c["service"] for c in mine.values()]
        env = envfile(envf)
        for svc in svcs:
            n = next((n for n, c in C.items() if c["project"] == proj and c["service"] == svc), None)
            if n is None:
                die(f"no such service: {svc}")
            C[n]["status"] = "running"
            C[n]["env"] = env
            C[n]["ups"] = C[n].get("ups", 0) + 1
            if proj == "secai-ev2-vm":
                C[n]["image"] = os.environ["VM_IMAGE"]
        save(); sys.exit(0)
die("unsupported docker call", 99)
'''

CURL = r'''
import json, os, sys
from urllib.parse import urlsplit
argv = sys.argv[1:]
with open(os.environ["FAKE_CURL_LOG"], "a") as fh:
    fh.write(json.dumps(argv) + "\n")
down = os.environ.get("FAKE_DOWN", "").split(",")
served = os.environ.get("FAKE_SERVED", "new-llm,new-emb,new-rer,old-llm,old-emb,old-rer").split(",")

if "-K" in argv:
    assert argv[argv.index("-K") + 1] == "-"
    cfg = {}
    for line in sys.stdin.read().splitlines():
        k, _, v = line.partition(" = ")
        v = json.loads(v)  # chuỗi "..." với \" và \\ giống JSON
        cfg.setdefault(k, []).append(v)
    url = cfg["url"][0]
    auth = [h for h in cfg.get("header", []) if h.startswith("Authorization: Bearer ")]
    role = "llm" if url.endswith("/models") else "embedding" if url.endswith("/v1/embeddings") else "reranker"
    if role in down:
        sys.exit(7)
    if not auth or auth[0].split(" ", 2)[2] != os.environ.get(f"FAKE_KEY_{role}"):
        sys.exit(22)  # 401
    if role == "llm":
        print(json.dumps({"data": [{"id": m} for m in served]})); sys.exit(0)
    body = json.loads(cfg["data"][0])
    if body["model"] not in served:
        sys.exit(22)  # 404 model
    if role == "embedding":
        print(json.dumps({"model": body["model"], "data": [{"embedding": [0.1, 0.2]}]}))
    else:
        print(json.dumps({"model": body["model"], "results": [{"index": 0, "relevance_score": 0.9}]}))
    sys.exit(0)

url = [x for x in argv if x.startswith("http")][0]
st = json.load(open(os.environ["FAKE_STATE"]))
gw = st["containers"]["secai-docker-gateway"]
if not url.endswith("/health") or str(gw.get("ups", 0)) in os.environ.get("FAKE_HEALTH_DOWN_UPS", "").split(","):
    sys.exit(7)
env = gw["env"]
bad = str(gw.get("ups", 0)) in os.environ.get("FAKE_HEALTH_BAD_UPS", "").split(",")
dead = os.environ.get("FAKE_DEAD_HOSTS", "").split(",")
def pick(part):  # pydantic AliasChoices("llm_x", "qwen_x"): dòng LLM_X có mặt (kể cả rỗng) thắng
    return env[f"LLM_{part}"] if f"LLM_{part}" in env else env.get(f"QWEN_{part}", "")
def hp(u):
    p = urlsplit(u); return f"{p.hostname}:{p.port}"
llm_ok = not bad and bool(pick("MODEL")) and urlsplit(pick("BASE_URL")).hostname not in dead
row = lambda role, pre: {"role": role, "ok": not bad and urlsplit(env[pre + "_API_URL"]).hostname not in dead,
                         "model": env[pre + "_MODEL"], "endpoint": hp(env[pre + "_API_URL"]), "detail": None}
print(json.dumps({"status": "ok", "git_sha": "deadbeef", "llm": llm_ok, "qwen": llm_ok,
                  "serving": {"embedding": row("embedding", "EMBEDDING"), "reranker": row("reranker", "RERANKER")}}))
'''


class SB:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.bin, self.home = root / "bin", root / "home"
        self.releases, self.docker_dir = root / "releases", root / "secai-docker"
        for d in (self.bin, self.home, self.releases, self.docker_dir):
            d.mkdir()
        self.compose = self.docker_dir / "docker-compose.yml"
        self.compose.write_text("services: {}\n")
        self.envf = self.docker_dir / ".env"
        self.envf.write_text(OLD_ENV)
        self.envf.chmod(0o600)
        self.input = root / "serving.env"
        self.input.write_text(NEW_INPUT)
        self.input.chmod(0o600)
        self.state = root / "state.json"
        self.docker_log, self.curl_log, self.versions_log = root / "docker.log", root / "curl.log", root / "versions.log"
        for f in (self.docker_log, self.curl_log, self.versions_log):
            f.write_text("")
        self.pointer = self.releases / "serving-repoint.bak"
        old = dict(x.split("=", 1) for x in OLD_ENV.splitlines() if "=" in x and not x.startswith("#"))
        cs = {}
        for svc, status in (("gateway", "running"), ("qdrant", "running"), ("pentestcode", "running"),
                            ("pentestcode-1", "running"), ("pentestcode-2", "exited")):
            cs[f"secai-docker-{svc}"] = {"service": svc, "project": "secai-docker", "config_files": str(self.compose),
                                         "image": f"img-{svc}:1", "status": status, "env": old, "ups": 0}
        self.write_state({"services": ["qdrant", "gateway", "pentestcode", "pentestcode-1", "pentestcode-2"],
                          "containers": cs})
        self._stub("docker", f"#!{sys.executable}\n{DOCKER}")
        self._stub("curl", f"#!{sys.executable}\n{CURL}")
        self._stub("sleep", "#!/bin/sh\nexit 0\n")
        self.versions = root / "versions_stub.py"
        self.versions.write_text(f"import json, sys\nopen({str(self.versions_log)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n")
        self.env = {"PATH": f"{self.bin}:{os.environ['PATH']}", "HOME": str(self.home), "LANG": "C.UTF-8",
                    "SECAI_DOCKER_DIR": str(self.docker_dir), "SECAI_RELEASES_DIR": str(self.releases),
                    "SERVING_REPOINT_VERSIONS_PY": str(self.versions),
                    "FAKE_STATE": str(self.state), "FAKE_DOCKER_LOG": str(self.docker_log),
                    "FAKE_CURL_LOG": str(self.curl_log),
                    **{f"FAKE_KEY_{r}": k for r, k in NEW_KEYS.items()}}

    def _stub(self, name: str, body: str) -> None:
        p = self.bin / name
        p.write_text(body)
        p.chmod(0o755)

    def write_state(self, st: dict) -> None:
        self.state.write_text(json.dumps(st))

    def load(self) -> dict:
        return json.loads(self.state.read_text())

    def run(self, *args: str, **extra: str) -> subprocess.CompletedProcess:
        return subprocess.run(["bash", str(SCRIPT), *args], cwd=self.root, env={**self.env, **extra},
                              capture_output=True, text=True, timeout=120)

    def switch(self, *extra_args: str, **extra: str) -> subprocess.CompletedProcess:
        return self.run("switch", "--env-file", str(self.input), *extra_args, **extra)

    def docker_calls(self) -> list[list[str]]:
        return [json.loads(x) for x in self.docker_log.read_text().splitlines()]

    def ups(self) -> list[list[str]]:
        return [a for a in self.docker_calls() if a[:1] == ["compose"] and "up" in a]

    def gw_ups(self) -> int:
        return self.load()["containers"]["secai-docker-gateway"]["ups"]

    def env_kv(self) -> dict[str, str]:
        return dict(x.split("=", 1) for x in self.envf.read_text().splitlines() if "=" in x and not x.startswith("#"))

    def records(self) -> list[Path]:
        return sorted(p for p in self.releases.iterdir() if p.is_dir() and p.name.startswith("serving-repoint-"))

    def assert_no_leak(self, *outputs: str) -> None:
        texts = list(outputs) + [self.docker_log.read_text(), self.curl_log.read_text(), self.versions_log.read_text()]
        for rec in self.records():
            for f in rec.iterdir():
                if not f.name.startswith("env."):  # chỉ bản sao lưu .env (600) được chứa key
                    texts.append(f.read_text())
        for s in SECRETS:
            for t in texts:
                assert s not in t


@pytest.fixture
def sb(tmp_path: Path) -> SB:
    return SB(tmp_path)


# ------------------------------------------------------------------ dry-run / validation
def test_dry_run_masks_values_and_changes_nothing(sb: SB) -> None:
    env0 = sb.envf.read_bytes()
    res = sb.switch("--dry-run")
    assert res.returncode == 0, res.stderr
    out = res.stdout + res.stderr
    for name in ("QWEN_BASE_URL", "QWEN_API_KEY", "QWEN_MODEL", "EMBEDDING_API_URL", "RERANKER_MODEL"):
        assert f"{name}=***" in out
    assert "10.9.9.9" not in out and "10.0.0.5" not in out  # URL cũng bị che trong diff
    assert "dry-run" in res.stdout
    sb.assert_no_leak(out)
    assert sb.envf.read_bytes() == env0 and not sb.ups() and not sb.pointer.exists() and not sb.records()
    # probe từ host đã chạy, key chỉ qua stdin (-K -)
    curls = [json.loads(x) for x in sb.curl_log.read_text().splitlines()]
    assert sum("-K" in a for a in curls) == 3


def test_requires_yes(sb: SB) -> None:
    res = sb.switch()
    assert res.returncode != 0 and "--yes" in res.stderr
    assert not sb.ups()


def test_allow_list_refuses_unknown_names(sb: SB) -> None:
    sb.input.write_text(NEW_INPUT + "IAS_SERVER_PASSWORD=hijack\nADMIN_API_KEY=zzz-secret-zzz\n")
    env0 = sb.envf.read_bytes()
    res = sb.switch("--yes")
    assert res.returncode != 0 and "allow-list" in res.stderr
    assert "ADMIN_API_KEY" in res.stderr and "zzz-secret-zzz" not in res.stderr + res.stdout
    assert sb.envf.read_bytes() == env0 and not sb.ups()


def test_optional_translate_vars_only_applied_when_present_in_env(sb: SB) -> None:
    sb.envf.write_text(OLD_ENV + "TRANSLATE_V2_OCR_MODEL=old-ocr\n")
    sb.input.write_text(NEW_INPUT + "TRANSLATE_V2_OCR_MODEL=new-ocr\nMULTILANG_SPECIALIST_MODEL=new-mt\n")
    res = sb.switch("--yes")
    assert res.returncode == 0, res.stderr
    kv = sb.env_kv()
    assert kv["TRANSLATE_V2_OCR_MODEL"] == "new-ocr"
    assert "MULTILANG_SPECIALIST_MODEL" not in kv and "MULTILANG_SPECIALIST_MODEL" in res.stderr


@pytest.mark.parametrize("bad,needle", [
    ("LLM_BASE_URL=http://10.9.9.9:8000/v1", "LLM_BASE_URL=http://127.0.0.1:8000/v1"),
    ("LLM_BASE_URL=http://10.9.9.9:8000/v1", "LLM_BASE_URL=http://10.9.9.9:8000"),
    ("EMBEDDING_API_URL=http://10.9.9.9:8001", "EMBEDDING_API_URL=http://10.9.9.9:8001/v1"),
    ("RERANKER_MODEL=new-rer", "RERANKER_MODEL="),
    ("LLM_MODEL=new-llm", "LLM_MODEL=new-llm\nQWEN_MODEL=other"),
    ("LLM_MODEL=new-llm", "LLM_MODEL=new llm"),
])
def test_invalid_input_refused_before_any_change(sb: SB, bad: str, needle: str) -> None:
    sb.input.write_text(NEW_INPUT.replace(bad, needle))
    env0 = sb.envf.read_bytes()
    res = sb.switch("--yes")
    assert res.returncode != 0
    assert sb.envf.read_bytes() == env0 and not sb.ups() and not sb.pointer.exists()
    sb.assert_no_leak(res.stdout + res.stderr)


@pytest.mark.parametrize("env", [{"FAKE_SERVED": "new-llm,new-emb"}, {"FAKE_DOWN": "llm"}, {"FAKE_KEY_embedding": "wrong"}])
def test_probe_failure_refuses(sb: SB, env: dict) -> None:
    env0 = sb.envf.read_bytes()
    res = sb.switch("--yes", **env)
    assert res.returncode != 0 and "không đổi gì" in res.stderr
    assert sb.envf.read_bytes() == env0 and not sb.ups()


def test_refuses_when_compose_project_differs(sb: SB) -> None:
    st = sb.load()
    st["containers"]["secai-docker-gateway"]["project"] = "secai-gw-dev-x"
    sb.write_state(st)
    res = sb.switch("--yes")
    assert res.returncode != 0 and "secai-docker" in res.stderr and not sb.ups()


def test_refuses_while_lock_held(sb: SB) -> None:
    env0 = sb.envf.read_bytes()
    with open(sb.releases / "gateway-deploy.lock", "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        res = sb.switch("--yes")
    assert res.returncode != 0 and "lock" in res.stderr
    assert sb.envf.read_bytes() == env0 and not sb.ups() and not sb.pointer.exists()


@pytest.mark.parametrize("ledger", ["2", "error"])
def test_refuses_when_exploit_active(sb: SB, ledger: str) -> None:
    res = sb.switch("--yes", FAKE_LEDGER=ledger)
    assert res.returncode != 0 and "exploit" in res.stderr and not sb.ups()
    assert sb.switch("--yes", "--force", FAKE_LEDGER=ledger).returncode == 0


# ------------------------------------------------------------------ switch
def test_switch_patches_backs_up_recreates_and_records(sb: SB) -> None:
    env0 = sb.envf.read_bytes()
    ino = sb.envf.stat().st_ino
    res = sb.switch("--yes")
    assert res.returncode == 0, res.stderr
    kv = sb.env_kv()
    # LLM_* của input → QWEN_* của prod (không thêm dòng LLM_* mới)
    assert kv["QWEN_BASE_URL"] == "http://10.9.9.9:8000/v1" and kv["QWEN_MODEL"] == "new-llm"
    assert kv["QWEN_API_KEY"] == NEW_KEYS["llm"] and not any(k.startswith("LLM_") and k != "LLM_PROVIDER" for k in kv)
    assert kv["EMBEDDING_MODEL"] == "new-emb" and kv["RERANKER_API_KEY"] == NEW_KEYS["reranker"]
    assert kv["QWEN_CONTEXT_WINDOW"] == "131072" and kv["OTHER_SETTING"] == "keep-me"
    assert kv["IAS_SERVER_PASSWORD"] == "OLDPW-not-touched" and kv["LLM_PROVIDER"] == ""
    assert len(sb.envf.read_text().splitlines()) == len(OLD_ENV.splitlines())  # sửa tại chỗ, không thêm dòng
    assert (sb.envf.stat().st_mode & 0o777) == 0o600 and sb.envf.stat().st_ino == ino
    # sao lưu 600 trong thư mục 700, con trỏ trỏ đúng nó
    (rec,) = sb.records()
    bak = rec / "env.bak"
    assert bak.read_bytes() == env0 and (bak.stat().st_mode & 0o777) == 0o600 and (rec.stat().st_mode & 0o777) == 0o700
    assert sb.pointer.read_text().strip() == str(bak) and (sb.pointer.stat().st_mode & 0o777) == 0o600
    # recreate gateway + pool đang chạy (pentestcode-2 đã stop: không bật lại), không đụng qdrant
    assert sb.ups() == [["compose", "-f", str(sb.compose), "up", "-d", "--no-deps", "--no-build",
                         "gateway", "pentestcode", "pentestcode-1"]]
    cs = sb.load()["containers"]
    assert cs["secai-docker-pentestcode-1"]["env"]["QWEN_BASE_URL"] == "http://10.9.9.9:8000/v1"
    assert cs["secai-docker-pentestcode-2"]["status"] == "exited" and cs["secai-docker-qdrant"]["ups"] == 0
    # bản ghi
    before, after = json.loads((rec / "health-before.json").read_text()), json.loads((rec / "health-after.json").read_text())
    assert before["serving"]["embedding"]["model"] == "old-emb" and after["serving"]["embedding"]["model"] == "new-emb"
    md = (rec / "RECORD.md").read_text()
    assert "QWEN_BASE_URL=***" in md and "new-llm" in md and "deadbeef" in md
    v = [json.loads(x) for x in sb.versions_log.read_text().splitlines()]
    assert len(v) == 1 and v[0][:5] == ["record", "--service", "gateway", "--action", "release"]
    sb.assert_no_leak(res.stdout + res.stderr)


def test_keys_never_in_argv(sb: SB) -> None:
    assert sb.switch("--yes").returncode == 0
    for a in [json.loads(x) for x in sb.curl_log.read_text().splitlines()] + sb.docker_calls():
        for s in SECRETS:
            assert all(s not in x for x in a)


def test_mode_tightened_to_0600(sb: SB) -> None:
    sb.envf.chmod(0o640)
    assert sb.switch("--yes").returncode == 0
    assert (sb.envf.stat().st_mode & 0o777) == 0o600


def test_qwen_names_in_input_and_existing_llm_lines_kept_in_sync(sb: SB) -> None:
    # .env kiểu stack có dòng LLM_MODEL= rỗng (che QWEN_MODEL): phải được điền cùng giá trị, không để rỗng
    sb.envf.write_text(OLD_ENV + "LLM_MODEL=\nLLM_BASE_URL=http://10.0.0.5:8000/v1\n")
    sb.input.write_text(NEW_INPUT.replace("LLM_", "QWEN_"))
    res = sb.switch("--yes")
    assert res.returncode == 0, res.stderr
    kv = sb.env_kv()
    assert kv["LLM_MODEL"] == kv["QWEN_MODEL"] == "new-llm"
    assert kv["LLM_BASE_URL"] == kv["QWEN_BASE_URL"] == "http://10.9.9.9:8000/v1"
    assert "LLM_API_KEY" not in kv


def test_refuses_empty_llm_line_hiding_qwen(sb: SB) -> None:
    sb.envf.write_text(OLD_ENV + "LLM_CONTEXT_WINDOW=\n")  # input không có CONTEXT_WINDOW → dòng rỗng vẫn che
    env0 = sb.envf.read_bytes()
    res = sb.switch("--yes")
    assert res.returncode != 0 and "LLM_CONTEXT_WINDOW" in res.stderr
    assert sb.envf.read_bytes() == env0 and not sb.ups()


def test_refuses_duplicate_key_in_env(sb: SB) -> None:
    sb.envf.write_text(OLD_ENV + "EMBEDDING_MODEL=dup\n")
    res = sb.switch("--yes")
    assert res.returncode != 0 and "EMBEDDING_MODEL" in res.stderr and not sb.ups()


def test_vm_pool_recreated_with_its_image_and_env_file(sb: SB) -> None:
    vm_compose = sb.docker_dir / "ev2-vm" / "compose.yml"
    vm_compose.parent.mkdir()
    vm_compose.write_text("services: {}\n")
    st = sb.load()
    for x in ("a", "b"):
        st["containers"][f"secai-ev2-vm-{x}"] = {"service": f"vm-{x}", "project": "secai-ev2-vm", "config_files": str(vm_compose),
                                                 "image": "secai-pentestcode-vm:abc-20261130", "status": "running", "env": {}, "ups": 0}
    sb.write_state(st)
    res = sb.switch("--yes")
    assert res.returncode == 0, res.stderr
    assert ["compose", "-p", "secai-ev2-vm", "--env-file", str(sb.envf), "-f", str(vm_compose), "up", "-d", "--no-build"] in sb.ups()
    vm = sb.load()["containers"]["secai-ev2-vm-a"]
    assert vm["ups"] == 1 and vm["image"] == "secai-pentestcode-vm:abc-20261130"
    assert vm["env"]["QWEN_MODEL"] == "new-llm"


# ------------------------------------------------------------------ tự hoàn tác
@pytest.mark.parametrize("env", [{"FAKE_HEALTH_BAD_UPS": "1"}, {"FAKE_DEAD_HOSTS": "10.9.9.9"},
                                 {"FAKE_UNHEALTHY": "secai-docker-pentestcode-1"}])
def test_auto_rollback_when_verification_fails(sb: SB, env: dict) -> None:
    env0 = sb.envf.read_bytes()
    res = sb.switch("--yes", **env)
    assert res.returncode != 0 and "hoàn tác" in res.stderr
    assert sb.envf.read_bytes() == env0 and (sb.envf.stat().st_mode & 0o777) == 0o600
    assert sb.gw_ups() == 2  # recreate với .env mới, rồi recreate lại với .env cũ
    assert sb.load()["containers"]["secai-docker-gateway"]["env"]["QWEN_MODEL"] == "old-llm"
    assert not sb.pointer.exists()  # con trỏ về như trước switch (không có)
    assert not [x for x in sb.versions_log.read_text().splitlines()]
    sb.assert_no_leak(res.stdout + res.stderr)


def test_auto_rollback_restores_previous_pointer(sb: SB) -> None:
    assert sb.switch("--yes").returncode == 0
    first = sb.pointer.read_text()
    sb.input.write_text(NEW_INPUT.replace("new-emb", "newer-emb"))
    res = sb.switch("--yes", FAKE_SERVED="new-llm,newer-emb,new-rer", FAKE_HEALTH_BAD_UPS="2")
    assert res.returncode != 0 and "hoàn tác" in res.stderr
    assert sb.pointer.read_text() == first and sb.env_kv()["EMBEDDING_MODEL"] == "new-emb"


def test_auto_rollback_on_signal(sb: SB) -> None:
    env0 = sb.envf.read_bytes()
    mark = sb.root / "sent"
    sb._stub("sleep", f'#!/bin/sh\n[ -e "{mark}" ] || {{ : > "{mark}"; kill -TERM $PPID; }}\nexit 0\n')
    res = sb.switch("--yes", FAKE_HEALTH_BAD_UPS="1")
    assert res.returncode != 0 and "hoàn tác" in res.stderr
    assert sb.envf.read_bytes() == env0 and sb.gw_ups() == 2


# ------------------------------------------------------------------ rollback
def test_rollback_from_another_shell_uses_persisted_path(sb: SB) -> None:
    env0 = sb.envf.read_bytes()
    assert sb.switch("--yes").returncode == 0
    switched = sb.envf.read_bytes()
    # phiên khác: tiến trình mới, không biến shell nào từ lần switch; chỉ có con trỏ trên đĩa
    dry = sb.run("rollback", "--dry-run")
    assert dry.returncode == 0 and "QWEN_BASE_URL=***" in dry.stderr and sb.envf.read_bytes() == switched
    res = sb.run("rollback", "--yes", FAKE_DEAD_HOSTS="10.0.0.5")  # serving cũ đã tắt: rollback vẫn xong
    assert res.returncode == 0, res.stderr
    assert sb.envf.read_bytes() == env0 and (sb.envf.stat().st_mode & 0o777) == 0o600
    assert sb.load()["containers"]["secai-docker-pentestcode"]["env"]["QWEN_MODEL"] == "old-llm"
    assert not sb.pointer.exists()
    rb = [r for r in sb.records() if r.name.endswith("-rollback")]
    assert len(rb) == 1 and (rb[0] / "env.before-rollback").read_bytes() == switched and (rb[0] / "pointer.used").exists()
    assert json.loads(sb.versions_log.read_text().splitlines()[-1])[4] == "rollback"
    sb.assert_no_leak(res.stdout + res.stderr + dry.stdout + dry.stderr)
    again = sb.run("rollback", "--yes")
    assert again.returncode != 0 and "serving-repoint.bak" in again.stderr


def test_rollback_only_reverts_serving_names(sb: SB) -> None:
    sb.envf.write_text(OLD_ENV + "LLM_MODEL=old-llm\n")
    assert sb.switch("--yes").returncode == 0
    # thay đổi khác sau switch (vd. ev2-vm-switch đặt IAS_SERVER_POOL) phải được giữ sau rollback
    sb.envf.write_text(sb.envf.read_text().replace("OTHER_SETTING=keep-me", "OTHER_SETTING=changed-later")
                       + "IAS_SERVER_POOL=http://vm-a:5101\nQWEN_CONTEXT_WINDOW_X=1\n")
    sb.envf.chmod(0o600)
    dry = sb.run("rollback", "--dry-run")
    assert dry.returncode == 0 and "IAS_SERVER_POOL" in dry.stderr and "GIỮ NGUYÊN" in dry.stderr
    res = sb.run("rollback", "--yes")
    assert res.returncode == 0, res.stderr
    kv = sb.env_kv()
    assert kv["OTHER_SETTING"] == "changed-later" and kv["IAS_SERVER_POOL"] == "http://vm-a:5101"
    assert kv["QWEN_MODEL"] == kv["LLM_MODEL"] == "old-llm" and kv["QWEN_API_KEY"] == "OLDKEY-llm-0000"
    assert kv["EMBEDDING_API_URL"] == "http://10.0.0.5:8001"


def test_rollback_removes_serving_lines_added_by_switch(sb: SB) -> None:
    sb.envf.write_text(OLD_ENV.replace("QWEN_CONTEXT_WINDOW=131072\n", ""))
    env0 = sb.envf.read_bytes()
    sb.input.write_text(NEW_INPUT + "LLM_CONTEXT_WINDOW=65536\n")
    assert sb.switch("--yes").returncode == 0
    assert sb.env_kv()["QWEN_CONTEXT_WINDOW"] == "65536"
    assert sb.run("rollback", "--yes").returncode == 0
    assert sb.envf.read_bytes() == env0


def test_rollback_refuses_pointer_outside_releases(sb: SB) -> None:
    sb.pointer.write_text(str(sb.root / "evil.env") + "\n")
    (sb.root / "evil.env").write_text("X=1\n")
    res = sb.run("rollback", "--yes")
    assert res.returncode != 0 and "từ chối" in res.stderr and not sb.ups()


def test_rollback_refuses_while_lock_held(sb: SB) -> None:
    assert sb.switch("--yes").returncode == 0
    switched = sb.envf.read_bytes()
    with open(sb.releases / "gateway-deploy.lock", "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        res = sb.run("rollback", "--yes")
    assert res.returncode != 0 and "lock" in res.stderr and sb.envf.read_bytes() == switched


def test_rollback_reverts_when_gateway_never_answers(sb: SB) -> None:
    assert sb.switch("--yes").returncode == 0  # gateway recreate lần 1
    switched = sb.envf.read_bytes()
    res = sb.run("rollback", "--yes", FAKE_HEALTH_DOWN_UPS="2", SERVING_REPOINT_HEALTH_TIMEOUT="9")
    assert res.returncode != 0 and "hoàn tác" in res.stderr
    assert sb.envf.read_bytes() == switched and sb.gw_ups() == 3 and sb.pointer.exists()


# ------------------------------------------------------------------ status / helper
def test_status_shows_names_not_secrets(sb: SB) -> None:
    assert sb.switch("--yes").returncode == 0
    res = sb.run("status")
    assert res.returncode == 0, res.stderr
    assert "QWEN_API_KEY=<đã đặt>" in res.stdout and "EMBEDDING_MODEL=new-emb" in res.stdout
    assert "lock: rảnh" in res.stdout and "embedding: ok=True model=new-emb" in res.stdout
    assert str(sb.pointer.read_text().strip()) in res.stdout
    sb.assert_no_leak(res.stdout + res.stderr)


def test_helper_redact_and_curl_config(sb: SB, tmp_path: Path) -> None:
    out = subprocess.run([sys.executable, "-I", str(HELPER), "redact", str(sb.envf), str(sb.input)],
                         input=f'{{"x": "{NEW_KEYS["llm"]} OLDKEY-emb-0000 http://u:p@h:1/v1"}}', capture_output=True, text=True)
    assert out.returncode == 0 and NEW_KEYS["llm"] not in out.stdout and "OLDKEY" not in out.stdout and "u:p@" not in out.stdout
    cfg = subprocess.run([sys.executable, "-I", str(HELPER), "curl-config", str(sb.input), "reranker"],
                         capture_output=True, text=True).stdout
    assert 'url = "http://10.9.9.9:8002/v1/rerank"' in cfg and f"Bearer {NEW_KEYS['reranker']}" in cfg
    assert '\\"model\\": \\"new-rer\\"' in cfg


def test_script_syntax() -> None:
    assert subprocess.run(["bash", "-n", str(SCRIPT)]).returncode == 0
    assert os.access(SCRIPT, os.X_OK)
