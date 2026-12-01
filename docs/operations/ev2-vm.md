# exploit-v2 trên 2 VM (secai-ev2-vm)

Prod exploit-v2 chạy trên 2 container `secai-ev2-vm-a` và `secai-ev2-vm-b`, mỗi container 12 slot (cổng 5101..5112 và 5201..5212, không publish ra host). Pool cũ gồm 25 container `secai-docker-pentestcode*` được giữ lại để rollback. Mọi thao tác đi qua `scripts/ev2-vm-switch.sh`, chạy từ checkout chính đã ở `origin/main`:

```sh
scripts/ev2-vm-switch.sh up <sha> [--force]
scripts/ev2-vm-switch.sh switch --yes [--force]
scripts/ev2-vm-switch.sh rollback --yes [--force]
scripts/ev2-vm-switch.sh retire --yes [--force]
```

- **Lock**: dùng chung `~/secai-releases/gateway-deploy.lock` với `release-prod.sh`. Có release đang chạy thì script từ chối.
- **Chốt chặn ledger**: `switch`, `rollback`, `retire` (và `up` khi đã `MODE=vm`) đọc `tool_audit` trong `gateway.db` (đọc trong container gateway). Có `exploit_v2_http` trong 30 phút qua mà chưa có `exploit_v2_final` cùng `run_id` thì từ chối. Không đọc được ledger cũng từ chối. `--force` bỏ qua chốt này.
- **Trạng thái**: `~/secai-releases/ev2-vm/state.env` gồm `VM_IMAGE`, `SOURCE_SHA`, `MODE=vm|old`, `RETIRED=0|1`.
- **Sao lưu**: `.env` và `docker-compose.yml` prod được chép vào `~/secai-releases/ev2-vm-<yyyymmdd>/` (thư mục 700, file 600) trước mỗi lần sửa.
- **Mật khẩu**: `IAS_SERVER_PASSWORD` chỉ được `up` sinh, một lần, vào `.env` prod. `switch` không tự sinh mật khẩu mới: nếu `.env` thiếu (ví dụ vừa khôi phục từ bản sao lưu cũ hơn lần `up`) thì từ chối. Script không in mật khẩu, kể cả khi lỗi.

## 1. up: dựng 2 VM

```sh
scripts/ev2-vm-switch.sh up "$(git rev-parse origin/main)"
```

Lệnh `up` làm các bước sau:

1. Chỉ nhận SHA nằm trên `origin/main`.
2. Build `secai-pentestcode-vm:<sha8>-<ngày>` từ git archive.
3. Chép `deploy/ev2-vm/compose.yml` của đúng SHA đó vào `secai-docker/ev2-vm/compose.yml`, kèm file `SOURCE_SHA`.
4. Thêm `IAS_SERVER_PASSWORD` vào `.env` nếu chưa có.
5. Chạy `docker compose -p secai-ev2-vm --env-file .env -f ev2-vm/compose.yml up -d`.
6. Chờ đủ 24 slot, tối đa 180 s. Mỗi slot phải trả 200 khi có auth và 401 khi không có auth.

Khi `MODE=old`, gateway chưa đổi gì ở bước này.

Khi `MODE=vm` (VM đang phục vụ), `up` còn làm thêm:

- Chạy chốt chặn ledger, đọc `git_sha` hiện tại và giữ lại bản compose VM cũ.
- Nếu 24 slot của bản mới không đạt, `up` dựng lại VM bằng image, compose và `SOURCE_SHA` cũ rồi thoát lỗi. `VM_IMAGE` chỉ được ghi vào state sau khi probe đạt.
- Probe đạt thì recreate gateway, chờ `/health` trả đúng `git_sha` cũ và kiểm pool gateway là 24 slot VM.

Mọi bước trên đều chạy dưới lock.

## 2. switch: gateway sang pool VM

```sh
scripts/ev2-vm-switch.sh switch --yes
```

Thứ tự: lock → chốt chặn ledger → đọc `git_sha` từ `/health` :8131 và pool hiện tại → kiểm lại 24 slot → sao lưu → sửa `.env` → sửa compose → `docker compose up -d --no-deps --no-build gateway` → chờ `/health` trả đúng `git_sha` cũ → kiểm trong gateway.

Bước kiểm trong gateway phải ra đúng `n=24 hosts=vm-a,vm-b ok=24 mounts=1 gid=1`, nghĩa là:

- có 24 slot, host là `vm-a` hoặc `vm-b`;
- từ trong gateway, cả 24 slot trả 200 cho `GET /global/health` bằng Basic auth của chính gateway (`ok=24`; timeout 5 s mỗi slot). Mật khẩu lệch với VM sẽ ra 401 và `ok` nhỏ hơn 24, khi đó script tự hoàn tác;
- có mount `/ias-pool-home-a` và `/ias-pool-home-b`;
- có nhóm 10100.

Script sửa hai file:

- `.env`: `IAS_SERVER_POOL` lấy từ `stack/lib/pool.sh 12`, và `AGENT_POC_SOURCES_PATH=/srv/secai-data/poc-sources`.
- Compose: trong `gateway:` thêm `group_add: ["10100"]` và 2 volume `secai-ev2-vm_pool-home-a`/`-b`, đặt sau dòng mount `pentestcode-pool-8` của gateway. Hai volume này cũng được khai `external: true` ở mục volumes top-level. Mọi dòng thêm vào đều có hậu tố `# ev2-vm`.

Hỏng ở bất kỳ bước nào sau khi đã sửa file thì script tự hoàn tác: chép lại đúng byte `.env` và compose từ bản sao lưu, recreate gateway rồi thoát lỗi. `MODE` vẫn là `old`. Bị ngắt giữa chừng bằng Ctrl-C, `kill` hoặc rớt SSH (INT, TERM, HUP) cũng hoàn tác như vậy. Hoàn tác vẫn chạy hết kể cả khi terminal hay `| tee` đã chết. Chi tiết của bước hoàn tác được ghi vào `ev2-vm-<ngày>/revert.log`. Riêng `kill -9` thì không bắt được.

`switch` từ chối chạy khi trạng thái đã lệch với `MODE=old`, tức là compose prod đã có dòng `# ev2-vm`, `.env` đã có `IAS_SERVER_POOL` khác rỗng, hoặc gateway đã dùng pool VM. Mục đích là không ghi đè `pool-before.txt`, file mà rollback dùng để so. Gặp trường hợp này thì khôi phục `.env` và compose từ `~/secai-releases/ev2-vm-*/` bằng tay rồi chạy lại.

`release-prod.sh` vẫn chạy bình thường trên compose đã sửa, vì nó chỉ đổi dòng `image:`.

## 3. rollback: về pool cũ

```sh
scripts/ev2-vm-switch.sh rollback --yes
```

- **Chưa retire** (≤ 60 s): gỡ các dòng `# ev2-vm` khỏi compose. Trong `.env`, đặt `IAS_SERVER_POOL=` rỗng và gỡ `AGENT_POC_SOURCES_PATH`. Sau đó recreate gateway, chờ `/health` trả đúng `git_sha`, rồi kiểm pool gateway khớp pool trước switch (24 slot `pentestcode-1..24`).
- **Đã retire** (≤ 180 s): trước tiên chạy `docker compose up -d --no-deps --no-build` cho 25 service `pentestcode*` (không dùng `start`, để container được tạo lại theo `.env` hiện tại nếu `QWEN_*` đã đổi) và chờ tất cả healthy, tối đa 180 s. Có container không lên thì dừng ở đây, gateway vẫn dùng VM. Đủ healthy thì làm tiếp như trường hợp chưa retire.

Trước khi đảo, rollback sao lưu `.env` và compose đang chạy (đã patch). Hỏng sau khi đã sửa file, hoặc bị ngắt bằng INT, TERM hay HUP, thì script quay lại đúng bản đó, recreate gateway, và `MODE` vẫn là `vm`.

Rollback chỉ đảo đúng những dòng script đã thêm, nên các thay đổi làm sau switch vẫn được giữ. Ví dụ: tag `image:` do `release-prod.sh` đổi, hay `QWEN_*` vừa sửa. `IAS_SERVER_PASSWORD` cũng được giữ, vì pool cũ không dùng nó. 2 VM vẫn chạy nhưng gateway không còn gọi tới.

## 4. retire: dừng pool cũ

Chỉ chạy khi `MODE=vm` và VM đã chạy ổn:

```sh
scripts/ev2-vm-switch.sh retire --yes
```

Trước khi dừng, script kiểm trong gateway rằng pool đang dùng thật đúng là 24 slot VM. Nếu không đúng thì từ chối, kể cả khi state ghi `MODE=vm`. Sau đó lệnh này chỉ chạy `docker compose stop` cho 25 service `pentestcode*`. Không có `rm`, `down` hay `rmi`, nên container, image và volume `pentestcode-pool-*` còn nguyên để rollback.

## Lưu ý

- **File trong `/tmp/ias`**: supervisor đặt setgid nhóm 10100 cho `/tmp/ias`, nên file *tạo mới* trong đó thuộc nhóm 10100 và gateway đọc được. File được `mv` hoặc `cp -p` từ nơi khác vào thì giữ nhóm riêng của slot, nên gateway có thể không đọc được. Kiểm D2 sẽ cho thấy lỗi này.
- **Chạy lại `up` cùng SHA trong cùng ngày** sẽ gắn lại đúng tên tag image cũ (`secai-pentestcode-vm:<sha8>-<ngày>`). Khi đó bản "VM cũ" dùng để quay lại khi probe hỏng không phải là một image khác: quay lại chỉ khôi phục compose copy và `SOURCE_SHA`, image vẫn là bản vừa build.

## 5. Dọn sau 3 ngày

Sau 3 ngày VM chạy ổn (đạt tiêu chí đánh giá):

- Có thể xoá các thư mục sao lưu `~/secai-releases/ev2-vm-<yyyymmdd>/` cũ, nhưng giữ bản của lần switch đang dùng.
- Image VM cũ (`secai-pentestcode-vm:*`) không còn container nào dùng thì có thể xoá bằng tay.
- Không xoá container hay volume pool cũ bằng script này. Muốn bỏ hẳn pool cũ thì phải có quyết định riêng: sửa compose `secai-docker` và review như một thay đổi cấu hình prod.

## Đổi LLM (QWEN_*)

VM đọc LLM từ `QWEN_BASE_URL`, `QWEN_API_KEY`, `QWEN_MODEL` và `QWEN_CONTEXT_WINDOW` trong `.env` prod. Khi `MODE=vm`, sửa các biến này trong `.env` rồi chạy đúng một lệnh:

```sh
scripts/ev2-vm-switch.sh up "$(sed -n 's/^SOURCE_SHA=//p' ~/secai-releases/ev2-vm/state.env)"
```

Lệnh này recreate 2 VM với env mới, rồi recreate cả gateway để nhận `QWEN_*` mới, kèm kiểm `git_sha` và pool. Tất cả chạy dưới lock, xem mục 1. Vì recreate VM **cắt mọi phiên exploit-v2 đang chạy**, lệnh qua chốt chặn ledger trước. Không chạy `docker compose` tay vào gateway prod.

Khi đổi cả máy serving (LLM + embedding + rerank), dùng [`scripts/serving-repoint.sh`](serving-repoint.md): script sửa `QWEN_*` và recreate gateway cùng pool VM đang chạy (đúng image đang chạy), có lock, chốt chặn ledger và tự hoàn tác; nó không probe 24 slot như `up`.

Sau khi đã retire, **không** chạy `docker compose up -d` cho các service `pentestcode*` như quy trình cũ: làm vậy sẽ bật lại pool cũ mà gateway không dùng. Muốn quay về pool cũ thì dùng `rollback --yes`.
