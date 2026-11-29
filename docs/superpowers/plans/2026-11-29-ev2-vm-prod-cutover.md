# Chuyển prod exploit-v2 sang 2 container VM × 12 slot — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Prod exploit-v2 thôi dùng 24 container `secai-docker-pentestcode-N` (mỗi container 1 engine chạy root, mount `docker.sock`, mount live `pentestcode/`) và chuyển sang 2 container VM (`secai-ev2-vm-a`, `secai-ev2-vm-b`), mỗi container 12 engine:
- image bất biến;
- không mount `docker.sock`;
- mỗi slot có user Linux riêng;
- engine có auth;
- có rollback và được chấm theo bộ tiêu chí ở cuối plan.

**Architecture:**
- Chạy compose project riêng `secai-ev2-vm`, gắn vào 2 network bridge sẵn có của prod (`secai-docker_secai-net`, `poc-labs-internal`).
- Dùng image `stack/images/pentestcode-vm`. Image này đã đo ở N=24 trên bridge (`stack-package-n24-20261124.md`). Kế hoạch ngày 2026-11-23 định dùng `network_mode: host` + firewall. Plan này chọn bridge vì đã có số đo, và cổng engine không ra host.
- Prod chỉ đổi 2 chỗ, cả hai qua `scripts/ev2-vm-switch.sh` (có lock, sao lưu, tự rollback):
  1. 3 khoá trong `.env` của `secai-docker`.
  2. Service `gateway` trong compose `secai-docker`: thêm 2 volume HOME slot và `group_add: ["10100"]`.
- 24 container cũ chạy song song cho tới khi đạt tiêu chí, sau đó chỉ `stop` và giữ 3 ngày.

**Tech Stack:** bash, docker compose v2, Python 3.12 (pytest, PyYAML), image `oven/bun:1.3.14`.

**Spec / bằng chứng gốc:**
- Kế hoạch đã chốt: memory `exploit-v2-vm-eval-plan-20261123.md`.
- Đo VM so với prod: `docs/archive/test-results/exploit-v2-vm-20261123.md` và `docs/archive/test-results/stack-package-n24-20261124.md`. Ở lần đo sau, stack đạt 72/72 ok, PoC chạy lại 31/72; prod 71/71, PoC chạy lại 1/71.
- Định nghĩa VM: `stack/compose.yml` (`x-vm`), `stack/lib/pool.sh`, `stack/images/pentestcode-vm/` (`supervisor.py`, `Dockerfile`).
- Rà soát độc lập (Opus, 2026-11-29): các phát hiện đã đưa vào plan, xem mục "Thay đổi sau rà soát".

## Global Constraints

- Quy tắc repo (CLAUDE.md):
  - Code ở worktree `/home/ict/AIEngines/secai/wt-ev2-vm-prod`, nhánh `feat/ev2-vm-prod` (tạo bằng `scripts/wt-new.sh ev2-vm-prod`).
  - Test chỉ chạy qua `scripts/dev.sh test`. Push nhánh sau mỗi task. Không code trên `main`.
- Thao tác lên prod chỉ chạy từ checkout chính ở commit đã merge vào `origin/main`. Không chạy từ worktree feature. Image VM build từ `git archive` của SHA trên `origin/main`.
- Không `docker run/stop/rm/restart` tay vào container prod. Mọi đổi prod đi qua `scripts/ev2-vm-switch.sh`, có lock `~/secai-releases/gateway-deploy.lock` (dùng chung với `release-prod.sh`).
- **Dừng hỏi user** ngay trước `switch --yes`, ngay trước `retire --yes`, và trước mỗi đợt tải N=24/N=28 (chạy ngoài giờ).
- Sao lưu `.env` và `docker-compose.yml` prod vào `~/secai-releases/ev2-vm-<yyyymmdd>/`, mode 600. Khi ghi lại compose phải giữ nguyên mode của file, vì gateway đọc compose qua mount ro.
- Secret: `IAS_SERVER_PASSWORD` sinh bằng `secrets.token_hex(32)` trong `scripts/ev2_vm_patch.py` và ghi thẳng vào `.env` (umask 077). Không in ra stdout, log, argv hay báo cáo. Chạy `python3 -I stack/lib/secret_scan.py` trước mỗi commit.
- LLM cho VM chỉ lấy `QWEN_BASE_URL`, `QWEN_API_KEY`, `QWEN_MODEL`, `QWEN_CONTEXT_WINDOW`, giống pool cũ. Không đọc `LLM_*`.
- Không sửa `release-prod.sh`. Không push GHCR. Không `rm` container hay volume của pool cũ. Dọn sau 3 ngày là việc riêng, phải có xác nhận.
- Commit trailer: `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Tiền điều kiện (chặn Task 6–7)

- **Serving mới (user cung cấp ngày 2026-11-29), đã ghi vào `.env` của `secai-docker`.** Bản sao lưu trước khi sửa: `.env.bak-before-serving-80157-20261129`, mode 600.

  | Dịch vụ | Khoá `.env` | URL | Model | Kiểm 2026-11-29 |
  |---|---|---|---|---|
  | LLM (nginx, 2 replica) | `QWEN_BASE_URL`, `QWEN_API_KEY`, `QWEN_MODEL` | `http://80.15.7.37:44594/v1` | `secai1999/LLM-Autoscan-v1` | `/v1/models` 200; chat trả `pong` sau 0,74 s |
  | Embedding | `EMBEDDING_API_URL`, `_KEY`, `_MODEL` | `http://80.15.7.37:44709` | `secai1999/Embedding-Autoscan-v1` | 200; vector 1024 chiều, 0,65 s |
  | Rerank | `RERANKER_API_URL`, `_KEY`, `_MODEL` | `http://80.15.7.37:44688` | `secai1999/Rerank-Autoscan-v1` | 200; câu liên quan 0,999, câu không liên quan 0,0 |
  | Dịch | (không nằm trong `.env`, xem bên dưới) | `http://80.15.7.37:44523` | `secai1999/Translate-Autoscan-v1` | `/health` 200, `/v1/models` 404 |
  | OCR | (không nằm trong `.env`) | `http://80.15.7.37:44632` | `secai1999/OCR-Autoscan-v1` | không kết nối được |

  Khoá cũ bị endpoint mới trả 401. Khoá mới do user nhập qua hộp secret, đã ghi vào `.env`, file tạm đã shred.
- **`.env` mới chưa có hiệu lực.** Gateway và 25 container pentestcode chỉ đọc env lúc được tạo, nên vẫn đang trỏ endpoint cũ đã chết. Task 6 Step 0 áp `.env` mới, chỉ làm khi user cho phép.
- Dịch và OCR của prod nằm trong profile translation (`~/secai-releases/main-5dedd8dd-20261128/translation-main.json`), trỏ tới `127.0.0.1:18868`/`18083` với model `tencent/Hy-MT2-7B` và `Qwen/Qwen3-VL-2B-Instruct`. Chuyển sang endpoint dịch/OCR mới là việc riêng, **ngoài plan này**.
- Số đo idle ngày 2026-11-29:
  - Pool cũ: 25 container, 15,3 GiB RAM.
  - Host: 125 GiB RAM, còn khoảng 60 GiB khả dụng, 96 CPU.
  - Lần N=24 trước có `MemAvailable` thấp nhất 20,2 GiB. Lần đó chạy kèm datastore của stack, nên prod một mình sẽ dư hơn.

## Review Focus

1. **Gateway đọc file engine ghi trong `/tmp/ias`**: `exploit_v2.py:1229` (`_proven_script_body`), `:855`, `lab_handoff.py:95,142,168`. Engine VM chạy bằng uid/gid riêng của slot với `umask 007` (`supervisor.py:141-143`), còn gateway là uid 10001, nhóm 999. Nếu không làm gì, gateway không đọc được những file này và chất lượng giảm mà không có lỗi nào báo ra. Task 2 sửa bằng setgid nhóm 10100 trên `/tmp/ias`. Test: `test_shared_tmp_setgid_10100`; đo thật ở D2.
2. **Còn phiên exploit đang chạy khi recreate gateway.** Log access không có (đã kiểm), nên dùng ledger: có `exploit_v2_http` (`routes.py:3889`) mà chưa có `exploit_v2_final` (`routes.py:3935`) trong 30 phút gần nhất thì `switch`/`rollback`/`retire` từ chối, trừ khi có `--force`. Test: `test_switch_refuses_when_exploit_active`.
3. **Sửa compose prod 97 KB đầy comment.** Dòng mốc `- pentestcode-pool-8:/ias-pool-home/pentestcode-8` xuất hiện 2 lần (dòng 477 thuộc service pentestcode-8, dòng 1441 thuộc gateway), nên chỉ tìm mốc sau `  gateway:`. Test: `test_compose_patch_only_touches_gateway`, `test_compose_patch_idempotent`, `test_compose_patch_keeps_mode`.
4. **Rollback không được làm mất những thay đổi xảy ra sau khi chuyển**, ví dụ release gateway mới (`release-prod.sh:214`) hay đổi `QWEN_BASE_URL` khi thuê GPU mới. Vì vậy `rollback` dùng patch đảo: chỉ gỡ các dòng và khoá đã thêm. Chỉ bước tự hoàn tác ngay trong `switch` mới khôi phục nguyên byte. Test: `test_rollback_inverse_keeps_later_changes`.
5. **`release-prod.sh rollback` có thể trả compose về bản trước khi chuyển.** Lúc đó gateway vẫn trỏ `vm-*` nhưng mất mount HOME, `_reset_engagement_store` (`exploit_v2.py:338`) không làm gì, và không có lỗi nào báo ra. Ở chế độ VM, `ops-check` phải kiểm gateway có đủ 2 mount và `GroupAdd 10100`. Test: `test_pool_vm_mode_missing_mount_fail`.

---

### Task 1: Compose VM cho prod (`deploy/ev2-vm/compose.yml`)

**Files:** Create `deploy/ev2-vm/compose.yml`; Test `tests/test_ev2_vm_compose.py`

**Interfaces:**
- Produces:
  - Project `secai-ev2-vm`.
  - Service `vm-a` (container `secai-ev2-vm-a`, `VM_PORT_BASE=5101`) và `vm-b` (container `secai-ev2-vm-b`, `VM_PORT_BASE=5201`).
  - Volume `secai-ev2-vm_pool-home-a` và `secai-ev2-vm_pool-home-b`.
  - Biến bắt buộc: `VM_IMAGE`, `IAS_SERVER_PASSWORD`, `QWEN_BASE_URL`, `QWEN_API_KEY`, `QWEN_MODEL`. Khi chạy, đọc qua `--env-file <.env prod>`.

- [ ] **Step 1: Test bằng `yaml.safe_load`, không cần docker.**
  - `test_two_vms_names_ports`: đúng 2 service, tên container và `VM_PORT_BASE` như trên, `VM_SLOTS: "12"`, **không có khoá `profiles`**.
  - `test_vm_security`:
    - `cap_drop == ["ALL"]`; `cap_add` và `security_opt` bằng đúng giá trị trong `x-vm` của `stack/compose.yml` (đọc file để so).
    - Không có `ports`, không có volume nào chứa `docker.sock`.
    - `mem_limit: ${VM_MEM_LIMIT:-48g}`, `pids_limit` có giá trị.
  - `test_vm_networks_external`: hai network `secai-docker_secai-net` và `poc-labs-internal` đều khai báo `external: true` và đúng `name`.
  - `test_vm_mounts`:
    - `/tmp/ias:/tmp/ias` (rw).
    - 4 mount RO từ host `/home/ict/AIEngines/secai/secai-data/{exploitdb,poc,poc-sources}` và `/home/ict/AIEngines/secai/exploitdb-mcp-server` vào `/srv/secai-data/...`.
    - `pool-home-a:/ias-pool-home` cho vm-a, `pool-home-b:/ias-pool-home` cho vm-b.
  - `test_vm_env`:
    - `VM_SHARED_TMP: /tmp/ias`.
    - `OPENCODE_SERVER_PASSWORD: ${IAS_SERVER_PASSWORD:?...}`.
    - `ORCA_LOCAL_BASE_URL: ${QWEN_BASE_URL:?...}`, cùng `API_KEY`, `MODEL_ID`, `CONTEXT`. Không có chuỗi `LLM_`.
    - `image: ${VM_IMAGE:?...}`.
  - `test_vm_healthcheck_all_slots`: healthcheck lặp qua mọi cổng từ `VM_PORT_BASE` tới `VM_PORT_BASE+VM_SLOTS-1` (có auth). Chỉ cần một cổng hỏng là fail.
- [ ] **Step 2:** `scripts/dev.sh test tests/test_ev2_vm_compose.py`. Kỳ vọng: FAIL, vì chưa có file.
- [ ] **Step 3:** Viết compose từ `x-vm` của `stack/compose.yml`. Comment đầu file ghi nguồn gốc và 5 điểm lệch với stack:
  - đường dẫn host;
  - mount `/tmp/ias`;
  - network external;
  - chỉ dùng `QWEN_*`;
  - healthcheck mọi slot.

  Thêm một comment cạnh `mem_limit`: giá trị cuối cùng bằng 1,5 × đỉnh RSS đo được ở Task 7, ghi lại trong báo cáo.
- [ ] **Step 4:** Chạy lại test, kỳ vọng PASS. Rồi chạy `VM_IMAGE=x IAS_SERVER_PASSWORD=x QWEN_BASE_URL=x QWEN_API_KEY=x QWEN_MODEL=x docker compose -f deploy/ev2-vm/compose.yml config -q`, kỳ vọng rc 0. Lệnh này kiểm luôn cú pháp `${A:?}`.
- [ ] **Step 5:** Commit `feat(ev2-vm): compose 2 VM × 12 slot cho prod (project riêng, network external)`, push.

### Task 2: Supervisor chia sẻ `/tmp/ias` với gateway

**Files:** Modify `stack/images/pentestcode-vm/supervisor.py`; Test `tests/test_stack_supervisor_perms.py`

**Interfaces:**
- Produces: env `VM_SHARED_TMP`. Có giá trị thì lúc khởi động supervisor (root) chạy `chgrp VM_SHARED_GID` và `chmod 3777` trên thư mục đó. Mỗi slot chạy với nhóm phụ `VM_SHARED_GID`, nên thư mục con và file do slot tạo thuộc nhóm 10100. Gateway đọc được (`umask 007` cho mode 0660/2770); slot khác đứng ở vị trí "others" nên không đọc được. Không đặt env thì giữ nguyên hành vi hiện tại, nên gói `stack/` không bị ảnh hưởng.
- Xác minh trước khi viết: `setpriv --clear-groups` hiện xoá nhóm phụ. Chỉ thêm `--groups=VM_SHARED_GID` khi `VM_SHARED_TMP` có giá trị. Ghi rõ lý do vì sao vẫn cô lập được (slot j không thuộc nhóm của slot i; file 0660 nhóm 10100 thì slot j đọc được nếu slot j cũng có nhóm 10100). **Nếu thêm nhóm phụ làm các slot đọc được `/tmp/ias` của nhau, chọn cách khác:** thư mục `ev2_<session>` mode 2770 nhóm 10100, owner là slot. Như vậy các slot vẫn đọc được của nhau qua nhóm 10100. Khi đó B3 chỉ áp cho HOME, còn `/tmp/ias` ghi rõ là chung, giống prod hôm nay (mọi engine cũ đều root). Task này phải đo và chọn một trong hai, rồi ghi vào báo cáo.

- [ ] **Step 1:** Test:
  - `test_shared_tmp_setgid_10100`: thư mục tạm, chạy hàm setup, kiểm mode `0o3777` và gid 10100.
  - `test_shared_tmp_unset_noop`.
  - `test_slot_cmd_has_shared_group_only_when_set`: kiểm argv của `setpriv`.
- [ ] **Step 2:** `scripts/dev.sh test tests/test_stack_supervisor_perms.py`, kỳ vọng FAIL. **Step 3:** Sửa `supervisor.py`. **Step 4:** Chạy lại test, kỳ vọng PASS. Chạy cả `tests/test_stack_supervisor_auth.py` và `tests/test_stack_vm_image.py`, kỳ vọng PASS.
- [ ] **Step 5:** Commit `feat(vm): supervisor chia sẻ /tmp/ias với gateway qua nhóm 10100 (bật bằng VM_SHARED_TMP)`, push.

### Task 3: `scripts/ev2-vm-switch.sh` + `scripts/ev2_vm_patch.py` + runbook

**Files:**
- Create: `scripts/ev2-vm-switch.sh`, `scripts/ev2_vm_patch.py`, `docs/operations/ev2-vm.md`, `tests/fixtures/secai-docker-compose.sample.yml` (rút gọn từ compose prod, bỏ secret; có service pentestcode-8 và gateway, mỗi service có một dòng mốc).
- Test: `tests/test_ev2_vm_patch.py`, `tests/test_ev2_vm_switch.py` (sandbox và lệnh giả `docker`/`curl`/`sleep`/`date` theo mẫu `tests/test_release_prod.py`).

**Interfaces:**
- Consumes: `deploy/ev2-vm/compose.yml` (Task 1), `stack/lib/pool.sh 12`, `stack/images/pentestcode-vm/build.sh <sha>`.
- Produces:
  - `scripts/ev2-vm-switch.sh {up <sha>|switch --yes [--force]|rollback --yes [--force]|retire --yes [--force]}`.
    - Biến `SECAI_DOCKER_DIR` mặc định `/home/ict/AIEngines/secai/secai-docker`; biến `SECAI_RELEASES_DIR` mặc định `~/secai-releases`.
    - State ghi vào `$SECAI_RELEASES_DIR/ev2-vm/state.env`: `VM_IMAGE`, `SOURCE_SHA`, `MODE=vm|old`, `RETIRED=0|1`.
  - `ev2_vm_patch.py env-apply <env>`:
    - Đặt `IAS_SERVER_POOL` = output của `stack/lib/pool.sh 12`.
    - Đặt `AGENT_POC_SOURCES_PATH=/srv/secai-data/poc-sources`.
    - Sinh `IAS_SERVER_PASSWORD` nếu chưa có.
    - Giữ nguyên mọi dòng khác.
  - `ev2_vm_patch.py env-revert <env>`: đặt `IAS_SERVER_POOL=` và gỡ dòng `AGENT_POC_SOURCES_PATH`. Giữ mật khẩu: không còn ai dùng thì vô hại.
  - `ev2_vm_patch.py compose-apply <compose>`:
    - Trong khối `gateway:`, chèn sau dòng mốc 2 dòng volume `secai-ev2-vm_pool-home-a:/ias-pool-home-a` và `secai-ev2-vm_pool-home-b:/ias-pool-home-b`, cùng `group_add: ["10100"]`.
    - Khai báo 2 volume top-level với `external: true`.
    - Mọi dòng chèn mang hậu tố comment `# ev2-vm`.
    - Chạy lại không đổi gì thêm. Không thấy mốc thì thoát 2.
  - `ev2_vm_patch.py compose-revert <compose>`: gỡ đúng các dòng có `# ev2-vm`.

- [ ] **Step 1: Test patch.**
  - `test_env_apply_three_keys_keeps_rest`
  - `test_env_apply_keeps_existing_password`
  - `test_env_never_prints_secret`
  - `test_compose_patch_only_touches_gateway` (so `yaml.safe_load` trước/sau: chỉ `services.gateway.volumes`, `services.gateway.group_add` và `volumes.secai-ev2-vm_pool-home-*` khác; mốc của pentestcode-8 không bị chèn)
  - `test_compose_patch_idempotent`
  - `test_compose_patch_bad_anchor_exit2`
  - `test_compose_patch_keeps_mode`
  - `test_revert_is_inverse` (apply rồi revert ra đúng byte gốc)
  - `test_rollback_inverse_keeps_later_changes` (apply, đổi dòng `image:` và `QWEN_BASE_URL`, revert: hai thay đổi đó còn nguyên)
- [ ] **Step 2: Test script.**
  - `test_up_builds_installs_and_waits_24_slots`:
    - `build.sh <sha>` chỉ nhận SHA nằm trên `origin/main`; SHA khác thì thoát lỗi.
    - Compose được chép vào `$SECAI_DOCKER_DIR/ev2-vm/compose.yml` cùng file `SOURCE_SHA`.
    - Chạy `docker compose -p secai-ev2-vm --env-file <.env prod> -f <bản chép> up -d`.
    - Mỗi cổng 5101..5112 được kiểm bằng `docker exec secai-ev2-vm-a`, mỗi cổng 5201..5212 bằng `docker exec secai-ev2-vm-b`: có auth trả 200, không auth trả 401.
  - `test_switch_order` theo đúng thứ tự:
    1. lock;
    2. chốt chặn ledger;
    3. sao lưu (600);
    4. `env-apply`, `compose-apply`;
    5. `docker compose -f <prod> up -d --no-deps --no-build gateway`;
    6. chờ `/health` với `git_sha` không đổi;
    7. kiểm trong gateway: đúng 24 slot, host là `vm-a`/`vm-b`, có mount `/ias-pool-home-a` và `-b`, có nhóm 10100.
  - `test_switch_auto_revert_on_bad_health`: `.env` và compose về đúng byte bản sao lưu, gateway được recreate lại.
  - `test_switch_refuses_when_exploit_active`
  - `test_rollback_not_retired`: patch đảo, recreate gateway, pool về `pentestcode-1..24`.
  - `test_rollback_retired_starts_old_first`: `compose start` 25 service cũ, chờ healthy (≤ 180 s), rồi mới patch đảo và recreate.
  - `test_retire_only_stops_never_rm`: log lệnh không có `rm`, `down` hay `rmi`.
  - `test_retire_refuses_unless_mode_vm`
  - `test_release_prod_touches_only_image_line`: chạy `release-prod.sh run` trong harness với compose đã patch; diff compose chỉ khác ở dòng `image:`.
- [ ] **Step 3:** `scripts/dev.sh test tests/test_ev2_vm_patch.py tests/test_ev2_vm_switch.py`, kỳ vọng FAIL. **Step 4:** Viết code theo khuôn `release-prod.sh`: `set -euo pipefail`, `flock -n`, `wait_health`, tự hoàn tác. **Step 5:** Chạy lại test, kỳ vọng PASS. Chạy thêm `bash -n scripts/ev2-vm-switch.sh`.
- [ ] **Step 6:** Viết `docs/operations/ev2-vm.md`, gồm:
  - up, switch, rollback (≤ 60 s khi chưa retire, ≤ 180 s khi đã retire), retire, dọn sau 3 ngày;
  - **mục đổi LLM**: đổi `QWEN_*` trong `.env` rồi `ev2-vm-switch.sh up <sha-đang-chạy>` (cắt các phiên đang chạy) và recreate gateway. Sau retire không `docker compose up -d` các service pentestcode* như quy trình cũ.

  Cập nhật bảng catalog trong `docs/operations/container-versions.md`.
- [ ] **Step 7:** Commit `feat(ev2-vm): script chuyển prod sang VM (lock, sao lưu, patch đảo, tự hoàn tác) + runbook`, push.

### Task 4: `ops-check.py` và catalog phiên bản hiểu chế độ VM

**Files:** Modify `scripts/ops-check.py` (`POOL_RE`/`POOL_EXPECTED` dòng 64–65, `in_scope()` dòng 637–638, chấm container dòng 1410–1428, cổng SEC-2 dòng 1588), `deploy/services.json`; Test `tests/test_ops_check.py`, `tests/test_versions.py`

**Interfaces:**
- `VM_POOL_RE = re.compile(r"^secai-ev2-vm-[ab]$")`, thêm vào `in_scope()`.
- Chế độ VM: env `IAS_SERVER_POOL` của `secai-docker-gateway` chứa `http://vm-a:`. Khi đó:
  - Phải có đủ 2 VM ở trạng thái `running`/`healthy`.
  - Gateway có mount `/ias-pool-home-a`, `/ias-pool-home-b` và `GroupAdd` chứa `10100`.
  - Container cũ khớp `POOL_RE` ở trạng thái `running` hay `exited` đều được.
- Không ở chế độ VM thì giữ nguyên hành vi hiện tại.
- `deploy/services.json` thêm mục `pentestcode-vm`: `container_pattern "secai-ev2-vm-[ab]"`, role `dependency`, `built_from_repo: true`, upgrade/rollback trỏ tới `ev2-vm-switch.sh`.

- [ ] **Step 1:** Test:
  - `test_pool_vm_mode_pass`
  - `test_pool_vm_mode_old_exited_ok`
  - `test_pool_vm_mode_vm_unhealthy_fail`
  - `test_pool_vm_mode_missing_mount_fail`
  - `test_pool_old_mode_unchanged`
  - `test_vm_in_scope_for_port_check`
  - trong `tests/test_versions.py`: `world()` thêm 2 VM có label revision; `status` liệt kê `pentestcode-vm` mà không báo cờ.
- [ ] **Step 2:** `scripts/dev.sh test tests/test_ops_check.py tests/test_versions.py`, kỳ vọng test mới FAIL. **Step 3:** Sửa code. **Step 4:** Chạy lại, kỳ vọng PASS cả test cũ lẫn mới. **Step 5:** Commit `feat(ops): ops-check và catalog phiên bản hiểu pool VM`, push.

### Task 5: PR công cụ → merge (prod chưa đổi)

- [ ] **Step 1:** `scripts/dev.sh test` toàn bộ, kỳ vọng 0 failed (`main` 2a62eec9 xanh). Chạy `python3 -I stack/lib/secret_scan.py` và `git diff --check origin/main...`, kỳ vọng sạch.
- [ ] **Step 2:** Mở PR "feat(ev2-vm): công cụ chuyển prod sang 2 VM × 12 (chưa chuyển)" và link PR. **Dừng hỏi user được merge chưa.** Sau đó merge.
- [ ] **Step 3:** Làm theo CLAUDE.md "Sau khi merge PR":
  - `scripts/wt-prune.sh --yes` bỏ qua worktree đang mở.
  - `git -C <main> merge --ff-only origin/main`.
  - `scripts/release-prod.sh plan`.

  Nhánh không đổi `src/`, Dockerfile hay deps thì không release, chỉ ghi lý do. Có đổi thì `run --yes`.

### Task 6: Baseline trên prod hiện tại (cần LLM, user cho phép đợt tải)

- [ ] **Step 0 (dừng hỏi user):** Áp `.env` mới cho prod: `docker compose -f <prod compose> up -d --no-deps --no-build gateway pentestcode pentestcode-1 … pentestcode-24`. Đây là quy trình "đổi GPU" có sẵn trong comment của compose prod. Lệnh này cắt các phiên exploit đang chạy, nên kiểm ledger trước như Review Focus 2.
  - Kỳ vọng: `/health` :8131 có `embedding`/`reranker` ok. Từ trong `secai-docker-pentestcode-1`, `curl "$ORCA_LOCAL_BASE_URL/models"` trả 200.
  - Rollback: chép `.env.bak-before-serving-80157-20261129` về `.env`, chạy lại đúng lệnh trên.
- [ ] **Step 1:** Tiền điều kiện:
  - Từ trong `secai-docker-gateway`, `/v1/models` của LLM trả 200.
  - Các lab trong `local/loadtest-results/tools/labs.json` đang chạy, gồm `192.168.96.21:9000`.
- [ ] **Step 2:** Ghi số trước khi chuyển vào `~/secai-releases/ev2-vm-<date>/before/`:
  - `python3 -I scripts/ops-check.py --json`;
  - `python3 -I scripts/versions.py status`;
  - `/health` của :8131 và :18185;
  - `docker stats --no-stream` cho 25 container pool;
  - `free -b`.
- [ ] **Step 3:** Chạy 3 lượt N=24 và 1 lượt N=28 bằng `local/loadtest-results/tools/prod_ramp.py`, cùng lab và cấu hình với `stack-package-n24-20261124.md`, nghỉ 60 s giữa các lượt. Chấm bằng `analyze_quality.py` và `oracle_rerun.py`. Kết quả thô lưu ở `local/loadtest-results/<date>-cutover-before-*`, không commit.

### Task 7: Dựng VM, chuyển, đánh giá (chạy từ checkout chính, sau Task 5)

- [ ] **Step 1:** `scripts/ev2-vm-switch.sh up $(git rev-parse origin/main)`. Kỳ vọng: 24/24 slot trả 200 khi có auth, 401 khi không. Chấm B1–B6. Có FAIL thì dừng, quay lại Task 1–3, không chuyển.
- [ ] **Step 2:** **Dừng hỏi user**, rồi `switch --yes`. Kỳ vọng: in `SWITCH OK`, `/health` vẫn đúng `git_sha` cũ.
- [ ] **Step 3:** Chấm E1a: `rollback --yes`, đo thời gian, rồi `switch --yes` lại.
- [ ] **Step 4:** Chấm D1–D3. Sau đó chạy tải 3 lượt N=24 và 1 lượt N=28, cùng lab và script với Task 6. Chấm nhóm A và C.
- [ ] **Step 5:** Bất kỳ tiêu chí bắt buộc nào FAIL thì `rollback --yes` ngay, ghi lại, dừng và báo user.
- [ ] **Step 6:** Tất cả PASS: **dừng hỏi user**, rồi `retire --yes`. Chấm E1b ở sandbox (`test_rollback_retired_starts_old_first`); không diễn tập trên prod khi không có lý do. Chấm E2–E4.

### Task 8: PR báo cáo → merge → dọn

- [ ] **Step 1:** Viết `docs/archive/test-results/ev2-vm-prod-cutover-<date>.md`, gồm:
  - bảng tiêu chí (PASS/FAIL, bằng chứng, số trước/sau);
  - `mem_limit` cuối cùng (1,5 × đỉnh đo được);
  - lựa chọn ở Task 2;
  - rủi ro đã chấp nhận (B3b);
  - lệnh rollback và ngày được phép dọn pool cũ.

  Đặt `mem_limit` qua `VM_MEM_LIMIT` trong `.env`. Commit, push, mở PR, link, merge.
- [ ] **Step 2:** Làm theo CLAUDE.md "Sau khi merge PR" như Task 5 Step 3.
- [ ] **Step 3:** `scripts/wt-prune.sh --yes --remote` sau khi đóng phiên trong worktree. Kỳ vọng: worktree, nhánh local, nhánh remote và stack dev `secai-gw-dev-ev2-vm-prod` đều bị dọn. Xoá image VM hỏng/thừa không container nào dùng. Không đụng pool cũ.
- [ ] **Step 4:** Cập nhật memory `exploit-v2-vm-eval-plan-20261123.md` và `prod-deploy-main-sync-20261119.md`.

---

## Tiêu chí đánh giá thành công

Mọi tiêu chí là bắt buộc. "Trước" là số đo ở Task 6 trên prod cũ, cùng ngày và cùng LLM; "sau" là số đo ở Task 7.

### A. Chính xác (tải thật)
| ID | Tiêu chí | Ngưỡng |
|---|---|---|
| A1 | Exploit `ok`, 3 lượt N=24 | sau ≥ 71/72 và ≥ trước − 1 |
| A2 | PoC người dùng nhận được, chạy lại ra bằng chứng (`oracle_rerun.py`) | sau ≥ max(27/72, trước) |
| A3 | Phiên không có `final`; `engine_retry` do mất kết nối | 0 và 0 |
| A4 | Watchdog cắt phiên đã có bằng chứng | 0 |
| A5 | N=28: cả 28 phiên có `final`, 4 phiên xếp hàng đều được slot; lượt kế tiếp lấy đủ 24 slot không phải chờ | đạt |

### B. Cô lập, bảo mật, kết nối (trước khi chuyển)
| ID | Tiêu chí | Ngưỡng |
|---|---|---|
| B1 | VM không có `docker.sock`, không publish cổng ra host, `CapDrop=[ALL]`, `no-new-privileges` | 2/2 VM |
| B2 | 24 slot: không mật khẩu trả 401, có mật khẩu trả 200 | 24/24 |
| B3 | User slot i không đọc được HOME slot j (6 cặp ngẫu nhiên, `Permission denied`) | 6/6 |
| B3b | Slot i gọi API slot j bằng `$OPENCODE_SERVER_PASSWORD` trong shell của mình | **ghi nhận, không chấm**: rủi ro đã biết (mọi slot dùng chung mật khẩu, bash kế thừa env), vẫn tốt hơn hôm nay (engine không auth). Báo cáo phải ghi kết quả và hướng sửa |
| B4 | Giá trị mật khẩu không xuất hiện trong `docker logs` gateway/VM, output script, payload SSE/`final` của các lượt tải, báo cáo (grep) | 0 lần |
| B5 | Từ bên trong mỗi VM, bằng user slot: `curl` tới `/v1/models` của LLM và tới mọi lab trong `labs.json` | 200 / mở cổng |
| B6 | Kill bun của 1 slot: supervisor khởi động lại slot đó, 11 slot còn lại không gián đoạn; `.State.Health.FailingStreak` > 0 rồi về 0 | đạt |

### C. Tài nguyên
| ID | Tiêu chí | Ngưỡng |
|---|---|---|
| C1 | RAM idle của 2 VM (`docker stats`, 5 phút sau `up`, chưa có tải) | ≤ 15,3 GiB (pool cũ đo ngày 2026-11-29) |
| C2 | Trong N=24/N=28: số container `OOMKilled`; `MemAvailable` thấp nhất của host. Lúc này pool cũ vẫn chạy idle (khoảng 15 GiB), nên đây là mức xấu nhất; sau retire sẽ dư thêm chừng ấy | 0; ≥ 20 % |

### D. Giữ nguyên tính năng
| ID | Tiêu chí | Ngưỡng |
|---|---|---|
| D1 | `stack/acceptance` với UI-POC-1, -2, -3 trên :8131 (mỗi ca 1 lần, chạy tuần tự) | đạt cấu trúc; POC-3 dừng ở `check_target` trong ≤ 60 s, không chiếm slot |
| D2 | Sau 1 phiên exploit trên VM, **chính gateway** đọc được file engine đã ghi: `docker exec secai-docker-gateway cat /tmp/ias/ev2_<session>/<file exploit>` và `findings.md`/`final_report.md` nếu có. Chat hỏi lại đúng CVE đó thì có grounding lab | đọc được; có grounding |
| D3 | `/health` của :8131 và :18185 trước/sau: `git_sha` không đổi, không dependency nào từ ok chuyển sang hỏng | đạt |

### E. Vận hành
| ID | Tiêu chí | Ngưỡng |
|---|---|---|
| E1a | `rollback --yes` rồi `switch --yes` khi chưa retire: health ok, pool đổi đúng | ≤ 60 s mỗi chiều |
| E1b | Rollback sau retire (sandbox): khởi động 25 container cũ, chờ healthy, rồi chuyển | test PASS; tài liệu ghi ≤ 180 s |
| E2 | `ops-check.py --json` sau so với trước | không có FAIL mới ở tiêu chí bắt buộc |
| E3 | `versions.py status` có `pentestcode-vm`, revision = SHA build | đạt |
| E4 | `release-prod.sh plan` chạy được trên compose đã patch; `docker compose config` của gateway còn 2 volume VM và `group_add` | đạt |

### F. Git và dọn dẹp
| ID | Tiêu chí | Ngưỡng |
|---|---|---|
| F1 | `scripts/dev.sh test` toàn bộ trên nhánh trước mỗi PR | 0 failed |
| F2 | Hai PR (công cụ, báo cáo) đều merge không xung đột; diff không có secret (`secret_scan.py`) | đạt |
| F3 | Sau dọn: không còn worktree `wt-ev2-vm-prod`, nhánh local/remote `feat/ev2-vm-prod`, hay stack dev của nhánh | đạt |
| F4 | 25 container cũ ở trạng thái `exited` (không `rm`), volume cũ còn nguyên, báo cáo có ghi ngày được dọn | đạt |

**Luật dừng:**
- B1–B6 FAIL thì không chuyển.
- Sau khi chuyển, A, C2 hoặc D FAIL thì `rollback --yes` ngay, không retire.
- Lượt tải nào LLM mất gói hoặc timeout ở cả hai phía thì bỏ lượt đó theo luật abort của `stack-package-n24-20261124.md`.

## Thay đổi sau rà soát (Opus, 2026-11-29)

**Đã sửa:**
- `/tmp/ias` không đọc được: thêm Task 2 và viết lại D2.
- Thao tác prod chạy từ nhánh chưa merge: thêm Task 5, merge công cụ trước, các bước dừng hỏi user.
- Rollback ghi đè thay đổi về sau: đổi sang patch đảo.
- Mất mount khi `release-prod rollback`: `ops-check` kiểm mount.
- Mật khẩu dùng chung giữa các slot: thêm B3b và mở rộng B4.
- Chốt chặn phiên đang chạy: dùng ledger.
- `mem_limit`: 48g (mức của số đo duy nhất, stack N=24), chốt lại theo số đo prod.
- Quy trình đổi LLM: thêm vào runbook.
- Kiểm kết nối: thêm B5.
- `in_scope()` thiếu VM: thêm vào.
- Rollback sau retire: thêm E1b.
- Healthcheck chỉ kiểm 1 slot: kiểm mọi slot, thêm B6.
- Mốc compose trùng; khoá `profiles`; curl nhầm container của vm-b; dùng `QWEN_*`; sinh mật khẩu bằng `secrets`; ghi rõ chọn bridge.
- Bỏ lệnh con `status`. Thay test release đầy đủ bằng test chỉ đổi dòng `image:`.

**Chưa xử lý:**
- `database.db` và `ct.bin` trong `/tmp/ias` thuộc root 0644: chưa biết tiến trình nào ghi. B5 và D2 sẽ lộ ra nếu slot cần ghi.
- Rule firewall `DOCKER-USER`: cần sudo, ngoài phạm vi.

## Ước lượng thời gian (theo số đã đo)

- Task 1–4: code và test offline. Pytest toàn bộ mất khoảng 15 phút mỗi lần (đo 2026-11-27: 879 s), chạy 2 lần (Task 5 và Task 8).
- Build image VM: chưa đo trên máy này, ghi lại khi chạy.
- Tải: mỗi lượt N=24 mất 8–15 phút (exploit max đo được 219–887 s). Tổng 6 lượt N=24 và 2 lượt N=28 khoảng 2–2,5 giờ, không tính thời gian chờ user cho phép.
- `switch`/`rollback`: ≤ 60 s mỗi lần.
