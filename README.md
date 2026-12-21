# Ansible Role: Rolling Deploy

[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](https://www.gnu.org/licenses/gpl-3.0)

An Ansible role for implementing zero-downtime rolling deployments across a cluster of nodes. This role enables controlled, sequential node updates by temporarily blocking upstream load balancer connections using iptables, ensuring high availability during deployments.

## Features

- 🔄 **Zero-downtime deployments** - Maintain service availability during updates
- 🎯 **Blue/green deployment support** - Seamless traffic switching between node sets
- 🔒 **Iptables-based traffic control** - Block/unblock load balancer connections
- 🐳 **Docker and non-Docker compatible** - Works with both deployment types
- 🌐 **IPv4 and IPv6 support** - Dual-stack network compatibility
- ⚡ **Sequential deployment control** - Configurable serial execution

## Requirements

- **Ansible**: 2.9 or higher
- **OS**: Linux distribution with iptables support (Ubuntu, Debian, CentOS/RHEL)
- **Privileges**: Root/sudo access for iptables management
- **Network**: Upstream load balancers configured to respect connection blocks
- **Connection draining**: connection tracking active on the nodes, as Docker, firewalld, ufw or any iptables
  `state`/`conntrack` rule turn it on. The role installs the `conntrack` command.

## Installation

Install from Ansible Galaxy:

```bash
ansible-galaxy install fccn.ansible_rolling_deploy
```

Or add to `requirements.yml` (pattern used by [fccn/nau_playbooks](https://github.com/fccn/nau_playbooks/blob/master/requirements.yml)):

```yaml
roles:
  # Rolling deploy role that uses iptables to manage load balancer connections
  # to a cluster of nodes applying a rolling update strategy
  - src: git+https://github.com/fccn/ansible-rolling-deploy.git
    version: main  # pin to a commit SHA in production
```

Then install with:

```bash
ansible-galaxy install -r requirements.yml -p vendor/roles
```

## Role Variables

### Required Variables

| Variable | Description | Example |
|----------|-------------|---------|
| `rolling_deploy_parent_servers_ipv4` | List of IPv4 addresses or hostnames of load balancers | `['172.24.1.81', '172.24.1.82']` |

### Optional Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `rolling_deploy_starting` | `false` | Set to `true` to block connections, `false` to unblock |
| `rolling_deploy_parent_servers_ipv6` | `[]` | List of IPv6 addresses of load balancers |
| `rolling_deploy_iptables_state` | Auto-calculated | Iptables rule state (`present` or `absent`) |
| `rolling_deploy_chains` | `[FORWARD, INPUT]` | Iptables chains to modify |
| `rolling_deploy_drain_ports` | `[80, 443]` | Local ports to wait to have no client connection after blocking, `[]` to disable |
| `rolling_deploy_drain_delay` | `30` | Seconds to wait once after blocking, before checking the connections, so the load balancers notice the node is blocked |
| `rolling_deploy_drain_timeout` | `300` | Seconds to wait for all the ports to drain, after the delay, then it warns and continues |
| `rolling_deploy_drain_max_idle` | `0` | Seconds without any packet after which a connection doesn't count, `0` to count every connection |
| `rolling_deploy_drain_exclude_hosts` | `[]` | Remote IPs or hostnames whose connections don't count, like monitoring servers |
| `rolling_deploy_drain_active_connection_states` | `[ESTABLISHED, SYN_RECV]` | Conntrack TCP states counted as a client connection |
| `rolling_deploy_conntrack_package` | `conntrack` on Debian, `conntrack-tools` otherwise | Package installed for the `conntrack` command |

See [defaults/main.yml](defaults/main.yml) for complete variable definitions.

## Configuration Examples

### Define Load Balancers Explicitly

```yaml
rolling_deploy_parent_servers_ipv4:
  - 172.24.1.81
  - 172.24.1.82
  - myloadbalancer.priv.fccn.pt
```

### Use Inventory Groups

Define load balancers in your inventory:

```ini
[load_balancers]
lb01-dev.myservice.fccn.pt ansible_host=172.24.1.81
lb02-dev.myservice.fccn.pt ansible_host=172.24.1.82
```

Reference in playbook:

```yaml
rolling_deploy_parent_servers_ipv4: "{{ groups['load_balancers'] | map('extract', hostvars, ['ansible_host']) | list }}"
```

### IPv6 Support

```yaml
rolling_deploy_parent_servers_ipv6:
  - 2001:db8::1
  - 2001:db8::2
```

## Usage

### Basic Pattern

1. **Block traffic** - Stop new connections to the node
2. **Deploy application** - Update services/containers
3. **Unblock traffic** - Re-enable load balancer connections

### Complete Playbook Example

```yaml
- name: Rolling deployment for application servers
  hosts: app_servers
  serial: "{{ serial_number | default(1) }}"  # Deploy one node at a time
  become: true
  gather_facts: true
  
  vars:
    rolling_deploy_parent_servers_ipv4:
      - 172.24.1.81
      - 172.24.1.82

  tasks:
    - name: Block load balancer connections
      import_role:
        name: fccn.ansible_rolling_deploy
      vars:
        rolling_deploy_starting: true
      when: groups['app_servers'] | length > 1

    # Your deployment tasks here
    - name: Deploy application
      docker_container:
        name: myapp
        image: myapp:latest
        state: started
        restart: true

    - name: Verify application health
      uri:
        url: http://localhost:8080/health
        status_code: 200
      retries: 10
      delay: 3

    - name: Re-enable load balancer connections
      import_role:
        name: fccn.ansible_rolling_deploy
      vars:
        rolling_deploy_starting: false
      when: groups['app_servers'] | length > 1
```

### Minimal Example

```yaml
- name: Simple rolling deployment
  hosts: web_servers
  serial: 1
  become: true
  tasks:
    - name: Start rolling deploy
      import_role:
        name: fccn.ansible_rolling_deploy
      vars:
        rolling_deploy_starting: true
        rolling_deploy_parent_servers_ipv4: ['172.24.1.81']

    # ... your deployment tasks ...

    - name: Finish rolling deploy
      import_role:
        name: fccn.ansible_rolling_deploy
      vars:
        rolling_deploy_starting: false
        rolling_deploy_parent_servers_ipv4: ['172.24.1.81']
```

### Reusable `close_node` / `open_node` Pattern

For repositories that deploy many services, the recommended pattern (as used in [fccn/nau_playbooks](https://github.com/fccn/nau_playbooks/tree/master/tasks)) is to centralise the rolling-deploy + keepalived + health-check logic in two reusable task files and import them from every service playbook.

**`tasks/close_node.yml`** — drain traffic before deploy:

```yaml
- name: Lower keepalived priority to force VIP swap
  import_role:
    name: ansible-keepalived
  vars:
    keepalived_priority_override: 1
  when: keepalived_vrrp_instances is defined and (keepalived_vrrp_instances | length > 0)

- name: Flush handlers so any pending restarts run before we block traffic
  meta: flush_handlers

- name: Block load balancer connections
  import_role:
    name: ansible-rolling-deploy
  vars:
    rolling_deploy_starting: true
  when: rolling_deploy_enabled | default(true) | bool
```

**`tasks/open_node.yml`** — restore traffic after deploy:

```yaml
- name: Open load balancer connections
  import_role:
    name: ansible-rolling-deploy
  vars:
    rolling_deploy_starting: false
  when: rolling_deploy_enabled | default(true) | bool

- name: Restore keepalived priority
  import_role:
    name: ansible-keepalived
  vars:
    keepalived_priority_override: ""
  when: keepalived_vrrp_instances is defined and (keepalived_vrrp_instances | length > 0)
```

**`group_vars/all/rolling_deploy.yml`** — resolve load balancers once from inventory:

```yaml
---
rolling_deploy_parent_servers_ipv4: "{{ groups['balancer_servers'] | map('extract', hostvars, ['ansible_host']) | list }}"
```

**Service playbook usage** — import the helpers around the deploy task:

```yaml
- name: Deploy financial manager servers
  hosts: financial_manager_docker_servers
  serial: "{{ serial_number | default(1) }}"
  become: true
  gather_facts: true
  tasks:
    - import_tasks: tasks/close_node.yml
      when: (groups['financial_manager_docker_servers'] | length) > 1

    - name: Deploy app
      import_role:
        name: financial_manager_docker_deploy

    - import_tasks: tasks/healthcheck.yml

    - import_tasks: tasks/open_node.yml
      when: (groups['financial_manager_docker_servers'] | length) > 1
```

### Generic Rolling Execute Playbook

A common companion is a `rolling_execute.yml` playbook that runs an arbitrary command against a cluster with the same close/health/open cycle — useful for `docker pull`, rolling restarts, or one-off maintenance:

```yaml
---
- hosts: all
  serial: "{{ serial_number | default(1) }}"
  become: true
  gather_facts: true
  vars:
    rolling_deploy_enabled: true
  tasks:
    - assert:
        that: command is defined
        fail_msg: You need to pass -e command='...'

    - import_tasks: tasks/close_node.yml

    - name: Run command
      shell: "{{ command }}"
      register: exec_output

    - import_tasks: tasks/healthcheck.yml
    - import_tasks: tasks/open_node.yml
```

Invoke as:

```bash
ansible-playbook -i hosts.ini rolling_execute.yml \
  --limit mongo_docker_servers \
  -e "command='docker pull mongo:6.0'"
```

## How It Works

1. **Traffic Blocking Phase** (`rolling_deploy_starting: true`)
   - Inserts iptables rules at the top of FORWARD and INPUT chains
   - Rejects only the new TCP connections from the specified load balancers, with a TCP reset, so their health
     checks fail and they stop sending traffic to the node, while the connections already open can finish
   - Waits `rolling_deploy_drain_delay` seconds, then until no client connection is left on
     `rolling_deploy_drain_ports`, up to `rolling_deploy_drain_timeout` seconds, then warns and continues
   - Drops every packet from the load balancers, including the ones of connections still open
   - With `rolling_deploy_drain_ports: []`, drops every packet from the load balancers right away instead

2. **Deployment Phase**
   - Node is isolated from new traffic
   - Safe to restart services or deploy updates
   - Health checks can be performed in isolation

3. **Traffic Restoration Phase** (`rolling_deploy_starting: false`)
   - Removes iptables blocking rules, the reject and the drop ones
   - Node begins accepting new connections
   - Load balancer resumes forwarding traffic

### Iptables Chains Explained

- **FORWARD chain**: Used for Docker containers with bridge networking
- **INPUT chain**: Used for non-containerized applications or host network mode

## Important Considerations

### Serial Deployment

⚠️ **Critical**: Always use `serial: 1` or small numbers to prevent deploying all nodes simultaneously:

```yaml
- name: Deploy servers
  hosts: app_servers
  serial: "{{ serial_number | default(1) }}"
  # ...
```

This ensures at least some nodes remain available during the deployment.

### Connection Draining

When blocking, the role first rejects only the new TCP connections from the load balancers, with a TCP reset:
their health checks fail at once, while the requests already open, through the load balancers or not, can
finish. It then waits until the load balancers have really stopped sending connections to the node: first
`rolling_deploy_drain_delay` seconds, so the load balancers notice their health checks fail, then until no
connection in `ESTABLISHED` or `SYN_RECV` state is left on the `rolling_deploy_drain_ports`. IPv6 connections
count too when `rolling_deploy_parent_servers_ipv6` is set. Only then it drops every packet from the load
balancers, as `rolling_deploy_drain_ports: []` does right away.

It counts the connections in the conntrack table, not the node's own sockets, so it also sees the
connections forwarded to Docker containers on a bridge network. A connection counts when its original
destination is one of the node's addresses and ports, so the node's own outgoing connections, and its
containers' ones, don't. Neither do the connections from the node to itself.

It doesn't fail when the ports don't drain within `rolling_deploy_drain_timeout`: a long download or a client
the load balancer keeps sending to the node (source IP persistence) can keep them busy, so it warns with the
number of connections left on each port and continues. It shows how long the ports took to drain. Any other
error, like an unknown connection state or a missing `conntrack` command, fails the play with the node still
blocked: fix it and run again, or run with `rolling_deploy_starting: false` to unblock the node.

A single timeout covers all the ports and IP families: a node whose ports never drain waits
`rolling_deploy_drain_delay` + `rolling_deploy_drain_timeout` seconds, 330 seconds with the defaults.

Conntrack keeps an idle established connection, like one whose client went away without closing it, until
`nf_conntrack_tcp_timeout_established`, 5 days by default. On a busy node these keep the ports from draining,
so it waits the whole `rolling_deploy_drain_timeout`. Set `rolling_deploy_drain_max_idle` to skip the connections
without any packet for more than that many seconds; the default `0` counts every connection. The idle time comes
from the seconds conntrack gives the connection left. When it can't be told for sure, like for a connection with
unacknowledged data, the shortest possible idle time is taken, so an active connection always counts. A request
that has been waiting longer than `rolling_deploy_drain_max_idle` for a slow backend, without any packet
meanwhile, doesn't count either: set it above the longest time the service lets a request wait without a packet,
like Apache's `Timeout`.

Connections from servers that check the node directly, not through the load balancers, never drain: add them
to `rolling_deploy_drain_exclude_hosts`.

The connections are counted from the conntrack table, so connection tracking must be active on the node.
Docker, firewalld, ufw and any iptables `state` or `conntrack` rule turn it on. When conntrack shows no TCP
connection at all, not even Ansible's own SSH connection, the role warns that it couldn't count them.

### Health Checks

Always verify application health before re-enabling traffic:

```yaml
- name: Verify service is ready
  uri:
    url: http://localhost:{{ app_port }}/health
    status_code: 200
  retries: 10
  delay: 5
```

### Multi-Node Clusters

Only use this role when you have multiple nodes (`when: groups['servers'] | length > 1`), otherwise you'll cause a complete outage.

## Troubleshooting

### Check Iptables Rules

```bash
# View IPv4 rules
sudo iptables -L -n -v

# View IPv6 rules
sudo ip6tables -L -n -v
```

### Manual Rule Cleanup

If deployment fails and rules aren't cleaned up:

```bash
# Remove blocking rules
sudo iptables -D INPUT -s <load_balancer_ip> -j DROP
sudo iptables -D FORWARD -s <load_balancer_ip> -j DROP

# List the reject rules of the draining, then remove each with -D and the same rule spec
sudo iptables -S INPUT | grep REJECT
sudo iptables -S FORWARD | grep REJECT
```

### Verify Role Execution

Run with verbose output:

```bash
ansible-playbook -i inventory playbook.yml -vv
```

## Dependencies

None.

## License

[GNU General Public License v3.0](LICENSE)

## Author Information

Created and maintained by **Ivo Branco** at [FCCN](https://www.fccn.pt/).

## Contributing

Contributions are welcome! Please open an issue or submit a pull request.

---

**Repository**: [fccn/ansible-rolling-deploy](https://github.com/fccn/ansible-rolling-deploy)


