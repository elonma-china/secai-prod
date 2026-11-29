"""Sửa .env và docker-compose.yml prod theo dòng cho chuyển exploit-v2 sang 2 VM (có đảo ngược).

  ev2_vm_patch.py ensure-password <env>   # thêm IAS_SERVER_PASSWORD nếu chưa có (compose VM bắt buộc)
  ev2_vm_patch.py env-apply <env>         # + IAS_SERVER_POOL=<pool.sh 12>, AGENT_POC_SOURCES_PATH (cần mật khẩu sẵn)
  ev2_vm_patch.py env-revert <env>        # IAS_SERVER_POOL= rỗng, gỡ AGENT_POC_SOURCES_PATH (giữ mật khẩu)
  ev2_vm_patch.py compose-apply <compose> # chèn mount + group_add vào gateway, 2 volume external
  ev2_vm_patch.py compose-revert <compose># gỡ đúng các dòng có hậu tố "# ev2-vm"

Ghi tại chỗ (giữ inode và mode: gateway đọc compose qua bind mount ro). Không in giá trị nào ra.
"""
from __future__ import annotations

import re
import secrets
import subprocess
import sys
from pathlib import Path

POOL_SH = Path(__file__).resolve().parents[1] / "stack" / "lib" / "pool.sh"
SOURCES = "/srv/secai-data/poc-sources"
MARK = "  # ev2-vm"
ANCHOR = "      - pentestcode-pool-8:/ias-pool-home/pentestcode-8"
GW_LINES = ["      - secai-ev2-vm_pool-home-a:/ias-pool-home-a" + MARK,
            "      - secai-ev2-vm_pool-home-b:/ias-pool-home-b" + MARK]
GROUP = '    group_add: ["10100"]' + MARK
VOL_LINES = ["  secai-ev2-vm_pool-home-a: { external: true }" + MARK,
             "  secai-ev2-vm_pool-home-b: { external: true }" + MARK]


def die(msg: str, rc: int = 1) -> None:
    print(f"ev2_vm_patch: {msg}", file=sys.stderr)
    sys.exit(rc)


def write(path: Path, lines: list[str], eol: bool) -> None:
    with open(path, "r+") as fh:  # tại chỗ: giữ inode + mode
        fh.write("\n".join(lines) + ("\n" if eol else ""))
        fh.truncate()


def set_key(lines: list[str], key: str, value: str) -> list[str]:
    hits = [i for i, x in enumerate(lines) if x.startswith(key + "=")]
    if len(hits) > 1:
        die(f"{key} xuất hiện {len(hits)} lần trong .env; sửa tay trước")
    if hits:
        lines[hits[0]] = f"{key}={value}"
    else:
        lines.append(f"{key}={value}")
    return lines


def ensure_password(lines: list[str]) -> list[str]:
    if any(x.startswith("IAS_SERVER_PASSWORD=") and x != "IAS_SERVER_PASSWORD=" for x in lines):
        return lines
    return set_key(lines, "IAS_SERVER_PASSWORD", secrets.token_hex(32))


def env_apply(lines: list[str]) -> list[str]:
    pool = subprocess.run(["bash", str(POOL_SH), "12"], check=True, capture_output=True, text=True).stdout.strip()
    if pool.count("http://vm-") != 24:
        die("pool.sh 12 không trả đúng 24 slot")
    lines = set_key(lines, "IAS_SERVER_POOL", pool)
    lines = set_key(lines, "AGENT_POC_SOURCES_PATH", SOURCES)
    # Mật khẩu chỉ do `up` (ensure-password) tạo: mật khẩu mới ở đây sẽ lệch với VM đang chạy → 24 slot trả 401.
    if not any(x.startswith("IAS_SERVER_PASSWORD=") and x != "IAS_SERVER_PASSWORD=" for x in lines):
        die("thiếu IAS_SERVER_PASSWORD trong .env (chạy ev2-vm-switch.sh up trước); không đổi gì")
    return lines


def env_revert(lines: list[str]) -> list[str]:
    lines = [x for x in lines if not x.startswith("AGENT_POC_SOURCES_PATH=")]
    return set_key(lines, "IAS_SERVER_POOL", "")


def compose_apply(lines: list[str]) -> list[str]:
    if any(x.endswith(MARK) for x in lines):
        return lines  # đã áp: chạy lại không đổi gì
    try:
        gw = lines.index("  gateway:")
    except ValueError:
        die("không thấy service '  gateway:'", 2)
    end = next((i for i in range(gw + 1, len(lines)) if re.match(r"^ {0,2}[^\s#]", lines[i])), len(lines))
    anchors = [i for i in range(gw + 1, end) if lines[i].rstrip() == ANCHOR]
    vols = [i for i, x in enumerate(lines) if x.rstrip() == "volumes:"]
    if len(anchors) != 1 or len(vols) != 1 or vols[0] < end:
        die(f"mốc không khớp (anchor trong gateway: {len(anchors)}, volumes top-level: {len(vols)})", 2)
    a, v = anchors[0], vols[0]
    return lines[:gw + 1] + [GROUP] + lines[gw + 1:a + 1] + GW_LINES + lines[a + 1:v + 1] + VOL_LINES + lines[v + 1:]


def compose_revert(lines: list[str]) -> list[str]:
    return [x for x in lines if not x.endswith(MARK)]


OPS = {"ensure-password": ensure_password, "env-apply": env_apply, "env-revert": env_revert,
       "compose-apply": compose_apply, "compose-revert": compose_revert}


def main(argv: list[str]) -> None:
    if len(argv) != 2 or argv[0] not in OPS:
        die("usage: ev2_vm_patch.py {" + "|".join(OPS) + "} <file>", 2)
    path = Path(argv[1])
    text = path.read_text()
    lines = text.splitlines()
    new = OPS[argv[0]](list(lines))
    if new != lines:
        write(path, new, text.endswith("\n") or not text)
    print(f"{argv[0]}: {path} ({'đã đổi' if new != lines else 'không đổi'})")


if __name__ == "__main__":
    main(sys.argv[1:])
