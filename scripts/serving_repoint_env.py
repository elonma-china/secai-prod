"""Helper cho scripts/serving-repoint.sh: đọc file serving mới, sửa .env prod theo allow-list, probe, kiểm /health.

  serving_repoint_env.py plan <env> <input>            # kiểm hợp lệ + in diff TÊN biến (giá trị che)
  serving_repoint_env.py apply <env> <input>           # sửa tại chỗ (giữ inode), mode 0600
  serving_repoint_env.py diff <env> <backup>           # tên biến khác nhau giữa 2 file (bản ghi)
  serving_repoint_env.py restore-keys [--plan] <env> <backup>  # rollback: chỉ biến serving lấy từ bản sao lưu
  serving_repoint_env.py curl-config <input> <role>    # cấu hình curl (-K -) cho probe llm|embedding|reranker
  serving_repoint_env.py check <input> <role>          # stdin: body probe; thoát 0 nếu đúng model
  serving_repoint_env.py verify-health <input> [sha]   # stdin: JSON /health sau recreate
  serving_repoint_env.py summary <file>                # model + host:port (không key) cho bản ghi
  serving_repoint_env.py status <env>                  # tên biến serving trong .env; key chỉ "đã đặt/rỗng"
  serving_repoint_env.py redact <envfile>...           # stdin → stdout, thay mọi giá trị bí mật bằng ***

LLM nhận cả QWEN_* (prod) lẫn LLM_* (tên chuẩn). Khi ghi: luôn ghi QWEN_X (compose prod nội suy ${QWEN_*} cho
pentestcode*/VM), và ghi cùng giá trị vào LLM_X nếu .env đã có dòng LLM_X — gateway chọn dòng có mặt đầu tiên
(LLM_X thắng, kể cả khi rỗng), nên không bao giờ để dòng LLM_X= rỗng che QWEN_X.
Không bao giờ in giá trị *_API_KEY; key chỉ đi tới curl qua stdin (-K -), không qua argv.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

LLM_PARTS = ("BASE_URL", "API_KEY", "MODEL", "CONTEXT_WINDOW")
LLM_REQUIRED = ("BASE_URL", "API_KEY", "MODEL")
SERVING_REQUIRED = ("EMBEDDING_API_URL", "EMBEDDING_MODEL", "EMBEDDING_API_KEY",
                    "RERANKER_API_URL", "RERANKER_MODEL", "RERANKER_API_KEY")
# Tuỳ chọn: chỉ áp khi .env prod đã có dòng đó (dịch/OCR prod chạy profile riêng, xem docs/operations/serving-repoint.md).
OPTIONAL = tuple(f"{p}_{s}" for p in ("TRANSLATE_V2_OCR", "TRANSLATE_V2_SPECIALIST", "MULTILANG_SPECIALIST")
                 for s in ("BASE_URL", "API_KEY", "MODEL"))
ALLOWED_INPUT = {f"{p}_{x}" for p in ("QWEN", "LLM") for x in LLM_PARTS} | set(SERVING_REQUIRED) | set(OPTIONAL)
BAD_CHARS = re.compile(r"[\s'\"`\\$#]")
LOOPBACK = {"localhost", "127.0.0.1", "::1", "0.0.0.0"}
MARKS = {"đổi": "~", "thêm": "+", "xoá": "-"}
SECRET_NAME = re.compile(r"(_API_KEY|_KEY|_PASSWORD|_TOKEN|_SECRET)$")


class Bad(Exception):
    pass


def die(msg: str, rc: int = 2) -> None:
    print(f"serving_repoint_env: {msg}", file=sys.stderr)
    sys.exit(rc)


def is_secret(name: str) -> bool:
    return bool(SECRET_NAME.search(name))


def parse(path: Path) -> list[tuple[str, str]]:
    """[(KEY, VALUE)] theo thứ tự; bỏ comment/dòng trống; `export ` và cặp nháy bao ngoài được bỏ."""
    out = []
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        k, eq, v = line.partition("=")
        if not eq or not re.fullmatch(r"[A-Z][A-Z0-9_]*", k.strip()):
            raise Bad(f"{path.name}: dòng không phải KEY=VALUE (dòng bắt đầu bằng {line.split('=')[0][:24]!r})")
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
            v = v[1:-1]
        out.append((k.strip(), v))
    return out


def env_lines(path: Path) -> tuple[list[str], bool]:
    text = path.read_text()
    return text.splitlines(), text.endswith("\n") or not text


def env_map(lines: list[str]) -> dict[str, list[int]]:
    hits: dict[str, list[int]] = {}
    for i, x in enumerate(lines):
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)=", x)
        if m:
            hits.setdefault(m.group(1), []).append(i)
    return hits


def value_at(lines: list[str], i: int) -> str:
    return lines[i].split("=", 1)[1]


def host_of(url: str) -> str:
    p = urlsplit(url)
    return f"{p.hostname}:{p.port}" if p.port else (p.hostname or "")


def load_input(path: Path) -> dict[str, str]:
    """Input → dict chuẩn hoá: LLM theo tên QWEN_X; kiểm allow-list, bắt buộc, định dạng. Lỗi chỉ nêu TÊN."""
    pairs = parse(path)
    seen: dict[str, str] = {}
    for k, v in pairs:
        if k in seen:
            raise Bad(f"{k} xuất hiện hơn 1 lần trong {path.name}")
        seen[k] = v
    unknown = sorted(set(seen) - ALLOWED_INPUT)
    if unknown:
        raise Bad(f"biến không nằm trong allow-list: {', '.join(unknown)} (xem docs/operations/serving-repoint.md)")
    out: dict[str, str] = {}
    for part in LLM_PARTS:
        q, l = seen.get(f"QWEN_{part}"), seen.get(f"LLM_{part}")
        if q is not None and l is not None and q != l:
            raise Bad(f"QWEN_{part} và LLM_{part} khác nhau trong {path.name}; chỉ giữ một")
        v = q if q is not None else l
        if v is not None:
            out[f"QWEN_{part}"] = v
    for k in SERVING_REQUIRED + OPTIONAL:
        if k in seen:
            out[k] = seen[k]
    missing = [f"QWEN_{p} (hoặc LLM_{p})" for p in LLM_REQUIRED if not out.get(f"QWEN_{p}")]
    missing += [k for k in SERVING_REQUIRED if not out.get(k)]
    if missing:
        raise Bad("thiếu hoặc rỗng: " + ", ".join(missing))
    for k, v in out.items():
        if BAD_CHARS.search(v):
            raise Bad(f"{k} chứa khoảng trắng/nháy/$/#/\\ (không ghi an toàn vào .env)")
        if k.endswith(("_URL",)) and v:
            p = urlsplit(v)
            if p.scheme not in ("http", "https") or not p.hostname:
                raise Bad(f"{k} không phải URL http(s)://host[:port]")
            if p.username or p.password:
                raise Bad(f"{k} chứa thông tin đăng nhập trong URL; dùng *_API_KEY")
            if p.hostname in LOOPBACK or p.hostname.startswith("127."):
                raise Bad(f"{k} trỏ loopback ({p.hostname}): container không tới được; dùng IP docker0 (vd. 172.17.0.1) "
                          "hoặc IP LAN của host")
    if not out["QWEN_BASE_URL"].rstrip("/").endswith("/v1"):
        raise Bad("QWEN_BASE_URL/LLM_BASE_URL phải kết thúc bằng /v1")
    for k in ("EMBEDDING_API_URL", "RERANKER_API_URL"):
        if out[k].rstrip("/").endswith("/v1"):
            raise Bad(f"{k} không kèm /v1 (gateway tự thêm /v1/embeddings, /v1/rerank)")
    if "QWEN_CONTEXT_WINDOW" in out and not out["QWEN_CONTEXT_WINDOW"].isdigit():
        raise Bad("QWEN_CONTEXT_WINDOW/LLM_CONTEXT_WINDOW phải là số nguyên")
    return out


def compute(lines: list[str], new: dict[str, str]) -> tuple[list[str], list[tuple[str, str]], list[str]]:
    """→ (dòng mới, [(TÊN, đổi|giữ|thêm)], cảnh báo). Không đụng dòng ngoài các tên được phép."""
    idx = env_map(lines)
    lines = list(lines)
    plan: list[tuple[str, str]] = []
    warns: list[str] = []
    targets: list[tuple[str, str, bool]] = []  # (tên, giá trị, thêm nếu thiếu)
    for k, v in new.items():
        if k.startswith("QWEN_"):
            part = k[5:]
            targets.append((k, v, True))
            if f"LLM_{part}" in idx:
                targets.append((f"LLM_{part}", v, False))
        elif k in OPTIONAL:
            if k in idx:
                targets.append((k, v, False))
            else:
                warns.append(f"{k}: .env prod chưa có dòng này, bỏ qua (dịch/OCR prod dùng profile riêng)")
        else:
            targets.append((k, v, True))
    for k, _, _ in targets:
        if len(idx.get(k, [])) > 1:
            raise Bad(f"{k} xuất hiện {len(idx[k])} lần trong .env; sửa tay trước")
    for k, v, add in targets:
        if k in idx:
            i = idx[k][0]
            plan.append((k, "giữ" if value_at(lines, i) == v else "đổi"))
            lines[i] = f"{k}={v}"
        elif add:
            lines.append(f"{k}={v}")
            plan.append((k, "thêm"))
    after = env_map(lines)
    for part in LLM_PARTS:
        li = after.get(f"LLM_{part}")
        if li and value_at(lines, li[0]) == "":
            raise Bad(f"dòng LLM_{part}= rỗng che QWEN_{part} (gateway không đọc QWEN_{part}); xoá dòng hoặc điền giá trị")
        qi = after.get(f"QWEN_{part}")
        if li and qi and value_at(lines, li[0]) != value_at(lines, qi[0]):
            warns.append(f"LLM_{part} khác QWEN_{part}: gateway dùng LLM_{part}, pentestcode*/VM dùng QWEN_{part}")
    return lines, plan, warns


def serving_names() -> list[str]:
    return [f"{p}_{x}" for x in LLM_PARTS for p in ("LLM", "QWEN")] + list(SERVING_REQUIRED) + list(OPTIONAL)


def restore_keys(lines: list[str], backup: list[str]) -> tuple[list[str], list[tuple[str, str]], list[str]]:
    """Chỉ các biến serving về giá trị trong bản sao lưu (thiếu trong bản sao lưu thì xoá dòng); dòng khác giữ
    nguyên, để thay đổi .env làm sau switch (vd. IAS_SERVER_POOL của ev2-vm-switch) không bị đảo theo."""
    names = serving_names()
    cur, bak = env_map(lines), env_map(backup)
    for k in names:
        if len(cur.get(k, [])) > 1 or len(bak.get(k, [])) > 1:
            raise Bad(f"{k} xuất hiện hơn 1 lần trong .env hoặc bản sao lưu; sửa tay trước")
    out = list(lines)
    plan: list[tuple[str, str]] = []
    drop = set()
    for k in names:
        if k in bak:
            v = value_at(backup, bak[k][0])
            if k in cur:
                i = cur[k][0]
                if value_at(out, i) != v:
                    plan.append((k, "đổi"))
                out[i] = f"{k}={v}"
            else:
                out.append(f"{k}={v}")
                plan.append((k, "thêm"))
        elif k in cur:
            drop.add(cur[k][0])
            plan.append((k, "xoá"))
    out = [x for i, x in enumerate(out) if i not in drop]
    a = {k: value_at(lines, v[0]) for k, v in cur.items() if k not in names}
    b = {k: value_at(backup, v[0]) for k, v in bak.items() if k not in names}
    other = sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))
    warns = [f"biến ngoài serving khác bản sao lưu, GIỮ NGUYÊN: {', '.join(other)}"] if other else []
    return out, plan, warns


def write_inplace(path: Path, lines: list[str], eol: bool) -> None:
    with open(path, "r+") as fh:  # tại chỗ: giữ inode (compose đọc qua đường dẫn, bind mount nếu có)
        fh.write("\n".join(lines) + ("\n" if eol else ""))
        fh.truncate()
    if (path.stat().st_mode & 0o777) != 0o600:
        os.chmod(path, 0o600)
        print(f"serving_repoint_env: {path.name}: mode đặt lại 0600", file=sys.stderr)


def print_plan(plan: list[tuple[str, str]], warns: list[str]) -> None:
    for k, what in plan:
        print(f"  {MARKS.get(what, '=')} {k}=*** ({what})")
    for w in warns:
        print(f"  ! {w}")


def curl_quote(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def curl_config(new: dict[str, str], role: str) -> str:
    if role == "llm":
        url, key, body = new["QWEN_BASE_URL"].rstrip("/") + "/models", new["QWEN_API_KEY"], None
    elif role == "embedding":
        url, key = new["EMBEDDING_API_URL"].rstrip("/") + "/v1/embeddings", new["EMBEDDING_API_KEY"]
        body = {"model": new["EMBEDDING_MODEL"], "input": ["healthcheck"]}
    elif role == "reranker":
        url, key = new["RERANKER_API_URL"].rstrip("/") + "/v1/rerank", new["RERANKER_API_KEY"]
        body = {"model": new["RERANKER_MODEL"], "query": "healthcheck", "documents": ["healthcheck"], "top_n": 1}
    else:
        raise Bad(f"role lạ: {role}")
    out = [f"url = {curl_quote(url)}", f"header = {curl_quote('Authorization: Bearer ' + key)}"]
    if body is not None:
        out += ['request = "POST"', 'header = "Content-Type: application/json"', f"data = {curl_quote(json.dumps(body))}"]
    return "\n".join(out) + "\n"


def check_probe(new: dict[str, str], role: str, body: str) -> str:
    try:
        d = json.loads(body)
    except ValueError:
        raise Bad(f"{role}: phản hồi không phải JSON")
    if role == "llm":
        ids = [m.get("id") for m in d.get("data") or [] if isinstance(m, dict)]
        if new["QWEN_MODEL"] not in ids:
            raise Bad(f"llm: /v1/models không có model '{new['QWEN_MODEL']}' (serving có: {', '.join(map(str, ids)) or 'rỗng'})")
        return f"llm: /v1/models có '{new['QWEN_MODEL']}'"
    want = new["EMBEDDING_MODEL" if role == "embedding" else "RERANKER_MODEL"]
    if d.get("model") not in (None, want):
        raise Bad(f"{role}: serving trả model '{d.get('model')}', yêu cầu '{want}'")
    if role == "embedding":
        rows = d.get("data") or []
        if not rows or not isinstance(rows[0], dict) or not rows[0].get("embedding"):
            raise Bad("embedding: không có vector trong phản hồi")
    else:
        if not (d.get("results") or d.get("data")):
            raise Bad("reranker: không có kết quả rerank trong phản hồi")
    return f"{role}: 1 mục OK với model '{want}'"


def verify_health(new: dict[str, str], body: str, sha: str) -> str:
    try:
        h = json.loads(body)
    except ValueError:
        raise Bad("/health không phải JSON")
    errs = []
    if sha and h.get("git_sha") != sha:
        errs.append(f"git_sha={h.get('git_sha')} (cần {sha})")
    for k in ("llm", "qwen"):
        if h.get(k) is not True:
            errs.append(f"{k}={h.get(k)}")
    serving = h.get("serving") or {}
    for role, mk, uk in (("embedding", "EMBEDDING_MODEL", "EMBEDDING_API_URL"),
                         ("reranker", "RERANKER_MODEL", "RERANKER_API_URL")):
        row = serving.get(role) or {}
        if row.get("ok") is not True:
            errs.append(f"serving.{role}.ok={row.get('ok')}")
        if row.get("model") != new[mk]:
            errs.append(f"serving.{role}.model={row.get('model')} (cần {new[mk]})")
        if row.get("endpoint") not in (None, host_of(new[uk])):
            errs.append(f"serving.{role}.endpoint={row.get('endpoint')} (cần {host_of(new[uk])})")
    if errs:
        raise Bad("; ".join(errs))
    return f"/health OK: git_sha={h.get('git_sha')} llm/qwen=true embedding/reranker ok, đúng model"


def summary(path: Path) -> str:
    vals = {k: v for k, v in parse(path)}
    out = []
    for part in ("BASE_URL", "MODEL"):
        for name in (f"LLM_{part}", f"QWEN_{part}"):
            if vals.get(name):
                v = vals[name]
                out.append(f"llm_{part.lower()}={host_of(v) if part == 'BASE_URL' else v}")
                break
    for k in ("EMBEDDING_API_URL", "EMBEDDING_MODEL", "RERANKER_API_URL", "RERANKER_MODEL") + OPTIONAL:
        if vals.get(k) and not is_secret(k):
            out.append(f"{k.lower()}={host_of(vals[k]) if k.endswith('_URL') else vals[k]}")
    return " ".join(out)


def status(path: Path) -> str:
    lines, _ = env_lines(path)
    idx = env_map(lines)
    names = serving_names()
    out = []
    for k in names:
        for i in idx.get(k, []):
            v = value_at(lines, i)
            shown = ("<đã đặt>" if v else "<rỗng>") if is_secret(k) else (host_of(v) if k.endswith("_URL") and v else v or "<rỗng>")
            out.append(f"  {k}={shown}")
    return "\n".join(out)


def redact(files: list[Path], text: str) -> str:
    secrets = set()
    for f in files:
        try:
            for k, v in parse(f):
                if is_secret(k) and len(v) >= 4:
                    secrets.add(v)
        except (OSError, Bad):
            continue
    for s in sorted(secrets, key=len, reverse=True):
        text = text.replace(s, "***")
    return re.sub(r"(https?://)[^/@\s\"]+@", r"\1***@", text)


def main(argv: list[str]) -> None:
    if not argv:
        die(__doc__.strip().splitlines()[0])
    op, args = argv[0], argv[1:]
    try:
        if op in ("plan", "apply") and len(args) == 2:
            target, new = Path(args[0]), load_input(Path(args[1]))
            lines, eol = env_lines(target)
            out, plan, warns = compute(lines, new)
            if op == "plan":
                print_plan(plan, warns)
            else:
                for w in warns:
                    print(f"serving_repoint_env: cảnh báo: {w}", file=sys.stderr)
                if out != lines:
                    write_inplace(target, out, eol)
                elif (target.stat().st_mode & 0o777) != 0o600:
                    os.chmod(target, 0o600)
                print(f"apply: {target.name} ({sum(1 for _, w in plan if w != 'giữ')} biến đổi)")
        elif op == "restore-keys" and len(args) in (2, 3) and (len(args) == 2 or args[0] == "--plan"):
            target, backup = Path(args[-2]), Path(args[-1])
            lines, eol = env_lines(target)
            out, plan, warns = restore_keys(lines, env_lines(backup)[0])
            if args[0] == "--plan":
                print_plan(plan, warns)
            else:
                for w in warns:
                    print(f"serving_repoint_env: cảnh báo: {w}", file=sys.stderr)
                if out != lines:
                    write_inplace(target, out, eol)
                elif (target.stat().st_mode & 0o777) != 0o600:
                    os.chmod(target, 0o600)
                print(f"restore-keys: {target.name} ({len(plan)} biến đổi)")
        elif op == "diff" and len(args) == 2:
            a = {k: v for k, v in parse(Path(args[0]))}
            b = {k: v for k, v in parse(Path(args[1]))}
            for k in sorted(set(a) | set(b)):
                if a.get(k) != b.get(k):
                    print(f"  ~ {k}=*** ({'thêm' if k not in a else 'xoá' if k not in b else 'đổi'})")
        elif op == "curl-config" and len(args) == 2:
            sys.stdout.write(curl_config(load_input(Path(args[0])), args[1]))
        elif op == "check" and len(args) == 2:
            print(check_probe(load_input(Path(args[0])), args[1], sys.stdin.read()))
        elif op == "verify-health" and len(args) in (1, 2):
            print(verify_health(load_input(Path(args[0])), sys.stdin.read(), args[1] if len(args) == 2 else ""))
        elif op == "summary" and len(args) == 1:
            print(summary(Path(args[0])))
        elif op == "status" and len(args) == 1:
            print(status(Path(args[0])))
        elif op == "redact" and args:
            sys.stdout.write(redact([Path(a) for a in args], sys.stdin.read()))
        else:
            die("usage: serving_repoint_env.py {plan|apply|restore-keys|diff|curl-config|check|verify-health|summary|status|redact} ...")
    except Bad as e:
        die(str(e), 1)
    except OSError as e:
        die(f"{type(e).__name__}: {e.filename or ''}", 2)


if __name__ == "__main__":
    main(sys.argv[1:])
