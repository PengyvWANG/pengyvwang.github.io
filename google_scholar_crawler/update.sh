#!/usr/bin/env bash
#
# 更新主页引用数徽章。
#
# 为什么不走 GitHub Actions：Google Scholar 封锁了 GitHub Actions 的出口 IP，
# 托管 runner 上每次跑都会挂到超时（2026-12-09 至 12-15 期间全部失败，徽章
# 停在 276 不动）。住宅 IP 抓同样的数据只要 5 秒，所以改为本地手动跑。
#
# 用法：每周跑一次即可
#     ./google_scholar_crawler/update.sh
#
# 做的事：
#   1. 准备 Python 环境（首次约 1 分钟，之后秒开）
#   2. 抓 Google Scholar
#   3. 提交到 google-scholar-stats 分支（数字没变就跳过，不产生空提交）
#   4. 清除 jsDelivr 缓存，让徽章立刻刷新

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CRAWLER_DIR="$REPO_DIR/google_scholar_crawler"
VENV="$HOME/.gs-crawler-venv"
BRANCH="google-scholar-stats"

cd "$REPO_DIR"

# --- 1. Python 环境 -----------------------------------------------------------
# 放在工作区外，避免被 git clean 删掉。venv 坏了（通常是 Xcode Command Line
# Tools 升级后）才重建。
if [ ! -x "$VENV/bin/python" ] || ! "$VENV/bin/python" -c "import scholarly, httpx" >/dev/null 2>&1; then
  echo "==> 准备 Python 环境（首次较慢）"
  rm -rf "$VENV"
  /usr/bin/python3 -m venv "$VENV"
fi
"$VENV/bin/python" -m pip install --quiet --upgrade pip setuptools
"$VENV/bin/python" -m pip install --quiet -r "$CRAWLER_DIR/requirements.txt"

# --- 2. 抓取 ------------------------------------------------------------------
echo "==> 抓取 Google Scholar"
( cd "$CRAWLER_DIR" && "$VENV/bin/python" main.py )

# --- 3. 提交到数据分支 --------------------------------------------------------
# 用临时 worktree，不动当前分支和工作区。
echo "==> 写入 $BRANCH"
git fetch --quiet origin "$BRANCH"

TMP_WT="$(mktemp -d)"
cleanup() { git worktree remove --force "$TMP_WT" >/dev/null 2>&1 || true; }
trap cleanup EXIT

git worktree add --quiet --detach "$TMP_WT" FETCH_HEAD
cp "$CRAWLER_DIR/results/gs_data.json" \
   "$CRAWLER_DIR/results/gs_data_shieldsio.json" "$TMP_WT/"

# 仓库没有配置 user.name/user.email，提交时显式给上（沿用历史提交身份）。
git -C "$TMP_WT" add gs_data.json gs_data_shieldsio.json

# 只看徽章文件：它只含引用数，不含时间戳。gs_data.json 每次都有新的
# `updated` 字段，拿它比较会导致每次都推一个无意义的提交。
if git -C "$TMP_WT" diff --cached --quiet -- gs_data_shieldsio.json; then
  echo "    引用数没有变化，无需推送"
  exit 0
fi

git -C "$TMP_WT" \
  -c user.name="PengyuWang" \
  -c user.email="107847507+PengyvWANG@users.noreply.github.com" \
  commit --quiet -m "Updated Citation Data"
git -C "$TMP_WT" push --quiet origin "HEAD:$BRANCH" --force
echo "    已推送"

# --- 4. 刷 CDN ---------------------------------------------------------------
# jsDelivr 对分支 URL 的边缘缓存是 12 小时（s-maxage=43200），不清的话徽章
# 要等缓存过期才更新。
echo "==> 清除 jsDelivr 缓存"
# 从 remote URL 推出 owner/repo，同时兼容 SSH 和 HTTPS 两种形式。
remote_url="$(git remote get-url origin)"
remote_url="${remote_url%.git}"
case "$remote_url" in
  http://*|https://*|ssh://*) REPO_SLUG="${remote_url#*://*/}" ;;  # 协议形式
  *:*)                          REPO_SLUG="${remote_url##*:}" ;;     # git@github.com:owner/repo
  *)                            REPO_SLUG="$remote_url" ;;
esac
for f in gs_data.json gs_data_shieldsio.json; do
  curl -sf "https://purge.jsdelivr.net/gh/${REPO_SLUG}@${BRANCH}/${f}" >/dev/null \
    && echo "    purged $f" \
    || echo "    purge $f 失败（不影响，稍后自动过期）"
done

echo
echo "完成。徽章地址："
echo "https://img.shields.io/endpoint?url=https%3A%2F%2Fcdn.jsdelivr.net%2Fgh%2F${REPO_SLUG//\//%2F}%40${BRANCH}%2Fgs_data_shieldsio.json&label=citations"
