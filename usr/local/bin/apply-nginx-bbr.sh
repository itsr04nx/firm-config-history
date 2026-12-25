#!/bin/sh
# Enable BBR + fq on the authelia-nginx container netns (client-facing TCP).
# Idempotent; safe to run repeatedly (e.g. after container recreate/reboot).
for i in $(seq 1 60); do
  pid=$(docker inspect -f '{{.State.Pid}}' authelia-nginx 2>/dev/null)
  if [ -n "$pid" ] && [ "$pid" != "0" ]; then
    nsenter -t "$pid" -n sh -c 'echo bbr > /proc/sys/net/ipv4/tcp_congestion_control' 2>/dev/null
    nsenter -t "$pid" -n /sbin/tc qdisc replace dev eth0 root fq 2>/dev/null && exit 0
  fi
  sleep 1
done
exit 1
