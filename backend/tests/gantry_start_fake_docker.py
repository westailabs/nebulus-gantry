"""Shared docker stub for gantry-start tests (no real Docker daemon)."""

FAKE_DOCKER = r'''#!/bin/sh
cmd="$1"
shift
if [ "$cmd" = "volume" ]; then
  mkdir -p "$GANTRY_FAKE_VOLUME_MOUNT"
  echo "${GANTRY_DATA_VOLUME:-gantry-data}"
  exit 0
fi
if [ "$cmd" = "network" ]; then
  sub="$1"
  shift
  if [ "$sub" = "inspect" ]; then
    if [ "${GANTRY_FAKE_NETWORK_INTERNAL:-true}" = "false" ]; then
      echo '[{"Name":"gantry-internal","Internal":false,"IPAM":{"Config":[{"Gateway":"172.31.0.1"}]},"Containers":{}}]'
    else
      echo '[{"Name":"gantry-internal","Internal":true,"IPAM":{"Config":[{"Gateway":"172.31.0.1"}]},"Containers":{}}]'
    fi
    exit 0
  fi
  exit 0
fi
if [ "$cmd" = "inspect" ]; then
  echo '[]'
  exit 1
fi
if [ "$cmd" = "ps" ]; then
  exit 0
fi
if [ "$cmd" = "compose" ]; then
  exit 0
fi
if [ "$cmd" = "run" ]; then
  network=""
  prev=""
  for arg in "$@"; do
    if [ "$prev" = "--network" ]; then network="$arg"; fi
    prev="$arg"
  done
  if [ "$network" = "none" ]; then
    if [ "${GANTRY_FAKE_VOLUME_FAIL:-}" = "1" ]; then
      echo "volume missing" >&2
      exit 1
    fi
    mkdir -p "$GANTRY_FAKE_VOLUME_MOUNT"
    while [ "$#" -gt 0 ]; do
      case "$1" in
        --rm) shift ;;
        --network|--pull|--user|-u|-v|--volume|-e|--env|-w|--workdir) shift; shift ;;
        --network=*|--pull=*|--user=*|--volume=*|-v=*|-e=*|-w=*) shift ;;
        -*) shift ;;
        *) break ;;
      esac
    done
    if [ "$#" -gt 0 ]; then shift; fi
    for arg in "$@"; do
      case "$arg" in
        /app/data/*) arg="$GANTRY_FAKE_VOLUME_MOUNT/${arg#/app/data/}" ;;
        /data/*) arg="$GANTRY_FAKE_VOLUME_MOUNT/${arg#/data/}" ;;
      esac
      set -- "$@" "$arg"
      shift
    done
    exec "$@"
  fi
  if [ "${GANTRY_FAKE_PROBE_REACHABLE:-}" = "1" ]; then
    echo "reachable shared-neo4j:7687" >&2
    exit 1
  fi
  exit 0
fi
exit 0
'''
