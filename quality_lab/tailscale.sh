#!/usr/bin/env bash
set -euo pipefail
umask 077
cd "$(dirname "$0")"

fail() {
    echo "$1" >&2
    exit 1
}

case ${1:-status} in
    on|off|status) action=${1:-status} ;;
    *) fail 'Usage: bash tailscale.sh [on|off|status]' ;;
esac

exec 9<compose.tailscale.yml
flock -n 9 || fail 'Another Quality Lab access change is running.'
proxy=http://127.0.0.1:19443
compose=(docker compose -f docker-compose.yml -f compose.tailscale.yml)
QL_TS_HOST=$(tailscale status --json | jq -er --arg action "$action" '
    select($action == "off" or (.BackendState == "Running" and .CurrentTailnet.MagicDNSEnabled != false))
    | .Self.DNSName // "" | rtrimstr(".")') || fail 'Sign in to Tailscale and enable MagicDNS.'
[[ $QL_TS_HOST =~ ^[a-z0-9.-]+[.]ts[.]net$ ]] || fail 'Expected a Tailscale MagicDNS name.'
export QL_TS_HOST
endpoint=$QL_TS_HOST:9443

serve_state() {
    tailscale serve status --json | jq -er --arg host "$endpoint" --arg proxy "$proxy" '
        def port_entries: to_entries | map(select(.key | endswith(":9443")));
        if ((.AllowFunnel // {} | port_entries | any(.value)) or
            (.Foreground // {} | any(.TCP["9443"]))) then "busy"
        elif .TCP["9443"] == null and (.Web // {} | port_entries | length == 0) then "off"
        elif .TCP["9443"].HTTPS and (.Web // {} | port_entries | length == 1) and
            (.Web[$host].Handlers == {"/": {"Proxy": $proxy}} or
             .Web[$host].Handlers == {"/": {"Proxy": ($proxy + "/")}}) then "on"
        else "busy" end'
}

remove_proxy() {
    "${compose[@]}" rm -sfv tailscale-proxy
}

require_running() {
    [[ -n $("${compose[@]}" ps -q --status running "$1") ]] || fail "$1 is stopped. $2"
}

state=$(serve_state)
[[ $state != busy ]] || fail 'Tailscale port 9443 is in use by another configuration.'
if [[ $action == off ]]; then
    if [[ $state == on ]]; then
        tailscale serve --https=9443 off
    fi
    remove_proxy
    state=off
elif [[ $action == on ]]; then
    require_running quality-lab 'Start Quality Lab first.'
    if [[ ! -s tailscale.users ]]; then
        IFS= read -rsp 'Set a password for qualitylab: ' password
        echo
        [[ -n $password ]] || fail 'A password is required.'
        hash=$(printf '%s\n' "$password" | docker run --rm -i --network none caddy:2.10.2 caddy hash-password)
        unset password
        [[ $hash == \$2* ]] || fail 'Caddy could not hash the password.'
        printf 'qualitylab %s\n' "$hash" > tailscale.users.tmp
        mv -f tailscale.users.tmp tailscale.users
    fi
    if ! "${compose[@]}" up -d --no-deps --wait tailscale-proxy; then
        remove_proxy
        fail 'Could not start the Quality Lab proxy.'
    fi
    code=$(curl --noproxy '*' --retry 5 --retry-connrefused --retry-delay 1 --max-time 4 \
        -s -o /dev/null -w '%{http_code}' -H "Host: $endpoint" "$proxy/") || code=000
    if [[ $code != 401 ]]; then
        remove_proxy
        fail 'The Quality Lab login check failed.'
    fi
    if [[ $state == off ]]; then
        if [[ $(serve_state) != off ]]; then
            remove_proxy
            fail 'Tailscale configuration changed. Check port 9443.'
        fi
        if ! tailscale serve --bg --https=9443 "$proxy"; then
            remove_proxy
            fail 'Tailscale Serve could not start.'
        fi
        state=$(serve_state)
        [[ $state == on ]] || fail 'Check tailscale serve status for port 9443.'
    fi
elif [[ $state == on ]]; then
    require_running quality-lab 'Start Quality Lab first.'
    require_running tailscale-proxy 'Run tailscale.sh on to restart the proxy.'
fi

if [[ $state == on ]]; then
    echo "Quality Lab Tailscale Serve on  https://$endpoint/"
else
    echo 'Quality Lab Tailscale Serve off'
fi
