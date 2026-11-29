# Chuyển prod exploit-v2 sang 2 container VM × 12 slot — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Prod exploit-v2 thôi dùng 24 container `secai-docker-pentestcode-N` (mỗi container 1 engine, mount `docker.sock`, mount live `pentestcode/`) và chuyển sang 2 container VM (`secai-ev2-vm-a`, `secai-ev2-vm-b`), mỗi container 12 engine. Image VM bất biến, không có `docker.sock`, có auth. Có rollback trong ≤ 60 s và được chấm theo bộ tiêu chí ở cuối plan.

**Architecture:** Chạy compose project riêng `secai-ev2-vm`, gắn vào 2 network sẵn có của prod (`secai-docker_secai-net`, `poc-labs-internal`), dùng image `stack/images/pentestcode-vm` đã đo ở N=24. Prod chỉ đổi 2 chỗ, đều qua một script có lock, sao lưu và tự rollback:
1. Thêm biến vào `.env` của `secai-docker`: `IAS_SERVER_POOL`, `IAS_SERVER_PASSWORD`, `AGENT_POC_SOURCES_PATH`.
2. Sửa service `gateway` trong compose `secai-docker`: thêm 2 volume HOME slot và `group_add`.

24 container cũ vẫn chạy cho tới khi đạt tiêu chí. Sau đó chúng chỉ bị `stop`, không bị `rm`, và giữ 3 ngày.

**Tech Stack:** bash, docker compose v2, Python 3.12 (pytest, PyYAML), image `oven/bun:1.3.14`.

**Spec / bằng chứng gốc:**
- Kế hoạch đã chốt: memory `exploit-v2-vm-eval-plan-20261123.md` (2026-11-23).
- Đo cũ và VM: `docs/archive/test-results/exploit-v2-vm-20261123.md`.
- Đo N=24 xen kẽ prod và stack: `docs/archive/test-results/stack-package-n24-20261124.md`. Kết quả: stack 72/72 ok, PoC chạy lại 31/72; prod 71/71, PoC chạy lại 1/71.
- Định nghĩa VM: `stack/compose.yml` (`x-vm`, `vm-a`, `vm-b`), `stack/lib/pool.sh`, `stack/images/pentestcode-vm/`.

## Global Constraints

- Quy tắc repo (CLAUDE.md): mọi code nằm trong worktree `/home/ict/AIEngines/secai/wt-ev2-vm-prod`, nhánh `feat/ev2-vm-prod`, tạo bằng `scripts/wt-new.sh ev2-vm-prod`. Test chỉ chạy qua `scripts/dev.sh test`. Push nhánh ngay sau mỗi task. Không code trên `main`.
- Không `docker run/stop/rm/restart` tay vào container prod. Mọi đổi prod đi qua `scripts/ev2-vm-switch.sh`, có lock `~/secai-releases/gateway-deploy.lock` (dùng chung với `release-prod.sh`).
- `.env` prod và `docker-compose.yml` prod (`/home/ict/AIEngines/secai/secai-docker/`, ngoài Git) phải được sao lưu sang `~/secai-releases/ev2-vm-<yyyymmdd>/` (mode 600) trước khi sửa.
- Secret: `IAS_SERVER_PASSWORD` sinh bằng `openssl rand -hex 32` với `umask 077`, ghi thẳng vào `.env` prod. Không in ra stdout, log, argv hay báo cáo. Kiểm bằng `stack/lib/secret_scan.py` trước mỗi commit.
- Image VM build từ `git archive` của SHA trên `origin/main` bằng `stack/images/pentestcode-vm/build.sh <sha>`, tag `secai-pentestcode-vm:<sha8>-<yyyymmdd>`. Không push GHCR.
- Không sửa `release-prod.sh`. Script này phải chạy được với compose đã sửa: đúng 1 dòng `image: <CUR_TAG>`, `up --no-deps --no-build gateway`.
- 24 container cũ không bị `rm`, volume cũ không bị xoá. Bước "retire" chỉ `stop`. Dọn hẳn là việc riêng, làm sau 3 ngày.
- Tải N=24/N=28 chỉ chạy sau khi user cho phép từng đợt, ngoài giờ, và chỉ khi LLM thật kết nối được.
- Commit trailer: `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Tiền điều kiện (chặn, kiểm trước Task 5)

- **LLM prod hiện không kết nối được.** `QWEN_BASE_URL` = `148.113.245.56:45419`, kiểm ngày 2026-11-29 trả `000`, vì instance Vast 62088958 đã huỷ. Không có LLM thì không chạy được tiêu chí nhóm A (N=24) và D1. Task 1–4 (code, test offline) vẫn làm được. Task 5 trở đi cần user dựng serving và đổi URL, hoặc cho phép thuê với ngân sách cụ thể.
- RAM idle của pool cũ đo ngày 2026-11-29: 25 container dùng 15,3 GiB. Host có 125 GiB, còn khoảng 60 GiB khả dụng, 96 CPU.

## Review Focus

1. **Đang có phiên exploit chạy khi recreate gateway.** Phiên đó bị cắt. `switch` và `rollback` phải từ chối khi trong 10 phút gần nhất log gateway còn request `/ai/exploit-v2/stream` chưa có `final`, trừ khi có `--force`. Test: `test_switch_refuses_when_exploit_active`.
2. **Sửa compose prod 97 KB đầy comment.** Không được làm mất comment hay đổi service khác. Sửa bằng chèn dòng tại mốc chính xác, sau đó `docker compose config` phải cho thấy gateway có 2 volume mới, các service khác giống hệt trước. Test: `test_compose_patch_only_touches_gateway` (so `config` trước/sau trên bản sao compose prod đã ẩn danh), `test_compose_patch_idempotent`.
3. **Release gateway sau khi chuyển.** `release-prod.sh run` chỉ đổi dòng `image:`. Mount và `group_add` mới phải còn sau release. Test: `test_release_after_switch_keeps_vm_mounts` (dùng harness của `tests/test_release_prod.py`).
4. **Chat grounding từ kết quả lab** (`src/secai_gateway/poc/lab_handoff.py`) quét `/tmp/ias/ev2_*`, nơi engine ghi. VM phải mount `/tmp/ias:/tmp/ias` giống prod. Stack không mount thư mục này. Test: `test_vm_mounts_tmp_ias` (compose). Đo thật: tiêu chí D2.
5. **`ops-check.py` hiểu sai trạng thái sau retire.** Hiện script đếm `POOL_EXPECTED = 25` và coi container `exited` là hỏng. Khi gateway trỏ `vm-*` thì phải chấm 2 VM, còn 25 container cũ ở trạng thái `exited` là hợp lệ. Test: `test_pool_vm_mode_pass`, `test_pool_vm_mode_old_exited_ok`, `test_pool_vm_mode_vm_unhealthy_fail`.

---

### Task 1: Compose VM cho prod (`deploy/ev2-vm/compose.yml`)

**Files:**
- Create: `deploy/ev2-vm/compose.yml`
- Test: `tests/test_ev2_vm_compose.py`

**Interfaces:**
- Produces: project `secai-ev2-vm`, 2 service `vm-a` (container `secai-ev2-vm-a`, `VM_PORT_BASE=5101`) và `vm-b` (container `secai-ev2-vm-b`, `5201`). Volume `pool-home-a` và `pool-home-b`, khi chạy thành `secai-ev2-vm_pool-home-a` và `secai-ev2-vm_pool-home-b`. Biến bắt buộc: `VM_IMAGE`, `IAS_SERVER_PASSWORD`, `QWEN_BASE_URL`, `QWEN_API_KEY`, `QWEN_MODEL` (đọc từ `--env-file` `.env` prod).

- [ ] **Step 1: Viết test** `tests/test_ev2_vm_compose.py`. Dùng `yaml.safe_load`, không cần docker. Các test:
  - `test_two_vms_names_ports`: đúng 2 service; `container_name` là `secai-ev2-vm-a`/`-b`; `VM_PORT_BASE` là `"5101"`/`"5201"`; `VM_SLOTS` là `"12"`.
  - `test_vm_security`: mỗi VM có `cap_drop == ["ALL"]`, `cap_add` và `security_opt` bằng đúng giá trị trong `x-vm` của `stack/compose.yml` (đọc file stack để so), không có khoá `ports`, không có volume nào chứa `docker.sock`, có `mem_limit` và `pids_limit`.
  - `test_vm_networks_external`: `networks.secai-net` là `{external: true, name: secai-docker_secai-net}` và `poc-labs-internal` là `{external: true, name: poc-labs-internal}`.
  - `test_vm_mounts_tmp_ias`: có `/tmp/ias:/tmp/ias` (rw). Có 4 mount RO `/home/ict/AIEngines/secai/secai-data/{exploitdb,poc,poc-sources}` và `/home/ict/AIEngines/secai/exploitdb-mcp-server` vào `/srv/secai-data/...:ro`. HOME là `pool-home-a:/ias-pool-home` (vm-a) và `pool-home-b:/ias-pool-home` (vm-b).
  - `test_vm_env_auth_and_llm`: `OPENCODE_SERVER_PASSWORD: ${IAS_SERVER_PASSWORD:?...}`, `ORCA_LOCAL_BASE_URL: ${LLM_BASE_URL:-${QWEN_BASE_URL:?...}}` (tương tự cho `API_KEY`, `MODEL_ID`), `image: ${VM_IMAGE:?...}`.
- [ ] **Step 2:** `scripts/dev.sh test tests/test_ev2_vm_compose.py`. Kỳ vọng: FAIL vì chưa có file.
- [ ] **Step 3:** Viết `deploy/ev2-vm/compose.yml`, chép khối `x-vm` của `stack/compose.yml`, đổi data mount sang đường dẫn host, thêm `/tmp/ias`, dùng network external. Comment đầu file ghi nguồn gốc (`stack/compose.yml`) và lý do lệch: đường dẫn host, `/tmp/ias`, network external.
- [ ] **Step 4:** Chạy lại test. Kỳ vọng: PASS. Thêm lệnh `VM_IMAGE=x IAS_SERVER_PASSWORD=x QWEN_BASE_URL=x QWEN_API_KEY=x QWEN_MODEL=x docker compose -f deploy/ev2-vm/compose.yml config -q` (chạy được, không đụng prod). Kỳ vọng: rc 0.
- [ ] **Step 5:** Commit `feat(ev2-vm): compose 2 VM × 12 slot cho prod (project riêng, network external)`, push.

### Task 2: `scripts/ev2-vm-switch.sh` (up / switch / rollback / retire / status) + runbook

**Files:**
- Create: `scripts/ev2-vm-switch.sh`, `scripts/ev2_vm_patch.py` (sửa `.env` và compose prod, có thể test riêng), `docs/operations/ev2-vm.md`
- Test: `tests/test_ev2_vm_switch.py` (sandbox và lệnh giả `docker`/`curl`/`sleep`/`date` theo mẫu `tests/test_release_prod.py`), `tests/test_ev2_vm_patch.py`

**Interfaces:**
- Consumes: `deploy/ev2-vm/compose.yml` (Task 1), `stack/lib/pool.sh 12`, `stack/images/pentestcode-vm/build.sh <sha>`.
- Produces:
  - `scripts/ev2-vm-switch.sh {status|up [sha]|switch --yes [--force]|rollback --yes|retire --yes}`. Biến môi trường: `SECAI_DOCKER_DIR` (mặc định `/home/ict/AIEngines/secai/secai-docker`), `SECAI_RELEASES_DIR` (mặc định `~/secai-releases`).
  - State file `~/secai-releases/ev2-vm-<yyyymmdd>/state.env` gồm `VM_IMAGE=`, `ENV_BAK=`, `COMPOSE_BAK=`, `MODE=vm|old`, `RETIRED=0|1`.
  - `scripts/ev2_vm_patch.py`:
    - `env <env_path> <pool> <agent_path>` đặt hoặc thay đúng 3 khoá: `IAS_SERVER_POOL`, `AGENT_POC_SOURCES_PATH`, và `IAS_SERVER_PASSWORD` (chỉ sinh khi chưa có). Giữ thứ tự và mọi dòng khác.
    - `compose <compose_path>` chèn vào service `gateway`: 2 volume `secai-ev2-vm_pool-home-a:/ias-pool-home-a`, `...-b:/ias-pool-home-b`, `group_add: ["10100"]`, khai báo 2 volume top-level `external: true`. Idempotent. Mốc chèn sai thì thoát 2.

- [ ] **Step 1: Test cho `ev2_vm_patch.py`:**
  - `test_env_patch_sets_three_keys_keeps_rest`: file có 40 dòng và comment, sau patch chỉ đổi đúng 3 khoá.
  - `test_env_patch_keeps_existing_password`: đã có mật khẩu thì không đổi.
  - `test_env_patch_never_prints_secret`: stdout và stderr không chứa giá trị.
  - `test_compose_patch_only_touches_gateway`: dùng `tests/fixtures/secai-docker-compose.sample.yml`, rút gọn từ compose prod và bỏ secret. Phải có gateway với khối volumes `pentestcode-pool-*`, `depends_on`, và 2 service pentestcode. So `yaml.safe_load` trước và sau: chỉ `services.gateway.volumes`, `services.gateway.group_add` và `volumes.secai-ev2-vm_pool-home-*` khác; số dòng comment không đổi.
  - `test_compose_patch_idempotent`.
  - `test_compose_patch_bad_anchor_exit2`.
- [ ] **Step 2: Test cho `ev2-vm-switch.sh`:**
  - `test_up_builds_installs_and_waits_24_slots`: gọi `build.sh` đúng `origin/main` sha, chép compose vào `$SECAI_DOCKER_DIR/ev2-vm/compose.yml` kèm `ev2-vm/SOURCE_SHA`, rồi `docker compose -p secai-ev2-vm --env-file <.env prod> -f <bản chép> up -d`. Mỗi cổng 5101..5112 và 5201..5212 phải trả 200 khi có auth và 401 khi không có (curl qua `docker exec secai-ev2-vm-a`).
  - `test_switch_backs_up_then_patches_and_recreates_gateway`: thứ tự là lock, sao lưu (mode 600), patch env, patch compose, `docker compose -f <prod> up -d --no-deps --no-build gateway`, chờ `/health` có `git_sha` không đổi, rồi kiểm pool trong gateway. Kiểm pool bằng `docker exec secai-docker-gateway python -c` in số slot và host. Phải ra đúng 24 slot, host đều thuộc `vm-a`/`vm-b`.
  - `test_switch_auto_rollback_on_bad_health`: health sai thì `.env` và compose bằng đúng bản sao lưu (so byte), và gateway được recreate lại.
  - `test_switch_refuses_when_exploit_active` (Review Focus 1).
  - `test_rollback_restores_and_starts_old_if_retired`: `RETIRED=1` thì gọi `docker compose -f <prod> start pentestcode pentestcode-1 … pentestcode-24` trước khi recreate gateway.
  - `test_retire_only_stops_never_rm`: chỉ có `compose stop` với 25 tên service; trong log lệnh không có `rm`, `down` hay `rmi`.
  - `test_retire_refuses_unless_mode_vm`.
  - `test_release_after_switch_keeps_vm_mounts` (Review Focus 3): sau `switch`, chạy `release-prod.sh run --yes` của harness `test_release_prod.py`. Compose vẫn chứa 2 volume và `group_add`.
- [ ] **Step 3:** `scripts/dev.sh test tests/test_ev2_vm_patch.py tests/test_ev2_vm_switch.py`. Kỳ vọng: FAIL.
- [ ] **Step 4:** Viết `scripts/ev2_vm_patch.py`, chèn dòng theo mốc. Mốc volumes là dòng `      - pentestcode-pool-8:/ias-pool-home/pentestcode-8` nằm trong khối `gateway:`; mốc top-level là dòng `volumes:` ở cột 0.
- [ ] **Step 5:** Viết `scripts/ev2-vm-switch.sh` theo khuôn `release-prod.sh`: `set -euo pipefail`, `flock -n` trên `gateway-deploy.lock`, hàm `wait_health`, `revert`, ghi `state.env`. `status` chỉ đọc: in mode, image VM, số slot healthy, các container cũ chạy hay dừng.
- [ ] **Step 6:** Chạy lại test. Kỳ vọng: PASS. Chạy `bash -n scripts/ev2-vm-switch.sh`.
- [ ] **Step 7:** Viết `docs/operations/ev2-vm.md`: lệnh từng bước, rollback ≤ 60 s, retire, dọn sau 3 ngày (làm tay, có xác nhận). Cập nhật `docs/operations/container-versions.md` (bảng catalog) và `docs/README.md` nếu có mục lục.
- [ ] **Step 8:** Commit `feat(ev2-vm): script chuyển prod sang VM có lock, sao lưu, tự rollback`, push.

### Task 3: `ops-check.py` và catalog phiên bản hiểu chế độ VM

**Files:**
- Modify: `scripts/ops-check.py` (khoảng dòng 64–65 `POOL_RE`/`POOL_EXPECTED`, khoảng dòng 1410–1428 hàm chấm container)
- Modify: `deploy/services.json` (thêm service `pentestcode-vm`, sửa mục `pentestcode-pool`)
- Test: `tests/test_ops_check.py`, `tests/test_versions.py`

**Interfaces:**
- Produces: hằng `VM_POOL_RE = re.compile(r"^secai-ev2-vm-[ab]$")`. Chế độ VM được xác định khi env `IAS_SERVER_POOL` của container `secai-docker-gateway` chứa `http://vm-a:`. Ở chế độ này phải có đủ 2 VM `running`/`healthy`, còn container cũ khớp `POOL_RE` thì `running` hay `exited` đều được. Ngoài chế độ này, hành vi giữ nguyên như hiện tại.

- [ ] **Step 1:** Viết test trong `tests/test_ops_check.py`:
  - `test_pool_vm_mode_pass`
  - `test_pool_vm_mode_old_exited_ok`
  - `test_pool_vm_mode_vm_unhealthy_fail` (chi tiết chứa `secai-ev2-vm-b`)
  - `test_pool_old_mode_unchanged` (25 container cũ, pool rỗng thì PASS như trước)

  Viết test trong `tests/test_versions.py`: `world()` thêm 2 container VM có label `org.opencontainers.image.revision`; `versions.py status` liệt kê `pentestcode-vm` và không báo cờ.
- [ ] **Step 2:** `scripts/dev.sh test tests/test_ops_check.py tests/test_versions.py`. Kỳ vọng: test mới FAIL.
- [ ] **Step 3:** Sửa `ops-check.py` và `deploy/services.json`. Mục `pentestcode-vm` có `built_from_repo: true`, `upgrade: "scripts/ev2-vm-switch.sh up <sha>"`, `rollback: "scripts/ev2-vm-switch.sh rollback --yes"`.
- [ ] **Step 4:** Chạy lại test. Kỳ vọng: PASS, và các test cũ của hai file vẫn PASS.
- [ ] **Step 5:** Commit `feat(ops): ops-check và catalog phiên bản hiểu pool VM`, push.

### Task 4: Kiểm offline toàn nhánh

- [ ] **Step 1:** `scripts/dev.sh test` (toàn bộ). Kỳ vọng: không có FAIL mới so với `main`. Pytest của `main` 2a62eec9 cũng xanh, nên ở đây phải là 0 failed.
- [ ] **Step 2:** `python3 -I stack/lib/secret_scan.py` trên diff nhánh, `git diff --check origin/main...`. Kỳ vọng: sạch.
- [ ] **Step 3:** Mở PR nháp `feat(ev2-vm): chuyển prod exploit-v2 sang 2 VM × 12`. Body ghi tiêu chí và trạng thái "chưa chuyển prod". Link PR.

### Task 5: Baseline trên prod hiện tại (cần LLM thật và user cho phép đợt tải)

- [ ] **Step 1:** Kiểm tiền điều kiện. Từ trong `secai-docker-gateway`, LLM `/v1/models` phải trả 200. Lab `poclab-nginx-ui-CVE-2026-27944-target` (`192.168.96.21:9000`) và các lab trong `local/loadtest-results/tools/labs.json` phải đang chạy.
- [ ] **Step 2:** Ghi số trước khi chuyển vào `~/secai-releases/ev2-vm-<date>/before/`:
  - `python3 -I scripts/ops-check.py --json`
  - `python3 -I scripts/versions.py status`
  - `/health` của :8131 và :18185
  - `docker stats --no-stream` của 25 container pool
  - `free -b`
- [ ] **Step 3:** Baseline tải: 3 lượt N=24 và 1 lượt N=28 bằng `local/loadtest-results/tools/prod_ramp.py`, cùng lab và cùng cấu hình như `stack-package-n24-20261124.md`. Nghỉ 60 s giữa các lượt. Chấm bằng `analyze_quality.py` và `oracle_rerun.py`. Kết quả thô để ở `local/loadtest-results/<date>-cutover-before-*`, không commit.

### Task 6: Dựng VM, chuyển, đánh giá

- [ ] **Step 1:** `scripts/ev2-vm-switch.sh up $(git rev-parse origin/main)`. Kỳ vọng: in tag `secai-pentestcode-vm:<sha8>-<date>` và đủ 24/24 slot (200 khi có auth, 401 khi không).
- [ ] **Step 2:** Chấm nhóm B (B1–B4) trước khi gateway trỏ sang VM. Có tiêu chí B nào FAIL thì dừng lại, sửa ở Task 1–2, không chuyển.
- [ ] **Step 3:** `scripts/ev2-vm-switch.sh switch --yes`. Kỳ vọng: in `SWITCH OK`, `/health` giữ `git_sha` cũ, pool có 24 slot `vm-a`/`vm-b`.
- [ ] **Step 4:** Diễn tập rollback (E1): `rollback --yes`, đo thời gian, kiểm pool về `pentestcode-1..24`. Sau đó `switch --yes` lại.
- [ ] **Step 5:** Chấm nhóm D (UI-POC-1/2/3 và grounding), rồi chạy tải sau khi chuyển: 3 lượt N=24 và 1 lượt N=28, cùng lab và cùng script với Task 5. Chấm nhóm A và C.
- [ ] **Step 6:** Có tiêu chí bắt buộc nào FAIL thì `rollback --yes`, ghi lại và dừng. Báo user và không retire.
- [ ] **Step 7:** Tất cả PASS thì `retire --yes` (chỉ dừng 25 container cũ), chấm E2–E4.
- [ ] **Step 8:** Viết `docs/archive/test-results/ev2-vm-prod-cutover-<date>.md` với bảng tiêu chí (PASS/FAIL, bằng chứng, số trước/sau), lệnh rollback và ngày được phép dọn container cũ (sau 3 ngày). Commit, push.

### Task 7: PR → merge → dọn

- [ ] **Step 1:** Cập nhật body PR với kết quả và link báo cáo, chuyển PR khỏi trạng thái nháp, merge (`gh pr merge --merge`).
- [ ] **Step 2:** Làm theo CLAUDE.md mục "Sau khi merge PR":
  - `scripts/wt-prune.sh --yes`
  - `git -C <main> merge --ff-only origin/main`
  - `scripts/release-prod.sh plan`

  Nhánh không đổi `src/`, Dockerfile hay deps thì không release (ghi lý do). Có đổi thì `release-prod.sh run --yes` và kiểm lại F1.
- [ ] **Step 3:** Dọn:
  - Worktree `wt-ev2-vm-prod` và nhánh `feat/ev2-vm-prod` (qua `wt-prune.sh`, có `--remote` nếu nhánh remote khớp).
  - Stack dev `secai-gw-dev-ev2-vm-prod`.
  - Image VM build hỏng hoặc thừa, chỉ image không container nào dùng.

  Không dọn container và volume cũ của pool (giữ 3 ngày).
- [ ] **Step 4:** Cập nhật memory `exploit-v2-vm-eval-plan-20261123.md` và `prod-deploy-main-sync-20261119.md`.

---

## Tiêu chí đánh giá thành công

Mọi tiêu chí đều bắt buộc, trừ chỗ ghi "nên có". "Trước" là số đo ở Task 5 trên prod cũ, cùng ngày, cùng LLM. "Sau" là số đo ở Task 6 trên VM.

### A. Chính xác (tải thật)
| ID | Tiêu chí | Ngưỡng |
|---|---|---|
| A1 | Exploit `ok`, 3 lượt N=24 | sau ≥ 71/72 và ≥ trước − 1 |
| A2 | PoC trả về chạy lại ra bằng chứng (`oracle_rerun.py`) | sau ≥ max(27/72, trước) |
| A3 | Phiên không nhận được `final`; `engine_retry` do mất kết nối | 0 và 0 |
| A4 | Watchdog cắt phiên đã có bằng chứng | 0 |
| A5 | N=28: cả 28 phiên có `final`, 4 phiên xếp hàng đều được cấp slot, sau lượt cả 24 slot rảnh (lượt kế tiếp lấy đủ 24 slot không chờ) | đạt |

### B. Cô lập và bảo mật (`docker inspect`, `docker exec`)
| ID | Tiêu chí | Ngưỡng |
|---|---|---|
| B1 | VM không có `docker.sock`, không publish cổng ra host, `CapDrop=[ALL]`, `no-new-privileges` | đạt cả 2 VM |
| B2 | 24 slot: thiếu mật khẩu trả 401, có mật khẩu trả 200 | 24/24 |
| B3 | User slot i không đọc được HOME của slot j (thử ngẫu nhiên 6 cặp, nhận `Permission denied`) | 6/6 |
| B4 | Mật khẩu không xuất hiện trong `docker logs` của gateway và VM, trong output script, trong báo cáo (grep giá trị) | 0 lần |

### C. Tài nguyên
| ID | Tiêu chí | Ngưỡng |
|---|---|---|
| C1 | RAM idle của 2 VM so với 25 container cũ (`docker stats`, đo 5 phút sau khi up, chưa có tải) | ≤ 15,3 GiB (mức đo 2026-11-29) |
| C2 | Trong N=24/N=28: không container nào `OOMKilled`; `MemAvailable` của host thấp nhất | 0; ≥ 20 % |

### D. Giữ nguyên tính năng
| ID | Tiêu chí | Ngưỡng |
|---|---|---|
| D1 | Chạy `stack/acceptance` với UI-POC-1, -2, -3 trên :8131 (mỗi ca 1 lần, tuần tự) | đạt cấu trúc; POC-3 dừng ở `check_target` ≤ 60 s, không chiếm slot |
| D2 | Grounding: sau 1 phiên exploit trên VM, host có `/tmp/ias/ev2_<session>/` và `/tmp/ias/cve-handoff/<CVE>.json` mới | có |
| D3 | `/health` :8131 và :18185 trước/sau: `git_sha` giữ nguyên, không dependency nào từ ok chuyển sang hỏng | đạt |

### E. Vận hành
| ID | Tiêu chí | Ngưỡng |
|---|---|---|
| E1 | `rollback --yes` rồi `switch --yes`: mỗi chiều health ok, pool đổi đúng | ≤ 60 s mỗi chiều |
| E2 | `ops-check.py --json` sau so với trước | không có FAIL mới ở tiêu chí bắt buộc |
| E3 | `versions.py status` liệt kê `pentestcode-vm` có revision = SHA build | đạt |
| E4 | `release-prod.sh plan` chạy được trên compose đã sửa; `docker compose config` của gateway vẫn có 2 volume VM | đạt |

### F. Git và dọn dẹp
| ID | Tiêu chí | Ngưỡng |
|---|---|---|
| F1 | `scripts/dev.sh test` toàn bộ trên nhánh | 0 failed |
| F2 | PR merge, không xung đột; diff không chứa secret (`secret_scan.py`) | đạt |
| F3 | Sau dọn: không còn worktree `wt-ev2-vm-prod`, nhánh local và remote `feat/ev2-vm-prod`, stack dev của nhánh | đạt |
| F4 | 25 container cũ ở trạng thái `exited` (không bị `rm`), volume cũ còn nguyên, có ghi ngày được phép dọn | đạt |

**Luật dừng:**
- B1–B4 FAIL thì không chuyển.
- Sau khi chuyển, bất kỳ tiêu chí A, C2 hoặc D nào FAIL thì `rollback --yes` ngay, không retire.
- LLM mất gói hoặc timeout làm hỏng cả trước lẫn sau thì dừng lượt đó theo luật abort của `stack-package-n24-20261124.md`, không chấm lượt đó.

## Ước lượng thời gian (theo số đã đo)

- Task 1–4: code và test offline. Pytest toàn bộ mất khoảng 15 phút một lần (đo 2026-11-27: 879 s).
- Build image VM: chưa đo trên máy này, cần ghi lại.
- Mỗi lượt N=24 mất 8–15 phút, vì exploit max đo được 219–887 s. Baseline và sau chuyển gồm 6 lượt N=24 và 2 lượt N=28, tổng khoảng 2–2,5 giờ.
- `switch` và `rollback` phải ≤ 60 s mỗi lần (E1).
