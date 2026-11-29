#!/usr/bin/env bash
# Chuyển exploit-v2 prod từ 25 container pentestcode* sang 2 VM × 12 slot (deploy/ev2-vm/compose.yml).
#
#   scripts/ev2-vm-switch.sh up <sha> [--force]        # build image VM từ <sha> trên origin/main, chạy 2 VM, chờ 24 slot
#   scripts/ev2-vm-switch.sh switch --yes [--force]    # gateway → pool VM (sao lưu, patch, recreate, tự hoàn tác)
#   scripts/ev2-vm-switch.sh rollback --yes [--force]  # gateway → pool cũ (bật lại pentestcode* nếu đã retire)
#   scripts/ev2-vm-switch.sh retire --yes [--force]    # compose stop 25 service pentestcode* (không rm/down)
#
# --force bỏ qua chốt chặn ledger (exploit-v2 đang chạy trong 30 phút qua). Lock chung với release-prod.sh.
# Runbook: docs/operations/ev2-vm.md. Không bao giờ in mật khẩu: nó chỉ nằm trong .env và env container.
set -euo pipefail
umask 077

MODE=${1:-}; shift || true
YES=0; FORCE=0; ARGS=()
for a in "$@"; do case "$a" in --yes) YES=1 ;; --force) FORCE=1 ;; *) ARGS+=("$a") ;; esac; done

HERE=$(cd "$(dirname "$0")" && pwd)
PATCH=$HERE/ev2_vm_patch.py
DOCKER_DIR=${SECAI_DOCKER_DIR:-/home/ict/AIEngines/secai/secai-docker}
COMPOSE=$DOCKER_DIR/docker-compose.yml
ENVF=$DOCKER_DIR/.env
VM_DIR=$DOCKER_DIR/ev2-vm
VM_COMPOSE=$VM_DIR/compose.yml
RELEASES=${SECAI_RELEASES_DIR:-$HOME/secai-releases}
STATE_DIR=$RELEASES/ev2-vm
STATE=$STATE_DIR/state.env
TODAY=$(date +%Y%m%d)
GW=secai-docker-gateway
OLD_SVCS=(pentestcode); for i in $(seq 1 24); do OLD_SVCS+=("pentestcode-$i"); done

die() { echo "ev2-vm-switch: $*" >&2; exit 1; }
log() { echo ">> $*" >&2; }
usage() { die "usage: $0 up <sha> [--force] | switch --yes [--force] | rollback --yes [--force] | retire --yes [--force]"; }
need_yes() { [ "$YES" = 1 ] || die "cần --yes để thực hiện"; }
priv() { local f; for f in "$@"; do : > "$f"; chmod 600 "$f"; done; }
patch() { python3 -I "$PATCH" "$@" >&2; }

load_state() {
    VM_IMAGE=""; SOURCE_SHA=""; MODE_NOW=old; RETIRED=0
    if [ -f "$STATE" ]; then
        VM_IMAGE=$(sed -n 's/^VM_IMAGE=//p' "$STATE"); SOURCE_SHA=$(sed -n 's/^SOURCE_SHA=//p' "$STATE")
        MODE_NOW=$(sed -n 's/^MODE=//p' "$STATE"); RETIRED=$(sed -n 's/^RETIRED=//p' "$STATE")
    fi
}
save_state() {
    mkdir -p "$STATE_DIR"; chmod 700 "$STATE_DIR"; priv "$STATE"
    printf 'VM_IMAGE=%s\nSOURCE_SHA=%s\nMODE=%s\nRETIRED=%s\n' "$VM_IMAGE" "$SOURCE_SHA" "$MODE_NOW" "$RETIRED" > "$STATE"
}
take_lock() {
    mkdir -p "$RELEASES"
    exec 8>"$RELEASES/gateway-deploy.lock"
    flock -n 8 || die "đang có release khác giữ lock $RELEASES/gateway-deploy.lock"
}

# Ruling 2: exploit_v2_http trong 1800 s qua chưa có exploit_v2_final cùng run_id = đang chạy. Lỗi = từ chối.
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

# Pool gateway đang dùng thật (Settings + _parse_pool), mount home VM, nhóm 10100. Gói secai_gateway và
# secai_gateway.poc được thay bằng module rỗng: __init__ thật dựng cả app (DB, runner) chỉ để đọc pool.
POOL_PY='import importlib.util,os,sys,types
from urllib.parse import urlparse
r=importlib.util.find_spec("secai_gateway").submodule_search_locations[0]
for n,d in (("secai_gateway",r),("secai_gateway.poc",os.path.join(r,"poc"))):
    m=types.ModuleType(n); m.__path__=[d]; sys.modules[n]=m
from secai_gateway.config import get_settings
from secai_gateway.poc.ias_pool import _parse_pool
s=get_settings(); p=_parse_pool(s.ias_server_pool,s.ias_server_url)
print("n=%d hosts=%s mounts=%d gid=%d"%(len(p),",".join(sorted({urlparse(x["url"]).hostname for x in p})),all(os.path.isdir(d) for d in ("/ias-pool-home-a","/ias-pool-home-b")),10100 in os.getgroups()))'
pool_line() { docker exec "$GW" python -c "$POOL_PY"; }
VM_POOL="n=24 hosts=vm-a,vm-b mounts=1 gid=1"

health_sha() {
    curl -fsS -m 5 http://127.0.0.1:8131/health 2>/dev/null \
        | python3 -c 'import json,sys; print(json.load(sys.stdin).get("git_sha") or "")' 2>/dev/null || true
}
wait_health() { for _ in $(seq 1 45); do [ "$(health_sha)" = "$1" ] && return 0; sleep 2; done; return 1; }
recreate_gw() { (cd "$DOCKER_DIR" && docker compose -f "$COMPOSE" up -d --no-deps --no-build gateway); }

# Mật khẩu chỉ được shell TRONG container mở rộng (nháy đơn): không qua argv của host.
PROBE='p=$1; u="http://127.0.0.1:$p/global/health"
a=$(curl -s -o /dev/null -m 5 -w "%{http_code}" -u "ias:$OPENCODE_SERVER_PASSWORD" "$u")
n=$(curl -s -o /dev/null -m 5 -w "%{http_code}" "$u")
[ "$a" = 200 ] && [ "$n" = 401 ]'
probe_slots() {  # số lần thử tối đa (chung cho 24 slot, cách 2 s)
    local left=$1 vm base p
    for vm in a:5101 b:5201; do
        base=${vm#*:}
        for p in $(seq "$base" $((base + 11))); do
            until docker exec "secai-ev2-vm-${vm%%:*}" sh -c "$PROBE" sh "$p" >/dev/null 2>&1; do
                left=$((left - 1)); [ "$left" -gt 0 ] || die "slot secai-ev2-vm-${vm%%:*}:$p chưa đạt (cần 200 có auth, 401 không auth)"
                sleep 2
            done
        done
    done
}

backup() {  # tag → ENV_BAK, COMPOSE_BAK (600) trong ev2-vm-<ngày> (700)
    BK=$RELEASES/ev2-vm-$TODAY; mkdir -p "$BK"; chmod 700 "$BK"
    local t; t=$1-$(date +%H%M%S)
    ENV_BAK=$BK/env-$t.bak; COMPOSE_BAK=$BK/docker-compose-$t.yml.bak
    install -m 600 "$ENVF" "$ENV_BAK"; install -m 600 "$COMPOSE" "$COMPOSE_BAK"
    log "sao lưu: $ENV_BAK, $COMPOSE_BAK"
}
restore() {  # cp vào file có sẵn: giữ mode + inode của file prod
    cp --preserve=timestamps "$ENV_BAK" "$ENVF"; cp --preserve=timestamps "$COMPOSE_BAK" "$COMPOSE"
}

old_healthy() {
    local names=() s
    for s in "${OLD_SVCS[@]}"; do names+=("secai-docker-$s"); done
    for _ in $(seq 1 90); do
        [ "$(docker inspect --format '{{.State.Health.Status}}' "${names[@]}" 2>/dev/null | grep -cx healthy)" = "${#names[@]}" ] && return 0
        sleep 2
    done; return 1
}

case "$MODE" in
up)
    sha=${ARGS[0]:-}; [[ "$sha" =~ ^[0-9a-f]{7,40}$ ]] || usage
    REPO=${SECAI_REPO:-$(git -C "$HERE" worktree list --porcelain | sed -n '1s/^worktree //p')}
    git -C "$REPO" fetch -q origin
    full=$(git -C "$REPO" rev-parse --verify -q "$sha^{commit}") || die "không thấy commit $sha"
    git -C "$REPO" merge-base --is-ancestor "$full" origin/main || die "$sha không nằm trên origin/main; chỉ build commit đã merge"
    log "build image VM từ $full"
    tag=$("$REPO/stack/images/pentestcode-vm/build.sh" "$full" | tail -1) || die "build image VM lỗi"
    [[ "$tag" =~ ^secai-pentestcode-vm:${full:0:8}-[0-9]{8}$ ]] || die "build.sh trả tag lạ"
    take_lock
    load_state
    [ "$MODE_NOW" != vm ] || ledger_guard  # recreate VM đang phục vụ cắt mọi phiên exploit-v2
    mkdir -p "$VM_DIR"
    git -C "$REPO" show "$full:deploy/ev2-vm/compose.yml" > "$VM_COMPOSE"
    echo "$full" > "$VM_DIR/SOURCE_SHA"
    if ! grep -q '^IAS_SERVER_PASSWORD=.' "$ENVF"; then backup up; patch ensure-password "$ENVF"; fi
    VM_IMAGE=$tag docker compose -p secai-ev2-vm --env-file "$ENVF" -f "$VM_COMPOSE" up -d
    VM_IMAGE=$tag; SOURCE_SHA=$full; save_state
    log "chờ 24 slot (≤ 180 s)"
    probe_slots 90
    echo "up OK: $tag (MODE=$MODE_NOW; bước tiếp: switch --yes)"
    ;;
switch)
    need_yes; load_state
    [ -n "$VM_IMAGE" ] || die "chưa chạy up <sha> (không có VM_IMAGE trong $STATE)"
    [ "$MODE_NOW" != vm ] || die "đã ở MODE=vm"
    take_lock
    ledger_guard
    sha0=$(health_sha); [ -n "$sha0" ] || die "/health :8131 không trả git_sha; không đổi gì"
    pool0=$(pool_line) || die "không đọc được pool hiện tại của gateway"
    probe_slots 3
    backup switch
    mkdir -p "$STATE_DIR"; chmod 700 "$STATE_DIR"; priv "$STATE_DIR/pool-before.txt"; echo "$pool0" > "$STATE_DIR/pool-before.txt"
    revert() {
        log "LỖI sau khi đổi → hoàn tác .env + compose từ bản sao lưu, recreate gateway"
        restore; recreate_gw || true
        wait_health "$sha0" || log "CẢNH BÁO: /health vẫn sai sau hoàn tác, xem log gateway"
        die "switch thất bại, đã hoàn tác (sao lưu: $BK)"
    }
    { patch env-apply "$ENVF" && patch compose-apply "$COMPOSE"; } || revert
    recreate_gw || revert
    wait_health "$sha0" || revert
    got=$(pool_line) || revert
    [ "$got" = "$VM_POOL" ] || { log "pool gateway: $got (cần $VM_POOL)"; revert; }
    MODE_NOW=vm; save_state
    echo "switch OK: gateway dùng 24 slot VM ($VM_IMAGE), git_sha $sha0. Rollback: $0 rollback --yes"
    ;;
rollback)
    need_yes; load_state
    [ "$MODE_NOW" = vm ] || die "rollback chỉ khi MODE=vm (đang MODE=$MODE_NOW)"
    take_lock
    ledger_guard
    if [ "$RETIRED" = 1 ]; then
        log "bật lại 25 service pentestcode* cũ, chờ healthy (≤ 180 s)"
        (cd "$DOCKER_DIR" && docker compose -f "$COMPOSE" start "${OLD_SVCS[@]}")
        old_healthy || die "pentestcode* cũ chưa healthy sau 180 s; gateway vẫn dùng VM, chưa đổi gì"
        RETIRED=0; save_state
    fi
    sha0=$(health_sha); [ -n "$sha0" ] || die "/health :8131 không trả git_sha; không đổi gì"
    backup rollback
    patch env-revert "$ENVF"; patch compose-revert "$COMPOSE"
    recreate_gw || die "recreate gateway lỗi (sao lưu trước rollback: $BK)"
    wait_health "$sha0" || die "/health sai sau rollback (sao lưu: $BK)"
    got=$(pool_line) || die "không đọc được pool gateway sau rollback"
    want=$(cat "$STATE_DIR/pool-before.txt" 2>/dev/null || true)
    [ "$got" = "$want" ] || die "pool gateway sau rollback: $got (trước switch: $want)"
    MODE_NOW=old; save_state
    echo "rollback OK: gateway về pool cũ ($got), git_sha $sha0. VM vẫn chạy, không dùng."
    ;;
retire)
    need_yes; load_state
    [ "$MODE_NOW" = vm ] || die "retire chỉ khi MODE=vm (đang MODE=$MODE_NOW)"
    [ "$RETIRED" = 0 ] || { echo "đã retire từ trước"; exit 0; }
    take_lock
    ledger_guard
    (cd "$DOCKER_DIR" && docker compose -f "$COMPOSE" stop "${OLD_SVCS[@]}")
    RETIRED=1; save_state
    echo "retire OK: 25 service pentestcode* đã stop (container + volume còn nguyên). Rollback ≤ 180 s."
    ;;
*) usage ;;
esac
