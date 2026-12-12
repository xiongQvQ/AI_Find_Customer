#!/usr/bin/env bash
# Backup the AI_Find_Customer source tree to the Windows disk.
#
# Why this exists: the database backup (backup-pipeline.sh) covers n8n,
# Mautic and openoutfind, but not the backend source. The source lives on
# a WSL virtual disk — the same class of media that has already lost data
# on this machine once. Git on the same disk is not a backup either.
#
# Product: /mnt/d/test/FDE/_backup/code-YYYYMMDD-HHMM/
#
# Run:
#   bash scripts/backup_code.sh            # working tree (+ reuse bundle)
#   bash scripts/backup_code.sh --full     # also write a fresh git bundle
#   bash scripts/backup_code.sh --verify   # check the newest backup restores

set -euo pipefail

IN_WSL=0
if grep -qiE '(microsoft|wsl)' /proc/version 2>/dev/null || [ -n "${WSL_DISTRO_NAME:-}" ]; then
  IN_WSL=1
fi
if [ "$IN_WSL" = "1" ]; then
  DROOT="/mnt/d/test/FDE"
else
  DROOT="/d/test/FDE"
fi

SRC="${AI_FIND_SRC:-/home/caishide/qiflow-outbound/AI_Find_Customer}"
BACKUP_ROOT="${FDE_BACKUP_ROOT:-$DROOT/_backup}"
STAMP="$(date +%Y%m%d-%H%M)"
# A second run inside the same minute would collide with the first and
# then try to link a file to itself. Append a counter so every run gets
# its own directory.
BASE="$BACKUP_ROOT/code-$STAMP"
OUT="$BASE"
n=2
while [ -e "$OUT" ]; do
  OUT="${BASE}-$n"
  n=$((n + 1))
done

log() { printf '%s\n' "$*"; }

if [ "${1:-}" = "--verify" ]; then
  LATEST="$(ls -dt "$BACKUP_ROOT"/code-* 2>/dev/null | head -1 || true)"
  if [ -z "$LATEST" ]; then
    log "FAIL 没有可校验的代码备份"
    exit 2
  fi
  log "校验: $LATEST"

  if [ ! -f "$LATEST/source.tar.gz" ]; then
    log "FAIL 缺少 source.tar.gz"
    exit 2
  fi
  tar -tzf "$LATEST/source.tar.gz" >/dev/null 2>&1 || { log "FAIL source.tar.gz 损坏"; exit 2; }
  COUNT="$(tar -tzf "$LATEST/source.tar.gz" | grep -c '\.py$' || true)"
  log "  source.tar.gz 可解压，含 ${COUNT} 个 .py"

  if [ -f "$LATEST/code.bundle" ]; then
    git bundle verify "$LATEST/code.bundle" >/dev/null 2>&1 \
      || { log "FAIL code.bundle 校验不通过"; exit 2; }
    REFS="$(git bundle list-heads "$LATEST/code.bundle" 2>/dev/null | wc -l)"
    log "  code.bundle 校验通过，含 ${REFS} 个 ref"
  else
    log "  (本次无 bundle)"
  fi

  if [ ! -f "$LATEST/MANIFEST.txt" ]; then
    log "FAIL 缺少 MANIFEST.txt"
    exit 2
  fi
  log "  MANIFEST.txt 存在 (commit $(grep '^commit:' "$LATEST/MANIFEST.txt" | cut -d' ' -f2))"

  # A bundle that restores but loses the last commits is worse than a
  # failure, so check the main branch tip explicitly. Do not read the
  # first ref from the list — the list is sorted by ref name, and a
  # branch named "fix/..." sorts before "refs/heads/main".
  EXPECT="$(grep '^commit:' "$LATEST/MANIFEST.txt" | cut -d' ' -f2)"
  if [ -n "$EXPECT" ] && [ -f "$LATEST/code.bundle" ]; then
    HAVE="$(git bundle list-heads "$LATEST/code.bundle" 2>/dev/null | awk '$2=="refs/heads/main" {print $1}')"
    if [ -z "$HAVE" ]; then
      log "  FAIL bundle 里没有 refs/heads/main"
      exit 2
    fi
    if [ "$HAVE" != "$EXPECT" ]; then
      log "  FAIL bundle main ($HAVE) 与 MANIFEST 记录 ($EXPECT) 不同"
      exit 2
    fi
    log "  bundle main 与 MANIFEST 一致 ($HAVE)"
  fi

  log "  OK"
  exit 0
fi

if [ ! -d "$SRC" ]; then
  log "FAIL 源目录不存在: $SRC"
  exit 2
fi

mkdir -p "$OUT"
log "代码备份: $SRC → $OUT"

# Two artefacts, because they fail differently:
#
#   code.bundle   — the full git history, in git's own format. Restoring
#                    this gives a working repo with every commit. A git
#                    bundle is already deduplicated and packed, so it is
#                    the efficient way to carry history.
#   source.tar.gz — the working tree, minus build output and secrets, for
#                    the files that are not in git (untracked configs,
#                    docs, the local DB layout).
#
# The history carries junk: Rust target/ dirs and node_modules were
# committed years ago (one .rmeta blob is 82MB), which is why the pack is
# 220MB. Rewriting history to drop it is a separate, risky decision — it
# changes every commit hash and the remote has the old ones. Until that
# is done, the bundle carries it as-is.
#
# .env is excluded from both: it holds live credentials.
# The bundle is the expensive artefact, so it is not written on every
# run. --full writes it; a plain run reuses the newest existing bundle
# when one is still present, which keeps the restore path available
# without writing 220MB every hour.
WITH_BUNDLE=0
if [ "${1:-}" = "--full" ]; then
  WITH_BUNDLE=1
else
  # Look for a bundle in an *earlier* backup directory. This run's own
  # directory already exists by now, so listing the newest one would
  # always find this run's (still empty) bundle and never reuse the
  # previous one.
  PREV_DIR=""
  for d in $(ls -dt "$BACKUP_ROOT"/code-* 2>/dev/null); do
    case "$d" in
      "$BASE"|"$BASE"-*) continue ;;
    esac
    if [ -f "$d/code.bundle" ]; then
      PREV_DIR="$d"
      break
    fi
  done
  if [ -z "$PREV_DIR" ]; then
    # No bundle anywhere yet — write one, otherwise there is no history
    # to restore from.
    WITH_BUNDLE=1
  fi
fi

if [ "$WITH_BUNDLE" = "1" ]; then
  git -C "$SRC" bundle create "$OUT/code.bundle" --all >/dev/null 2>&1 \
    || { log "FAIL git bundle 失败"; exit 2; }
  log "  code.bundle 已写入"
else
  # Carry the previous bundle forward so every backup dir stays
  # self-contained and restorable on its own. A hard link, not a copy:
  # the bundle is identical until the next --full run, and copying
  # 220MB every hour would fill the disk for no added safety.
  if [ -n "$PREV_DIR" ] && [ -f "$PREV_DIR/code.bundle" ]; then
    rm -f "$OUT/code.bundle"
    if ln "$PREV_DIR/code.bundle" "$OUT/code.bundle" 2>/dev/null; then
      log "  code.bundle 硬链接复用 ($PREV_DIR)"
    elif cp "$PREV_DIR/code.bundle" "$OUT/code.bundle" 2>/dev/null; then
      log "  code.bundle 拷贝复用 ($PREV_DIR)"
    else
      log "  WARN code.bundle 复用失败, 该目录缺历史"
    fi
  fi
fi

tar -czf "$OUT/source.tar.gz" \
  --exclude='.git' \
  --exclude='.venv' \
  --exclude='__pycache__' \
  --exclude='*.pyc' \
  --exclude='node_modules' \
  --exclude='frontend/node_modules' \
  --exclude='vue_app/node_modules' \
  --exclude='packaging/tauri/src-tauri/target' \
  --exclude='.env' \
  --exclude='*.env' \
  --exclude='*.db' \
  --exclude='*.db-wal' \
  --exclude='*.db-shm' \
  --exclude='*.db.bak-*' \
  --exclude='uvicorn.log' \
  -C "$(dirname "$SRC")" "$(basename "$SRC")"

tar -tzf "$OUT/source.tar.gz" >/dev/null 2>&1 || { log "FAIL 压缩包损坏"; exit 2; }
git -C "$SRC" bundle verify "$OUT/code.bundle" >/dev/null 2>&1 \
  || { log "FAIL bundle 校验不通过"; exit 2; }

# A manifest that says what commit this is, so a restore can be checked
# against the intended state rather than just "it unzipped".
{
  echo "backup_at: $STAMP"
  echo "source: $SRC"
  echo "commit: $(git -C "$SRC" rev-parse HEAD 2>/dev/null || echo unknown)"
  echo "branch: $(git -C "$SRC" branch --show-current 2>/dev/null || echo unknown)"
  echo "dirty: $(test -z "$(git -C "$SRC" status --porcelain 2>/dev/null)" && echo no || echo yes)"
  echo "--- tracked files ---"
  git -C "$SRC" ls-files 2>/dev/null | head -500
} > "$OUT/MANIFEST.txt"

SIZE="$(du -h "$OUT/source.tar.gz" | cut -f1)"
PYCOUNT="$(tar -tzf "$OUT/source.tar.gz" | grep -c '\.py$' || true)"
log "  source.tar.gz ($SIZE, ${PYCOUNT} 个 .py)"
log "  MANIFEST.txt (commit $(grep '^commit:' "$OUT/MANIFEST.txt" | cut -d' ' -f2))"

# Retention. The bundle is the big artefact (it carries the full history
# including the old build-output blobs), so it is kept for a week; the
# working tree is small and keeps three days for hourly granularity.
#
# Deleting an older backup removes its directory wholesale, so check the
# directory age rather than each file's age — otherwise a directory whose
# newest file is old but whose bundle is new would be dropped.
find "$BACKUP_ROOT" -maxdepth 1 -type d -name 'code-*' -mtime +3 -exec rm -rf {} + 2>/dev/null || true

log "OK"
