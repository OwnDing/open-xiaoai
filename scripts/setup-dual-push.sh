#!/usr/bin/env bash
# Install a repository-local push helper for GitHub v2 and Gitee master.
set -euo pipefail
cd "$(dirname "$0")/.."

fail() { echo "双推配置失败：$*" >&2; exit 1; }
[[ -e .git ]] || fail "请在 open-xiaoai 工作区中运行"
common=$(git rev-parse --git-common-dir)
helper="$common/push-xiaoai.sh"
# Expand the path when Git runs the alias, including in linked worktrees.
# shellcheck disable=SC2016
alias_cmd='!sh "$(git rev-parse --git-common-dir)/push-xiaoai.sh"'

# Use the stored URLs so Git's insteadOf rules still work for SSH and mirrors.
matches_repo() {
    local url=${1%/} host=$2
    case "${url%.git}" in
        "https://$host/OwnDing/open-xiaoai"|"git@$host:OwnDing/open-xiaoai"|"ssh://git@$host/OwnDing/open-xiaoai") return 0 ;;
        *) return 1 ;;
    esac
}

origin=$(git config --get-all remote.origin.url || :)
if matches_repo "$origin" github.com; then
    github=origin
    gitee=gitee
elif matches_repo "$origin" gitee.com; then
    github=github
    gitee=origin
else
    fail "origin 应指向 GitHub 或 Gitee 上的 OwnDing/open-xiaoai"
fi

check_remote() {
    local name=$1 host=$2 url push_url
    url=$(git config --get-all "remote.$name.url" || :)
    push_url=$(git config --get-all "remote.$name.pushurl" || :)
    [[ -z $url ]] || matches_repo "$url" "$host" || fail "$name 的地址与目标仓库不符"
    [[ -z $push_url ]] || matches_repo "$push_url" "$host" || fail "$name 的推送地址与目标仓库不符"
}
check_remote "$github" github.com
check_remote "$gitee" gitee.com

# Allow upgrading the original local helper, but never replace an unrelated remote.
old_alias=$(git config --local --get alias.remote-xiaoai || :)
# shellcheck disable=SC2016
if [[ $old_alias != "$alias_cmd" && $old_alias != '!sh "$(git rev-parse --git-path push-xiaoai.sh)"' ]]; then
    if [[ -n $old_alias || -e $helper ]] || git remote | grep -qx dual; then
        fail "dual、remote-xiaoai 或 $helper 已被占用"
    fi
fi

create_v2=false
if ! git show-ref --verify --quiet refs/heads/v2; then
    [[ $gitee == origin && $(git branch --show-current) == master && -z $(git status --porcelain) ]] ||
        fail "请先切换到 v2。仅在干净的 Gitee master 上自动创建 v2"
    create_v2=true
fi

add_remote() {
    local name=$1 host=$2
    if ! git config --get "remote.$name.url" >/dev/null; then
        case "$origin" in
            https://*) git remote add "$name" "https://$host/OwnDing/open-xiaoai.git" ;;
            *) git remote add "$name" "git@$host:OwnDing/open-xiaoai.git" ;;
        esac
    fi
}
add_remote "$github" github.com
add_remote "$gitee" gitee.com

if [[ $create_v2 == true ]]; then
    git fetch --no-tags "$github" "refs/heads/v2:refs/remotes/$github/v2"
    git switch -c v2 --track "$github/v2"
fi

# Keep the installed code independent of branch changes in the working tree.
install -m 644 scripts/git-remote-xiaoai.sh "$helper"
git config --local alias.remote-xiaoai "$alias_cmd"
git config --local remote.dual.url "$(git config --get "remote.$github.url")"
git config --local remote.dual.skipFetchAll true
git config --local remote.dual.skipDefaultUpdate true
git config --local remote.dual.fetch '+refs/heads/v2:refs/remotes/dual/v2'
git config --local remote.dual.push refs/heads/v2:refs/heads/v2
git config --local --replace-all remote.dual.pushurl "xiaoai::$github/v2"
git config --local --add remote.dual.pushurl "xiaoai::$gitee/master"
git config --local branch.v2.remote "$github"
git config --local branch.v2.merge refs/heads/v2
git config --local branch.v2.pushRemote dual
echo "已配置本地 v2：git pull 从 $github/v2 拉取，git push 推送到 $github/v2 和 $gitee/master。"
