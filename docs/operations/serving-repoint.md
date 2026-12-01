# Trỏ gateway prod sang máy serving thuê

`scripts/serving-repoint.sh` thay bước 6/7 làm tay trong README của `secai-serving` (sao lưu `.env`, `sed` URL/key, recreate gateway và `pentestcode*`, `curl /health`, khôi phục bằng tay). Script đổi LLM, embedding và rerank của gateway prod `secai-docker` sang máy mới, kiểm lại, và tự hoàn tác khi kiểm không đạt.

```sh
scripts/serving-repoint.sh switch --env-file ~/serving-new.env --dry-run   # xem trước, không đổi gì
scripts/serving-repoint.sh switch --env-file ~/serving-new.env --yes       # đổi prod
scripts/serving-repoint.sh status                                          # đang trỏ đâu, health, con trỏ rollback
scripts/serving-repoint.sh rollback --dry-run                              # xem rollback sẽ đổi biến nào
scripts/serving-repoint.sh rollback --yes                                  # về .env trước lần switch gần nhất
```

Chạy từ checkout chính đã ở `origin/main`. Recreate gateway và pool exploit làm **đứt mọi phiên chat/exploit đang chạy**.

## 1. File input

File `KEY=VALUE` (mode 600, đặt ngoài Git), chứa giá trị của máy mới:

```sh
LLM_BASE_URL=http://<ip>:<port>/v1        # hoặc QWEN_BASE_URL; bắt buộc kết thúc bằng /v1
LLM_API_KEY=<key>                         # hoặc QWEN_API_KEY
LLM_MODEL=DuyTa/Cyber-F1-AWQ              # hoặc QWEN_MODEL; phải có trong GET /v1/models
# LLM_CONTEXT_WINDOW=131072               # tuỳ chọn
EMBEDDING_API_URL=http://<ip>:<port>      # không kèm /v1
EMBEDDING_MODEL=DuyTa/sec-embedding
EMBEDDING_API_KEY=<key>
RERANKER_API_URL=http://<ip>:<port>       # không kèm /v1
RERANKER_MODEL=DuyTa/sec-rerank
RERANKER_API_KEY=<key>
```

Ví dụ tạo file từ máy vừa thuê (key đọc từ file, không gõ ra màn hình):

```sh
install -m 600 /dev/null ~/serving-new.env
KEY=$(cat ../secai-serving/docker/api.key)
printf '%s\n' "LLM_BASE_URL=$LLM_URL/v1" "LLM_API_KEY=$KEY" "LLM_MODEL=DuyTa/Cyber-F1-AWQ" \
  "EMBEDDING_API_URL=$EMB_URL" "EMBEDDING_MODEL=DuyTa/sec-embedding" "EMBEDDING_API_KEY=$KEY" \
  "RERANKER_API_URL=$RERANK_URL" "RERANKER_MODEL=DuyTa/sec-rerank" "RERANKER_API_KEY=$KEY" > ~/serving-new.env
unset KEY
```

Quy tắc:

- **Allow-list.** Chỉ nhận các tên ở trên, cộng nhóm tuỳ chọn `TRANSLATE_V2_OCR_*`, `TRANSLATE_V2_SPECIALIST_*`, `MULTILANG_SPECIALIST_*` (`BASE_URL`, `API_KEY`, `MODEL`). Có tên ngoài danh sách thì từ chối cả file. Lỗi chỉ nêu tên biến, không nêu giá trị.
- **Nhóm tuỳ chọn** chỉ được áp khi `.env` prod đã có đúng dòng đó; thiếu thì bỏ qua và cảnh báo. Lý do: dịch/OCR prod (`secai-translation-gateway`, `secai-translation-worker`) chạy theo profile release riêng, không đọc `secai-docker/.env`. Đổi serving dịch/OCR làm theo runbook dịch.
- **QWEN_* và LLM_*.** Input dùng tên nào cũng được; có cả hai mà khác giá trị thì từ chối. Khi ghi, script luôn ghi `QWEN_X` (compose prod nội suy `${QWEN_*}` cho `pentestcode*` và VM), và ghi cùng giá trị vào `LLM_X` nếu `.env` đã có dòng đó. Gateway chọn dòng **có mặt** đầu tiên (`LLM_X` thắng, kể cả khi rỗng), nên script từ chối nếu sau khi sửa còn dòng `LLM_X=` rỗng che `QWEN_X` (ví dụ `LLM_CONTEXT_WINDOW=` mà input không có giá trị). Xem ghi chú trong `stack/README.md`.
- **Định dạng.** URL phải là `http(s)://host[:port]`, không chứa user:pass, không trỏ loopback (`127.*`, `localhost`): container không tới được. Giá trị không được chứa khoảng trắng, nháy, `$`, `#`, `\`.
- Các dòng khác trong `.env` giữ nguyên byte; tên trùng lặp trong `.env` thì từ chối.

## 2. switch

Thứ tự:

1. Kiểm file input, in kế hoạch: chỉ tên biến, giá trị che (`~ QWEN_BASE_URL=*** (đổi)`, `+` thêm, `=` giữ).
2. Gateway `secai-docker-gateway` phải thuộc compose project `secai-docker` và đúng file `secai-docker/docker-compose.yml`; không thì từ chối.
3. Xác định pool exploit cần recreate: các service `pentestcode`, `pentestcode-N`, `vm-*` trong `docker compose config --services` **đang chạy** (service đã stop, ví dụ `pentestcode*` đã retire, không bị bật lại), cộng pool VM project `secai-ev2-vm` nếu đang chạy (recreate bằng đúng image đang chạy và `--env-file .env`).
4. Probe từ **host** bằng URL/model/key của file input: `GET /v1/models` phải có model LLM; `POST /v1/embeddings` 1 mục và `POST /v1/rerank` 1 tài liệu phải trả kết quả đúng model. Key chỉ đi tới curl qua stdin (`curl -K -`), không nằm trong argv.
5. `--dry-run` dừng ở đây.
6. Lấy lock `~/secai-releases/gateway-deploy.lock` (chung với `release-prod.sh`, `ev2-vm-switch.sh`); đang bị giữ thì từ chối.
7. Chốt chặn ledger exploit-v2 như `ev2-vm-switch.sh`: có phiên chạy trong 30 phút qua, hoặc không đọc được ledger, thì từ chối. `--force` bỏ qua.
8. Đọc `git_sha` từ `/health` :8131, tạo `~/secai-releases/serving-repoint-<yyyymmdd-HHMMSS>/` (700), ghi `health-before.json`, sao lưu `.env` thành `env.bak` (600) và ghi đường dẫn đó vào `~/secai-releases/serving-repoint.bak` (600).
9. Sửa `.env` tại chỗ (giữ inode, mode 0600).
10. `docker compose up -d --no-deps --no-build gateway <pool>` (+ pool VM nếu có).
11. Chờ `/health` (mặc định ≤ 180 s, `SERVING_REPOINT_HEALTH_TIMEOUT`): `git_sha` không đổi, `llm` và `qwen` là `true`, `serving.embedding.ok` và `serving.reranker.ok` là `true`, `model` đúng tên yêu cầu, `endpoint` đúng host:port mới. Rồi chờ mọi container pool healthy (≤ 180 s, `SERVING_REPOINT_POOL_TIMEOUT`).
12. Ghi `health-after.json`, `RECORD.md` (tên biến đổi, model, host:port, pool, đường dẫn sao lưu; không có key) và một dòng `versions.py record` (lỗi ghi sổ chỉ cảnh báo).

Hỏng ở bước 9–11, hoặc bị ngắt bằng INT/TERM/HUP (Ctrl-C, rớt SSH), script tự hoàn tác: chép lại đúng byte `.env` từ `env.bak`, trả con trỏ rollback về giá trị trước switch, recreate cùng tập service, chờ `/health` về đúng `git_sha`, rồi thoát lỗi. Chi tiết ở `revert.log` trong thư mục bản ghi. `kill -9` không bắt được: khi đó con trỏ đã trỏ `env.bak`, dùng `rollback --yes`.

**Container phải tới được URL.** Probe ở bước 4 chạy từ host; gateway, `pentestcode*` và VM gọi từ trong container. Tunnel SSH phải bind IP docker0 (thường `172.17.0.1`) hoặc IP LAN, không bind `127.0.0.1`. Bước 11 kiểm lại từ gateway; URL host gọi được mà container không gọi được thì `/health` sai và script tự hoàn tác.

## 3. rollback

`rollback` đọc `~/secai-releases/serving-repoint.bak`, nên chạy được từ terminal khác, phiên SSH khác. Con trỏ chỉ được trỏ vào `~/secai-releases/serving-repoint-*/env.bak`.

1. In tên biến serving sẽ đổi, và tên các biến **ngoài** serving đã khác bản sao lưu (sẽ giữ nguyên) (`--dry-run` dừng ở đây).
2. Kiểm project, lấy lock, chốt chặn ledger (`--force` để bỏ qua).
3. Sao lưu `.env` đang chạy thành `serving-repoint-<ts>-rollback/env.before-rollback`. Chỉ các biến serving (`QWEN_*`, `LLM_BASE_URL/API_KEY/MODEL/CONTEXT_WINDOW`, `EMBEDDING_*`, `RERANKER_*`, nhóm dịch/OCR tuỳ chọn) lấy lại giá trị trong `env.bak`; biến serving không có trong `env.bak` (do switch thêm) bị xoá dòng. Sửa tại chỗ, mode 0600. Rồi recreate gateway + pool đang chạy.
4. Chờ `/health` trả đúng `git_sha`. **Không** đòi `llm=true`: serving cũ có thể đã tắt. Gateway không trả lời thì hoàn tác về `env.before-rollback`.
5. Thành công thì con trỏ chuyển vào `pointer.used` trong thư mục bản ghi; rollback lần nữa sẽ báo không có con trỏ.

Biến ngoài serving không bị đảo, nên thay đổi `.env` làm sau switch được giữ (ví dụ `IAS_SERVER_POOL` của `ev2-vm-switch.sh`). Bản `.env` trước rollback vẫn nằm ở `env.before-rollback`. Riêng tự hoàn tác giữa chừng (mục 2) thì chép nguyên byte, vì trong lúc giữ lock không ai khác sửa `.env`.

## 4. status

In các biến serving trong `.env` (URL chỉ host:port, model đầy đủ, key chỉ `<đã đặt>`/`<rỗng>`), con trỏ rollback, bản ghi gần nhất, trạng thái lock và tóm tắt `/health` (`git_sha`, `llm`, `qwen`, embedding/reranker `ok`/`model`/`endpoint`). Chỉ đọc.

## 5. Quy trình máy thuê

1. Thuê và smoke máy theo README `secai-serving` (bước 1–5).
2. Tạo file input (mục 1), chạy `switch --dry-run`, đọc kế hoạch.
3. `switch --yes`. Báo lại `git_sha`, model, thư mục bản ghi.
4. Trước khi huỷ máy thuê: `rollback --yes`, rồi huỷ instance (bước 7 README `secai-serving`).

## Kiểm chứng

```sh
scripts/dev.sh test tests/test_serving_repoint.py   # offline: docker/curl giả, .env giả
bash -n scripts/serving-repoint.sh
```

Test bao gồm: dry-run che giá trị, allow-list, ánh xạ `QWEN_*`/`LLM_*`, dòng `LLM_X=` rỗng, sao lưu/khôi phục đúng byte, rollback chỉ đảo biến serving, mode 0600, lock, ledger, tự hoàn tác khi health sai/pool không healthy/tín hiệu, rollback từ tiến trình khác bằng con trỏ, pool VM, và quét rò rỉ key trong output, argv của docker/curl và bản ghi.
