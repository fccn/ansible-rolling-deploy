#!/usr/bin/python
# -*- coding: utf-8 -*-
# GNU General Public License v3.0+ (see LICENSE or https://www.gnu.org/licenses/gpl-3.0.txt)

DOCUMENTATION = r'''
module: rolling_deploy_conntrack_drain
short_description: Wait until no client connection is left on some local ports
description:
  - Lists the TCP connections in the conntrack table, so it also sees the connections forwarded to
    Docker containers on a bridge network, that the host's own sockets don't show.
  - Counts the connections whose original destination is one of this node's addresses and port is
    one of O(ports). Skips the connections from this node itself and from O(exclude_hosts).
  - With O(max_idle), skips the connections without any packet for more than O(max_idle) seconds. Conntrack
    keeps an idle established connection, like one whose client went away, for
    C(nf_conntrack_tcp_timeout_established) seconds, 5 days by default, so without it they keep the ports
    from draining until the timeout.
  - Waits O(delay) seconds once, then until no connection is left or O(timeout) seconds have passed.
    A timeout doesn't fail, it returns RV(drained) false, as some connections may never drain.
  - Needs root and the conntrack command.
options:
  ports:
    description: Local ports to wait to have no client connection.
    type: list
    elements: int
    required: true
  families:
    description: IP families to check.
    type: list
    elements: str
    choices: [ipv4, ipv6]
    default: [ipv4]
  states:
    description: Conntrack TCP states counted as a client connection.
    type: list
    elements: str
    default: [ESTABLISHED, SYN_RECV]
  exclude_hosts:
    description: Remote IPs or hostnames whose connections don't count.
    type: list
    elements: str
    default: []
  delay:
    description: Seconds to wait once, before the first check.
    type: int
    default: 0
  timeout:
    description: Seconds to wait for every port to drain, after O(delay).
    type: int
    default: 300
  sleep:
    description: Seconds between checks.
    type: int
    default: 2
  max_idle:
    description:
      - Seconds without any packet after which a connection doesn't count, 0 to count every connection.
      - The idle time is the conntrack timeout of the connection's state minus the seconds it has left. When
        it can't be told apart, like for a connection with unacknowledged data, the shortest idle time is
        taken, so an idle connection may still count but an active one is never skipped.
    type: int
    default: 0
'''

RETURN = r'''
drained:
  description: Whether no client connection was left before the timeout.
  type: bool
elapsed:
  description: Seconds waited after O(delay).
  type: int
remaining:
  description: Number of client connections left on each port, by port.
  type: dict
idle:
  description: Number of client connections skipped on each port by O(max_idle), by port, on the last check.
  type: dict
msg:
  description: How long the ports took to drain, or a warning with the ports not drained.
  type: str
'''

import ipaddress
import re
import socket
import time

from ansible.module_utils.basic import AnsibleModule

CONNTRACK_TCP_STATES = [
    'NONE', 'SYN_SENT', 'SYN_RECV', 'ESTABLISHED', 'FIN_WAIT', 'CLOSE_WAIT',
    'LAST_ACK', 'TIME_WAIT', 'CLOSE', 'SYN_SENT2',
]

# The first tuple of a `conntrack -L` line is the original direction, as the client sent it, after the
# seconds the connection has left before conntrack forgets it:
# tcp      6 431999 ESTABLISHED src=192.0.2.10 dst=198.51.100.5 sport=51234 dport=443 src=... [ASSURED] ...
CONNTRACK_LINE = re.compile(
    r'^tcp\s+\d+\s+(?P<timeout>\d+)\s+(?P<state>\S+)\s+src=(?P<src>\S+)\s+dst=(?P<dst>\S+)\s+sport=\d+\s+'
    r'dport=(?P<dport>\d+)')

# Each packet sets a connection's timeout to the one of its state, or to the unacknowledged or max_retrans
# one when these are shorter and the connection has unacknowledged data or retransmissions
CONNTRACK_TIMEOUT_SYSCTL = '/proc/sys/net/netfilter/nf_conntrack_tcp_timeout_%s'
CONNTRACK_TIMEOUT_SHORTER = ['unacknowledged', 'max_retrans']

# `ip -o addr show` lists one address per line, like "2: eth0    inet 198.51.100.5/24 brd ..."
IP_ADDR_LINE = re.compile(r'\sinet6?\s+(?P<address>[0-9a-fA-F.:]+)/')


def local_addresses(module):
    """Every address of this node, the loopback ones and a load balancer VIP on lo included."""
    out = module.run_command(['ip', '-o', 'addr', 'show'], check_rc=True)[1]
    return set(ipaddress.ip_address(m.group('address')) for m in IP_ADDR_LINE.finditer(out))


def resolve(module, host):
    try:
        return set(ipaddress.ip_address(info[4][0].split('%')[0]) for info in socket.getaddrinfo(host, None))
    except socket.gaierror as e:
        module.fail_json(msg="Can't resolve exclude host %s: %s" % (host, e))


def read_timeout(name):
    try:
        with open(CONNTRACK_TIMEOUT_SYSCTL % name) as f:
            return int(f.read())
    except (IOError, OSError, ValueError):
        return None


def conntrack_timeouts(states):
    """The conntrack timeouts a connection may have, by state. None for a state without its own timeout
    sysctl, like SYN_SENT2, so its connections always count."""
    shorter = [t for t in (read_timeout(name) for name in CONNTRACK_TIMEOUT_SHORTER) if t is not None]
    timeouts = {}
    for state in states:
        timeout = read_timeout(state.lower())
        timeouts[state] = None if timeout is None else [timeout] + shorter
    return timeouts


def idle_seconds(timeouts, left):
    """The shortest time a connection with this many seconds left can have been idle, None when unknown."""
    idle = [timeout - left for timeout in timeouts or [] if timeout >= left]
    return min(idle) if idle else None


def remaining_connections(module, local, excluded, timeouts):
    """Count the client connections left on each port, the idle ones skipped, and every TCP connection tracked."""
    ports = set(module.params['ports'])
    states = set(module.params['states'])
    max_idle = module.params['max_idle']
    remaining = dict((port, 0) for port in ports)
    idle = dict((port, 0) for port in ports)
    tracked = 0
    for family in module.params['families']:
        rc, out, err = module.run_command(['conntrack', '-L', '-f', family, '-p', 'tcp'])
        if rc != 0:
            module.fail_json(msg='conntrack failed: %s' % (err or out).strip(), rc=rc)
        for line in out.splitlines():
            match = CONNTRACK_LINE.match(line)
            if not match:
                continue
            tracked += 1
            src = ipaddress.ip_address(match.group('src'))
            dst = ipaddress.ip_address(match.group('dst'))
            port = int(match.group('dport'))
            if (match.group('state') in states and port in ports and dst in local
                    and src not in local and src not in excluded):
                seconds = idle_seconds(timeouts.get(match.group('state')), int(match.group('timeout')))
                if max_idle and seconds is not None and seconds > max_idle:
                    idle[port] += 1
                else:
                    remaining[port] += 1
    return remaining, idle, tracked


def main():
    module = AnsibleModule(
        argument_spec=dict(
            ports=dict(type='list', elements='int', required=True),
            families=dict(type='list', elements='str', choices=['ipv4', 'ipv6'], default=['ipv4']),
            states=dict(type='list', elements='str', choices=CONNTRACK_TCP_STATES, default=['ESTABLISHED', 'SYN_RECV']),
            exclude_hosts=dict(type='list', elements='str', default=[]),
            delay=dict(type='int', default=0),
            timeout=dict(type='int', default=300),
            sleep=dict(type='int', default=2),
            max_idle=dict(type='int', default=0),
        ),
        supports_check_mode=False,
    )

    if module.get_bin_path('conntrack') is None:
        module.fail_json(msg='The conntrack command is missing, install the conntrack (Debian) or conntrack-tools (Red Hat) package')

    local = local_addresses(module)
    excluded = set()
    for host in module.params['exclude_hosts']:
        excluded |= resolve(module, host)

    timeouts = conntrack_timeouts(module.params['states']) if module.params['max_idle'] else {}

    time.sleep(module.params['delay'])

    start = time.monotonic()
    while True:
        remaining, idle, tracked = remaining_connections(module, local, excluded, timeouts)
        drained = not any(remaining.values())
        elapsed = time.monotonic() - start
        if drained or elapsed >= module.params['timeout']:
            break
        time.sleep(module.params['sleep'])

    # The SSH connection of Ansible itself is tracked: none at all means connection tracking is off
    if tracked == 0:
        module.warn('conntrack shows no TCP connection at all, connection tracking may be off on this node, '
                    'so the client connections could not be counted')

    if drained:
        msg = 'Ports drained in %d seconds' % elapsed
    else:
        msg = 'WARNING: client connections still left after %d seconds, continuing anyway: %s' % (
            elapsed, ', '.join('port %d has %d' % (port, count) for port, count in sorted(remaining.items()) if count))
    if any(idle.values()):
        msg += ', skipped the connections idle for more than %d seconds: %s' % (
            module.params['max_idle'],
            ', '.join('port %d has %d' % (port, count) for port, count in sorted(idle.items()) if count))

    module.exit_json(
        changed=False,
        msg=msg,
        drained=drained,
        elapsed=int(elapsed),
        remaining=dict((str(port), count) for port, count in sorted(remaining.items())),
        idle=dict((str(port), count) for port, count in sorted(idle.items())),
    )


if __name__ == '__main__':
    main()
