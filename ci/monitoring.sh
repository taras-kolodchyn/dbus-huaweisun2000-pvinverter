#!/usr/bin/env bash
# Run the CI checks on a private bus with loopback as the only network.
set -euo pipefail
cd "$(dirname "$0")/.."
image=victronenergy/venus-docker@sha256:41432b730af7e3cb1268713e1f17bf12561d1b662f1b82520b52a9daafdd2882
if [[ ${1:-} == --pull ]]; then
    docker pull --platform linux/amd64 "$image"
fi

check_venus() {
    printf 'Running %s\n' "$1" >&2
    docker run --rm --pull=never --platform linux/amd64 --network none \
        --user 65534:65534 --cap-drop ALL --security-opt no-new-privileges \
        --read-only --tmpfs /tmp --tmpfs /run -v "$PWD:/workspace:ro" \
        -w /workspace --entrypoint python3 "$image" -IB -u -X faulthandler \
        "tests/integration/$1.py"
}

check_venus check_monitoring_stack
check_venus check_venus_ess
gx_report=$(check_venus check_gx_performance)
printf '%s\n' "$gx_report"
if [[ -n ${GITHUB_STEP_SUMMARY:-} ]]; then
    printf '### Private GX bus benchmark\n\n~~~json\n%s\n~~~\n' "$gx_report" >> "$GITHUB_STEP_SUMMARY"
fi
check_venus check_history_lifecycle
check_venus check_service_cycles
check_venus check_bus_cycles

printf 'Running check_supervisor\n' >&2
docker run --rm --pull=never --platform linux/amd64 --network none \
    --user 65534:65534 --cap-drop ALL --security-opt no-new-privileges \
    --read-only --tmpfs /tmp:exec --tmpfs /data:exec,mode=1777 --tmpfs /service:exec,mode=1777 \
    -v "$PWD:/workspace:ro" -w /workspace --entrypoint /bin/sh "$image" \
    tests/integration/check_supervisor.sh
