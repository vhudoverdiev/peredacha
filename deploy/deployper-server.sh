#!/usr/bin/env bash
set -Eeuo pipefail

project=/opt/peredacha
target=${1:?Укажите SHA коммита}
exec 9>/var/lock/peredacha-deploy.lock
flock -n 9 || { echo 'Другой деплой уже выполняется' >&2; exit 1; }

git_app() { runuser -u peredacha -- git -C "$project" "$@"; }
previous=$(git_app rev-parse HEAD)

rollback() {
    result=$?
    if (( result != 0 )); then
        echo "Деплой не удался; возвращаю код $previous" >&2
        git_app reset --hard "$previous" >&2 || true
        systemctl restart peredacha.service || true
    fi
    exit "$result"
}
trap rollback EXIT

git_app fetch --quiet origin main
git_app cat-file -e "$target^{commit}"
git_app merge-base --is-ancestor "$target" origin/main

systemctl start peredacha-backup.service
git_app reset --hard "$target"
if command -v restorecon >/dev/null 2>&1; then
    restorecon -RF "$project/landing"
fi
runuser -u peredacha -- env PIP_NO_CACHE_DIR=1 "$project/venv/bin/pip" install -q -r "$project/requirements.txt"
runuser -u peredacha -- "$project/venv/bin/python" -m compileall -q "$project/app"
main_pid=$(systemctl show -p MainPID --value peredacha.service)
old_worker=$(pgrep -P "$main_pid" | head -1 || true)
systemctl kill --kill-who=main --signal=HUP peredacha.service

for attempt in $(seq 1 30); do
    current_worker=$(pgrep -P "$main_pid" | grep -vx "$old_worker" | head -1 || true)
    if [[ -n "$current_worker" && "$current_worker" != "$old_worker" ]] && systemctl is-active --quiet peredacha.service && curl --noproxy '*' -fs -o /dev/null http://127.0.0.1:8000/login; then
        runuser -u peredacha -- "$project/venv/bin/python" "$project/app/landing_markup.py"
        trap - EXIT
        echo "CRM обновлена: $target"
        exit 0
    fi
    sleep 2
done
echo 'CRM не ответила после перезапуска' >&2
exit 1
