"""scripts/ev2_vm_patch.py: sửa .env và compose prod theo dòng, có đảo ngược (offline)."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
PATCH = ROOT / "scripts" / "ev2_vm_patch.py"
FIXTURE = ROOT / "tests" / "fixtures" / "secai-docker-compose.sample.yml"
POOL = subprocess.run(["bash", str(ROOT / "stack" / "lib" / "pool.sh"), "12"], check=True,
                      capture_output=True, text=True).stdout.strip()
ENV = ("# prod env giả\nQWEN_BASE_URL=http://10.0.0.1:1\nQWEN_API_KEY=sk-fake\n"
       "IAS_SERVER_URL=http://pentestcode:4096\nIAS_SERVER_POOL=\n# cuối\nREDIS_URL=redis://redis:6379\n")


def run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, "-I", str(PATCH), *args], capture_output=True, text=True)


def kv(text: str) -> dict[str, str]:
    return dict(line.split("=", 1) for line in text.splitlines() if "=" in line and not line.startswith("#"))


def env_file(tmp_path: Path, text: str = ENV) -> Path:
    p = tmp_path / ".env"
    p.write_text(text)
    p.chmod(0o600)
    return p


def compose_file(tmp_path: Path) -> Path:
    p = tmp_path / "docker-compose.yml"
    p.write_text(FIXTURE.read_text())
    p.chmod(0o664)
    return p


def test_env_apply_refuses_without_password(tmp_path: Path) -> None:
    p = env_file(tmp_path)
    res = run("env-apply", str(p))
    assert res.returncode != 0 and "IAS_SERVER_PASSWORD" in res.stderr
    assert p.read_text() == ENV  # không sinh mật khẩu mới (sẽ lệch VM đang chạy)


def test_env_apply_three_keys_keeps_rest(tmp_path: Path) -> None:
    p = env_file(tmp_path)
    assert run("ensure-password", str(p)).returncode == 0
    res = run("env-apply", str(p))
    assert res.returncode == 0, res.stderr
    after = p.read_text()
    d = kv(after)
    assert d["IAS_SERVER_POOL"] == POOL and POOL.count("http://vm-") == 24
    assert d["AGENT_POC_SOURCES_PATH"] == "/srv/secai-data/poc-sources"
    assert len(d["IAS_SERVER_PASSWORD"]) == 64 and int(d["IAS_SERVER_PASSWORD"], 16) >= 0
    # mọi dòng khác giữ nguyên, đúng thứ tự
    keep = [x for x in ENV.splitlines() if not x.startswith("IAS_SERVER_POOL=")]
    assert [x for x in after.splitlines() if x in keep] == keep
    assert after.splitlines().index(f"IAS_SERVER_POOL={POOL}") == ENV.splitlines().index("IAS_SERVER_POOL=")
    assert (p.stat().st_mode & 0o777) == 0o600
    # chạy lại: không đổi gì (mật khẩu giữ nguyên)
    assert run("env-apply", str(p)).returncode == 0
    assert p.read_text() == after


def test_env_apply_keeps_existing_password(tmp_path: Path) -> None:
    p = env_file(tmp_path, ENV + "IAS_SERVER_PASSWORD=keepme0123\n")
    assert run("env-apply", str(p)).returncode == 0
    assert kv(p.read_text())["IAS_SERVER_PASSWORD"] == "keepme0123"
    assert p.read_text().count("IAS_SERVER_PASSWORD=") == 1


def test_env_never_prints_secret(tmp_path: Path) -> None:
    p = env_file(tmp_path)
    outs = [run("ensure-password", str(p)), run("env-apply", str(p)), run("env-revert", str(p))]
    pw = kv(p.read_text())["IAS_SERVER_PASSWORD"]
    for r in outs:
        assert r.returncode == 0, r.stderr
        assert pw not in r.stdout + r.stderr
        assert "sk-fake" not in r.stdout + r.stderr


def test_env_revert(tmp_path: Path) -> None:
    p = env_file(tmp_path)
    run("ensure-password", str(p)), run("env-apply", str(p))
    pw = kv(p.read_text())["IAS_SERVER_PASSWORD"]
    assert run("env-revert", str(p)).returncode == 0
    d = kv(p.read_text())
    assert d["IAS_SERVER_POOL"] == "" and "AGENT_POC_SOURCES_PATH" not in d and d["IAS_SERVER_PASSWORD"] == pw
    assert p.read_text() == ENV + f"IAS_SERVER_PASSWORD={pw}\n"


def test_compose_patch_only_touches_gateway(tmp_path: Path) -> None:
    p = compose_file(tmp_path)
    before = yaml.safe_load(p.read_text())
    res = run("compose-apply", str(p))
    assert res.returncode == 0, res.stderr
    after = yaml.safe_load(p.read_text())
    gw_b, gw_a = before["services"]["gateway"], after["services"]["gateway"]
    assert gw_a["group_add"] == ["10100"]
    assert gw_a["volumes"] == gw_b["volumes"][:3] + [
        "secai-ev2-vm_pool-home-a:/ias-pool-home-a", "secai-ev2-vm_pool-home-b:/ias-pool-home-b"] + gw_b["volumes"][3:]
    for k in ("volumes", "group_add"):
        gw_a.pop(k), gw_b.pop(k, None)
    assert gw_a == gw_b
    after["services"].pop("gateway"), before["services"].pop("gateway")
    assert after["services"] == before["services"]  # mốc của pentestcode-8 không bị chèn
    for v in ("secai-ev2-vm_pool-home-a", "secai-ev2-vm_pool-home-b"):
        assert after["volumes"].pop(v) == {"external": True}
    assert after["volumes"] == before["volumes"]
    after.pop("services"), before.pop("services"), after.pop("volumes"), before.pop("volumes")
    assert after == before
    added = [x for x in p.read_text().splitlines() if x not in FIXTURE.read_text().splitlines()]
    assert len(added) == 5 and all(x.endswith("# ev2-vm") for x in added)


def test_compose_patch_idempotent(tmp_path: Path) -> None:
    p = compose_file(tmp_path)
    run("compose-apply", str(p))
    once = p.read_text()
    res = run("compose-apply", str(p))
    assert res.returncode == 0, res.stderr
    assert p.read_text() == once


def test_compose_patch_bad_anchor_exit2(tmp_path: Path) -> None:
    p = compose_file(tmp_path)
    # mốc chỉ còn ở pentestcode-8, không còn trong gateway
    text = FIXTURE.read_text()
    i = text.index("  gateway:")
    p.write_text(text[:i] + text[i:].replace("      - pentestcode-pool-8:/ias-pool-home/pentestcode-8\n", ""))
    before = p.read_text()
    res = run("compose-apply", str(p))
    assert res.returncode == 2
    assert p.read_text() == before


def test_compose_patch_keeps_mode(tmp_path: Path) -> None:
    p = compose_file(tmp_path)
    ino = p.stat().st_ino
    run("compose-apply", str(p))
    assert (p.stat().st_mode & 0o777) == 0o664 and p.stat().st_ino == ino
    run("compose-revert", str(p))
    assert (p.stat().st_mode & 0o777) == 0o664 and p.stat().st_ino == ino


def test_revert_is_inverse(tmp_path: Path) -> None:
    p = compose_file(tmp_path)
    e = env_file(tmp_path, ENV + "IAS_SERVER_PASSWORD=x1\n")
    env_before = e.read_text()
    run("compose-apply", str(p)), run("env-apply", str(e))
    assert run("compose-revert", str(p)).returncode == 0
    assert run("env-revert", str(e)).returncode == 0
    assert p.read_bytes() == FIXTURE.read_bytes()
    assert e.read_text() == env_before


def test_rollback_inverse_keeps_later_changes(tmp_path: Path) -> None:
    p = compose_file(tmp_path)
    e = env_file(tmp_path, ENV + "IAS_SERVER_PASSWORD=x1\n")
    run("compose-apply", str(p)), run("env-apply", str(e))
    p.write_text(p.read_text().replace("main-00000000-20261120", "main-11111111-20261130"))
    e.write_text(e.read_text().replace("QWEN_BASE_URL=http://10.0.0.1:1", "QWEN_BASE_URL=http://10.0.0.2:2"))
    run("compose-revert", str(p)), run("env-revert", str(e))
    assert p.read_text() == FIXTURE.read_text().replace("main-00000000-20261120", "main-11111111-20261130")
    assert "QWEN_BASE_URL=http://10.0.0.2:2" in e.read_text().splitlines()
    assert kv(e.read_text())["IAS_SERVER_POOL"] == ""
