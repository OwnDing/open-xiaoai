#!/usr/bin/env bash
# Exercise the actual clone, setup and push commands against local repositories.
set -euo pipefail
cd "$(dirname "$0")/.."
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_COMMON_DIR GIT_OBJECT_DIRECTORY
export HOME="$tmp" XDG_CONFIG_HOME="$tmp" GIT_CONFIG_NOSYSTEM=1 GIT_ALLOW_PROTOCOL=file:xiaoai
export GIT_CONFIG_GLOBAL="$tmp/.gitconfig"
git config --file "$GIT_CONFIG_GLOBAL" user.name Test
git config --file "$GIT_CONFIG_GLOBAL" user.email test@example.invalid
github=https://github.com/OwnDing/open-xiaoai.git
gitee=git@gitee.com:OwnDing/open-xiaoai.git
git init -q --bare -b main "$tmp/github"
git init -q --bare -b master "$tmp/gitee"
for host in github gitee; do
    git config --file "$GIT_CONFIG_GLOBAL" --add "url.$tmp/$host.insteadOf" "https://$host.com/OwnDing/open-xiaoai.git"
    git config --file "$GIT_CONFIG_GLOBAL" --add "url.$tmp/$host.insteadOf" "git@$host.com:OwnDing/open-xiaoai.git"
done

git init -q -b v2 "$tmp/seed"
mkdir "$tmp/seed/scripts"
cp scripts/{setup-dual-push,git-remote-xiaoai}.sh "$tmp/seed/scripts/"
cd "$tmp/seed"
git add scripts
git commit -qm seed
git push -q "$github" v2 v2:main
git push -q "$gitee" v2:master
seed=$(git rev-parse HEAD)

git clone -q -b v2 "$github" "$tmp/github clone"
cd "$tmp/github clone"
git remote add gitee https://gitee.com/example/other.git
if ./scripts/setup-dual-push.sh >"$tmp/conflict" 2>&1; then exit 1; fi
[[ $(git config remote.gitee.url) == https://gitee.com/example/other.git ]]
[[ ! -e .git/push-xiaoai.sh ]]
git remote remove gitee
./scripts/setup-dual-push.sh
./scripts/setup-dual-push.sh
[[ $(git config --get-all remote.dual.pushurl) == $'xiaoai::origin/v2\nxiaoai::gitee/master' ]]
[[ $(git rev-parse --abbrev-ref '@{u}') == origin/v2 ]]
git commit --allow-empty -qm first
git push --dry-run
[[ $(git -C "$tmp/github" rev-parse v2) == "$seed" ]]
[[ $(git -C "$tmp/gitee" rev-parse master) == "$seed" ]]

# Simulate a partial failure and retry when GitHub is already up to date.
hook="$tmp/gitee/hooks/pre-receive"
printf '#!/bin/sh\nexit 1\n' > "$hook"
chmod +x "$hook"
if git push >"$tmp/rejected" 2>&1; then exit 1; fi
[[ $(git -C "$tmp/github" rev-parse v2) == "$(git rev-parse HEAD)" ]]
[[ $(git -C "$tmp/gitee" rev-parse master) == "$seed" ]]
rm "$hook"
(cd scripts && git push)
[[ $(git -C "$tmp/gitee" rev-parse master) == "$(git rev-parse HEAD)" ]]
git switch -q main
git commit --allow-empty -qm main
git push
[[ $(git -C "$tmp/github" rev-parse main) == "$(git rev-parse HEAD)" ]]
[[ $(git -C "$tmp/gitee" rev-parse master) == "$(git rev-parse v2)" ]]

git clone -q "$gitee" "$tmp/gitee clone"
cd "$tmp/gitee clone"
./scripts/setup-dual-push.sh
[[ $(git branch --show-current) == v2 ]]
[[ $(git rev-parse --abbrev-ref '@{u}') == github/v2 ]]
[[ $(git config remote.origin.url) == "$gitee" ]]
git commit --allow-empty -qm second
git push
[[ $(git -C "$tmp/github" rev-parse v2) == "$(git rev-parse HEAD)" ]]
[[ $(git -C "$tmp/gitee" rev-parse master) == "$(git rev-parse HEAD)" ]]
[[ $(git -C "$tmp/gitee" branch --format='%(refname:short)') == master ]]
[[ $(git -C "$tmp/github" branch --format='%(refname:short)') == $'main\nv2' ]]
echo 'Dual push tests passed.'
