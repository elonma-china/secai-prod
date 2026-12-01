#!/usr/bin/env bash
# Trỏ gateway prod (secai-docker) sang máy serving thuê (LLM + embedding + rerank), có hoàn tác.
#
#   scripts/serving-repoint.sh switch --env-file <serving.env> --dry-run   # kiểm + probe + diff TÊN biến, không đổi gì
#   scripts/serving-repoint.sh switch --env-file <serving.env> --yes [--force]
#   scripts/serving-repoint.sh rollback --dry-run | --yes [--force]      # biến serving về như trước lần switch gần nhất
#   scripts/serving-repoint.sh status
#
# --force bỏ qua chốt chặn ledger exploit-v2 (phiên đang chạy sẽ đứt khi recreate pool).
# Lock chung với release-prod.sh / ev2-vm-switch.sh. Runbook: docs/operations/serving-repoint.md.
# Không bao giờ in giá trị key: key chỉ đi qua file (.env, bản sao lưu 0600) và stdin của curl (-K -).
set -euo pipefail
umask 077

MODE=${1:-}; shift || true
YES=0; FORCE=0; DRY=0; ENV_IN=""
while [ $# -gt 0 ]; do
    case "$1" in
    --yes) YES=1 ;; --force) FORCE=1 ;; --dry-run) DRY=1 ;;
    --env-file) ENV_IN=${2:-}; shift ;;
    --env-file=*) ENV_IN=${1#--env-file=} ;;
    *) echo "serving-repoint: tham số lạ: $1" >&2; exit 2 ;;
    esac
    shift
done

HERE=$(cd "$(dirname "$0")" && pwd)
HELPER=$HERE/serving_repoint_env.py
DOCKER_DIR=${SECAI_DOCKER_DIR:-/home/ict/AIEngines/secai/secai-docker}
COMPOSE=$DOCKER_DIR/docker-compose.yml
ENVF=$DOCKER_DIR/.env
VM_COMPOSE=$DOCKER_DIR/ev2-vm/compose.yml
RELEASES=${SECAI_RELEASES_DIR:-$HOME/secai-releases}
POINTER=$RELEASES/serving-repoint.bak
HEALTH_URL=${GATEWAY_HEALTH_URL:-http://127.0.0.1:8131/health}
HEALTH_TRIES=$(( ${SERVING_REPOINT_HEALTH_TIMEOUT:-180} / 3 ))
POOL_TRIES=$(( ${SERVING_REPOINT_POOL_TIMEOUT:-180} / 3 ))
VERSIONS_PY=${SERVING_REPOINT_VERSIONS_PY-$HERE/versions.py}
GW=secai-docker-gateway
PROJECT=secai-docker
POOL_RE='^(pentestcode(-[0-9]+)?|vm-[a-z0-9]+)$'

# `|| true`: stderr có thể đã chết (tty HUP); lỗi ghi không được làm set -e cắt ngang hoàn tác.
die() { echo "serving-repoint: $*" >&2 || true; exit 1; }
log() { echo ">> $*" >&2 || true; }
usage() { die "usage: $0 switch --env-file <serving.env> (--dry-run | --yes [--force]) | rollback (--dry-run | --yes [--force]) | status"; }
need_yes() { [ "$YES" = 1 ] || die "cần --yes để đổi prod (hoặc --dry-run để xem trước)"; }
helper() { python3 -I "$HELPER" "$@"; }
dc() { (cd "$DOCKER_DIR" && docker compose -f "$COMPOSE" "$@"); }

take_lock() {
    mkdir -p "$RELEASES"
    exec 8>"$RELEASES/gateway-deploy.lock"
    flock -n 8 || die "đang có release khác giữ lock $RELEASES/gateway-deploy.lock"
}

# Gateway đang chạy phải thuộc compose project secai-docker, đúng file compose này.
check_project() {
    local got
    got=$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project"}}|{{index .Config.Labels "com.docker.compose.project.config_files"}}' "$GW" 2>/dev/null) \
        || die "không inspect được $GW; không đổi gì"
    [ "${got%%|*}" = "$PROJECT" ] || die "$GW thuộc compose project '${got%%|*}', không phải $PROJECT; từ chối"
    [ "${got#*|}" = "$COMPOSE" ] || die "$GW dựng từ '${got#*|}', không phải $COMPOSE; từ chối"
}

LEDGER_PY='import os,sqlite3,time
c=sqlite3.connect("file:"+os.environ["GATEWAY_DB_PATH"]+"?mode=ro",uri=True)
print(c.execute("select count(distinct a.run_id) from tool_audit a where a.tool_name=? and a.created_at>=? and not exists (select 1 from tool_audit b where b.run_id=a.run_id and b.tool_name=?)",("exploit_v2_http",int(time.time())-1800,"exploit_v2_final")).fetchone()[0])'
ledger_guard() {
    if [ "$FORCE" = 1 ]; then log "--force: bỏ qua chốt chặn ledger exploit-v2"; return 0; fi
    local n
    n=$(docker exec "$GW" python -c "$LEDGER_PY" 2>/dev/null) || die "không đọc được ledger exploit-v2 (từ chối; --force nếu chắc không có phiên chạy)"
    [[ "$n" =~ ^[0-9]+$ ]] || die "ledger exploit-v2 trả kết quả lạ (từ chối)"
    [ "$n" = 0 ] || die "$n phiên exploit-v2 đang chạy (30 phút qua); chờ xong hoặc --force"
}

# Pool exploit cần nhận QWEN_* mới: service pentestcode*/vm-* của compose prod ĐANG CHẠY (service đã stop,
# vd. pentestcode* đã retire, không bị bật lại), cộng pool VM project secai-ev2-vm nếu đang chạy.
detect_pool() {
    local all running
    all=$(dc config --services) || die "docker compose config --services lỗi; không đổi gì"
    running=$(dc ps --services --filter status=running) || die "docker compose ps lỗi; không đổi gì"
    POOL_SVCS=()
    local s
    while read -r s; do
        [ -n "$s" ] || continue
        if grep -qFx -- "$s" <<<"$running"; then POOL_SVCS+=("$s"); else log "bỏ qua $s (không chạy)"; fi
    done < <(grep -E "$POOL_RE" <<<"$all" || true)
    VM_IMAGE=""
    local vms
    vms=$(docker ps --filter "label=com.docker.compose.project=secai-ev2-vm" --format '{{.Names}}' | sort) || die "docker ps lỗi"
    if [ -n "$vms" ]; then
        [ -f "$VM_COMPOSE" ] || die "pool VM đang chạy nhưng thiếu $VM_COMPOSE; không đổi gì"
        local imgs
        imgs=$(docker inspect --format '{{.Config.Image}}' $vms | sort -u) || die "không inspect được pool VM"
        [ "$(wc -l <<<"$imgs")" = 1 ] || die "các container pool VM chạy image khác nhau; xử lý bằng ev2-vm-switch.sh trước"
        VM_IMAGE=$imgs
        VM_NAMES=$vms
    fi
    log "pool exploit sẽ recreate: ${POOL_SVCS[*]:-(không có)}${VM_IMAGE:+ + secai-ev2-vm ($VM_IMAGE)}"
}

recreate() {
    dc up -d --no-deps --no-build gateway "${POOL_SVCS[@]}" || return 1
    if [ -n "$VM_IMAGE" ]; then
        (cd "$DOCKER_DIR" && VM_IMAGE=$VM_IMAGE docker compose -p secai-ev2-vm --env-file "$ENVF" -f "$VM_COMPOSE" up -d --no-build) || return 1
    fi
}

health_json() { curl -fsS -m 10 "$HEALTH_URL" 2>/dev/null; }
health_sha() { health_json | python3 -I -c 'import json,sys; print(json.load(sys.stdin).get("git_sha") or "")' 2>/dev/null || true; }
wait_sha() { for _ in $(seq 1 "$HEALTH_TRIES"); do [ "$(health_sha)" = "$1" ] && return 0; sleep 3; done; return 1; }
# Chờ /health: đúng git_sha, llm/qwen true, embedding/reranker ok, đúng model + endpoint của file input.
wait_verified() {
    local h why=""
    for _ in $(seq 1 "$HEALTH_TRIES"); do
        if h=$(health_json) && why=$(helper verify-health "$ENV_IN" "$1" <<<"$h" 2>&1); then log "$why"; return 0; fi
        sleep 3
    done
    log "/health chưa đạt sau ${SERVING_REPOINT_HEALTH_TIMEOUT:-180} s: ${why:-không trả lời}"
    return 1
}
wait_pool() {
    local ids=() n ok
    [ ${#POOL_SVCS[@]} -gt 0 ] && mapfile -t ids < <(dc ps -q "${POOL_SVCS[@]}")
    [ -n "$VM_IMAGE" ] && mapfile -t -O "${#ids[@]}" ids <<<"$VM_NAMES"
    n=${#ids[@]}; [ "$n" -gt 0 ] || return 0
    for _ in $(seq 1 "$POOL_TRIES"); do
        ok=$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "${ids[@]}" 2>/dev/null | grep -cxE 'healthy|running' || true)
        [ "$ok" = "$n" ] && { log "pool exploit: $n/$n container healthy"; return 0; }
        sleep 3
    done
    log "pool exploit: ${ok:-0}/$n container healthy sau ${SERVING_REPOINT_POOL_TIMEOUT:-180} s"
    return 1
}

# Probe từ HOST bằng đúng URL/model/key của file input; key đi qua stdin (-K -), không qua argv.
probe() {
    local role body
    for role in llm embedding reranker; do
        body=$(helper curl-config "$ENV_IN" "$role" | curl -fsS -m 20 -K -) || die "$role: endpoint mới không trả lời probe từ host; không đổi gì"
        helper check "$ENV_IN" "$role" <<<"$body" >&2 || die "$role: probe sai; không đổi gì"
    done
    log "LƯU Ý: probe chạy từ HOST. Gateway/pentestcode/VM gọi từ trong container: URL phải tới được từ container"
    log "       (tunnel SSH phải bind IP docker0, vd. 172.17.0.1, hoặc IP LAN; không dùng 127.0.0.1). /health sau recreate kiểm lại từ gateway."
}

new_record_dir() {  # $1 = hậu tố; thư mục 700, không trùng
    local base i=0
    base=$RELEASES/serving-repoint-$(date +%Y%m%d-%H%M%S)$1
    REC=$base
    mkdir -p "$RELEASES"
    until mkdir "$REC" 2>/dev/null; do i=$((i + 1)); REC=$base.$i; done
    chmod 700 "$REC"
}
save_health() {  # $1 = tên file; JSON /health đã che mọi giá trị bí mật trong các env đã biết
    local h; h=$(health_json || true); [ -n "$h" ] || h='{}'
    helper redact "$ENVF" ${ENV_IN:+"$ENV_IN"} ${BAK:+"$BAK"} <<<"$h" > "$REC/$1" || true
}
write_pointer() {  # ghi nguyên tử, 600
    local tmp=$POINTER.tmp.$$
    printf '%s\n' "$1" > "$tmp" && chmod 600 "$tmp" && mv -f "$tmp" "$POINTER"
}
record_versions() {  # $1 = release|rollback, $2 = note; lỗi chỉ cảnh báo
    [ -n "$VERSIONS_PY" ] && [ -f "$VERSIONS_PY" ] || return 0
    local img; img=$(docker inspect --format '{{.Config.Image}}' "$GW" 2>/dev/null || true)
    [ -n "$img" ] || { log "cảnh báo: không đọc được image gateway, bỏ qua sổ phiên bản"; return 0; }
    SECAI_RELEASES_DIR="$RELEASES" timeout 60 python3 -I "$VERSIONS_PY" record --service gateway --action "$1" \
        --from "$img" --to "$img" --release-dir "$REC" --note "$2" >/dev/null 2>&1 \
        || log "cảnh báo: không ghi được sổ phiên bản (versions.py record)"
}
write_record() {  # $1 = hành động, $2 = kết quả; không có giá trị key
    {
        echo "# serving-repoint $1 ($(date -Iseconds))"
        echo
        echo "- người chạy: ${USER:-?}; kết quả: $2"
        echo "- git_sha gateway: ${sha0:-?}"
        echo "- .env: $ENVF; sao lưu: ${BAK:-?}"
        [ -n "${ENV_IN:-}" ] && echo "- file input: $ENV_IN"
        echo "- pool recreate: ${POOL_SVCS[*]:-(không có)}${VM_IMAGE:+ + secai-ev2-vm ($VM_IMAGE)}"
        echo "- serving trước: $(helper summary "$BAK" 2>/dev/null || echo ?)"
        echo "- serving sau: $(helper summary "$ENVF" 2>/dev/null || echo ?)"
        echo
        echo "Biến đổi (giá trị che):"
        echo '```'
        helper diff "$BAK" "$ENVF" 2>/dev/null || true
        echo '```'
        echo
        echo "Rollback: scripts/serving-repoint.sh rollback --yes (con trỏ: $POINTER)"
    } > "$REC/RECORD.md"
}

restore_env() {  # cp vào file có sẵn: giữ inode + mode 600 của .env prod
    cp --preserve=timestamps "$1" "$ENVF" && chmod 600 "$ENVF"
}
# Hoàn tác giữa chừng: .env về $UNDO, recreate cùng tập service, chờ /health đúng git_sha.
revert() {
    trap '' INT TERM HUP PIPE
    local rl=$REC/revert.log
    log "LỖI sau khi đổi → hoàn tác .env từ $UNDO, recreate gateway + pool (chi tiết: $rl)"
    restore_env "$UNDO" 2>>"$rl" || die "restore .env lỗi; sao lưu ở $UNDO"
    [ -n "${PREV_POINTER+x}" ] && { if [ -n "$PREV_POINTER" ]; then write_pointer "$PREV_POINTER"; else rm -f "$POINTER"; fi; } 2>>"$rl"
    recreate >>"$rl" 2>&1 || true
    wait_sha "$sha0" || log "CẢNH BÁO: /health chưa về git_sha $sha0 sau hoàn tác, xem log gateway"
    echo "$MODE thất bại, đã hoàn tác ($(date -Iseconds))" >> "$REC/RESULT" 2>/dev/null || true
    die "$MODE thất bại, đã hoàn tác .env (bản ghi: $REC)"
}

case "$MODE" in
switch)
    [ -n "$ENV_IN" ] || usage
    [ -f "$ENV_IN" ] || die "không thấy file input $ENV_IN"
    ENV_IN=$(cd "$(dirname "$ENV_IN")" && pwd)/$(basename "$ENV_IN")
    [ $(( 0$(stat -c %a "$ENV_IN") & 077 )) = 0 ] || log "cảnh báo: $ENV_IN đọc được bởi group/other (chứa key); nên chmod 600"
    [ -f "$ENVF" ] || die "không thấy $ENVF"
    log "kế hoạch đổi $ENVF (chỉ tên biến):"
    helper plan "$ENVF" "$ENV_IN" >&2 || die "file input không hợp lệ; không đổi gì"
    check_project
    detect_pool
    probe
    if [ "$DRY" = 1 ]; then echo "dry-run: không đổi gì"; exit 0; fi
    need_yes
    take_lock
    ledger_guard
    sha0=$(health_sha); [ -n "$sha0" ] || die "/health không trả git_sha; không đổi gì"
    new_record_dir ""
    save_health health-before.json
    BAK=$REC/env.bak; install -m 600 "$ENVF" "$BAK"; UNDO=$BAK
    PREV_POINTER=$(cat "$POINTER" 2>/dev/null || true)
    write_pointer "$BAK"
    log "sao lưu .env: $BAK (con trỏ rollback: $POINTER)"
    trap revert INT TERM HUP
    helper apply "$ENVF" "$ENV_IN" >&2 || revert
    recreate || revert
    wait_verified "$sha0" || revert
    wait_pool || revert
    trap - INT TERM HUP
    save_health health-after.json
    write_record switch OK
    record_versions release "serving-repoint switch: $(helper summary "$ENVF")"
    echo "switch OK: gateway dùng serving mới, git_sha $sha0. Bản ghi: $REC. Rollback: $0 rollback --yes"
    ;;
rollback)
    [ -z "$ENV_IN" ] || usage
    [ -f "$POINTER" ] || die "không có $POINTER (chưa switch nào thành công, hoặc đã rollback)"
    BAK=$(head -n1 "$POINTER")
    case "$BAK" in "$RELEASES"/serving-repoint-*/env.bak) ;; *) die "con trỏ $POINTER trỏ ngoài $RELEASES/serving-repoint-*/env.bak; từ chối" ;; esac
    [ -f "$BAK" ] && [ -s "$BAK" ] || die "bản sao lưu $BAK không còn hoặc rỗng"
    log "rollback biến serving trong .env về $BAK; biến đổi (chỉ tên):"
    helper restore-keys --plan "$ENVF" "$BAK" >&2 || die "không lập được kế hoạch rollback; không đổi gì"
    check_project
    detect_pool
    if [ "$DRY" = 1 ]; then echo "dry-run: không đổi gì"; exit 0; fi
    need_yes
    take_lock
    ledger_guard
    sha0=$(health_sha)
    [ -n "$sha0" ] || log "cảnh báo: /health không trả git_sha; sau rollback chỉ chờ /health trả lời"
    new_record_dir "-rollback"
    save_health health-before.json
    UNDO=$REC/env.before-rollback; install -m 600 "$ENVF" "$UNDO"
    trap revert INT TERM HUP
    helper restore-keys "$ENVF" "$BAK" >&2 || revert
    recreate || revert
    if [ -n "$sha0" ]; then wait_sha "$sha0" || revert
    else for _ in $(seq 1 "$HEALTH_TRIES"); do [ -n "$(health_sha)" ] && break; sleep 3; done; [ -n "$(health_sha)" ] || revert
    fi
    trap - INT TERM HUP
    # Serving cũ có thể đã tắt (máy thuê đã huỷ): rollback không đòi llm=true, chỉ báo.
    wait_pool || log "CẢNH BÁO: pool exploit chưa healthy hết; kiểm docker compose ps"
    save_health health-after.json
    write_record rollback OK
    mv -f "$POINTER" "$REC/pointer.used"
    record_versions rollback "serving-repoint rollback: $(helper summary "$ENVF")"
    echo "rollback OK: biến serving về $BAK, gateway git_sha ${sha0:-?}. .env trước rollback: $UNDO. Bản ghi: $REC"
    ;;
status)
    echo "== $ENVF (key chỉ hiện đã đặt/rỗng)"
    helper status "$ENVF" || true
    echo "== con trỏ rollback: $(cat "$POINTER" 2>/dev/null || echo '(không có)')"
    last=$(ls -1d "$RELEASES"/serving-repoint-*/ 2>/dev/null | sort | tail -n1 || true)
    echo "== bản ghi gần nhất: ${last:-(không có)}"
    if exec 9>>"$RELEASES/gateway-deploy.lock" 2>/dev/null && flock -n 9; then echo "== lock: rảnh"; flock -u 9; else echo "== lock: ĐANG BỊ GIỮ"; fi
    echo "== /health"
    health_json | python3 -I -c '
import json, sys
h = json.load(sys.stdin)
print("  git_sha=%s status=%s llm=%s qwen=%s" % (h.get("git_sha"), h.get("status"), h.get("llm"), h.get("qwen")))
for role, row in (h.get("serving") or {}).items():
    print("  %s: ok=%s model=%s endpoint=%s" % (role, row.get("ok"), row.get("model"), row.get("endpoint")))
' 2>/dev/null || echo "  (không trả lời)"
    ;;
*) usage ;;
esac
