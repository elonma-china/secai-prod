from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
VM = yaml.safe_load((ROOT / "deploy/ev2-vm/compose.yml").read_text())
STACK_VM = yaml.safe_load((ROOT / "stack/compose.yml").read_text())["x-vm"]
SVCS = VM["services"]
DATA = "/home/ict/AIEngines/secai"


def test_two_vms_names_ports():
    assert VM["name"] == "secai-ev2-vm"
    assert set(SVCS) == {"vm-a", "vm-b"}
    for svc, base in (("vm-a", "5101"), ("vm-b", "5201")):
        s = SVCS[svc]
        assert s["container_name"] == f"secai-ev2-{svc}"
        assert s["environment"]["VM_PORT_BASE"] == base
        assert s["environment"]["VM_SLOTS"] == "12"
        assert "profiles" not in s


def test_vm_security():
    for s in SVCS.values():
        assert s["cap_drop"] == ["ALL"]
        assert s["cap_add"] == STACK_VM["cap_add"]
        assert s["security_opt"] == STACK_VM["security_opt"]
        assert "ports" not in s
        assert not any("docker.sock" in v for v in s["volumes"])
        assert s["mem_limit"] == "${VM_MEM_LIMIT:-48g}"
        assert s["pids_limit"]


def test_vm_networks_external():
    nets = VM["networks"]
    for key, name in (("secai-net", "secai-docker_secai-net"), ("poc-labs-internal", "poc-labs-internal")):
        assert nets[key]["external"] is True
        assert nets[key]["name"] == name
    for s in SVCS.values():
        assert set(s["networks"]) == {"secai-net", "poc-labs-internal"}


def test_vm_mounts():
    ro = [
        f"{DATA}/secai-data/exploitdb:/srv/secai-data/exploitdb:ro",
        f"{DATA}/secai-data/poc:/srv/secai-data/poc:ro",
        f"{DATA}/secai-data/poc-sources:/srv/secai-data/poc-sources:ro",
        f"{DATA}/exploitdb-mcp-server:/srv/secai-data/exploitdb-mcp-server:ro",
    ]
    for svc, home in (("vm-a", "pool-home-a"), ("vm-b", "pool-home-b")):
        vols = SVCS[svc]["volumes"]
        assert "/tmp/ias:/tmp/ias" in vols
        assert f"{home}:/ias-pool-home" in vols
        for m in ro:
            assert m in vols
    assert set(VM["volumes"]) == {"pool-home-a", "pool-home-b"}


def test_vm_env():
    text = (ROOT / "deploy/ev2-vm/compose.yml").read_text()
    assert "LLM_" not in text
    for s in SVCS.values():
        assert s["image"].startswith("${VM_IMAGE:?")
        e = s["environment"]
        assert e["VM_SHARED_TMP"] == "/tmp/ias"
        assert e["VM_SHARED_GID"] == "10100"
        assert e["OPENCODE_SERVER_PASSWORD"].startswith("${IAS_SERVER_PASSWORD:?")
        assert e["ORCA_LOCAL_BASE_URL"].startswith("${QWEN_BASE_URL:?")
        assert e["ORCA_LOCAL_API_KEY"].startswith("${QWEN_API_KEY:?")
        assert e["ORCA_LOCAL_MODEL_ID"].startswith("${QWEN_MODEL:?")
        assert e["ORCA_LOCAL_CONTEXT"] == "${QWEN_CONTEXT_WINDOW:-131072}"


def test_vm_healthcheck_all_slots():
    for s in SVCS.values():
        cmd = s["healthcheck"]["test"][-1]
        assert "VM_SLOTS" in cmd and "VM_PORT_BASE" in cmd
        assert "-u" in cmd and "OPENCODE_SERVER_PASSWORD" in cmd
        assert "/global/health" in cmd
        assert "|| exit 1" in cmd  # one failing slot fails the container
        assert "curl -fsS -m 3 " in cmd  # 1 slot treo không kéo cả lượt quá timeout
        assert s["healthcheck"]["timeout"] == "45s" and s["healthcheck"]["retries"] == 12 and s["healthcheck"]["interval"] == "10s"
